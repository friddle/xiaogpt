#!/usr/bin/env python3
from __future__ import annotations

import asyncio
import functools
import json
import logging
import os
import re
import tempfile
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import AsyncIterator

import miservice
from aiohttp import ClientSession, ClientTimeout
from miservice import MiIOService, MiNAService, miio_command
from miservice.miaccount import ACCOUNT_BASE, UA_OTP
from rich import print
from rich.logging import RichHandler
from yarl import URL

from xiaogpt.bot import Chatbot
from xiaogpt.config import (
    COOKIE_TEMPLATE,
    LATEST_ASK_API,
    MI_ASK_SIMULATE_DATA,
    WAKEUP_KEYWORD,
    Config,
)
from xiaogpt.tts import TTS, MiTTS, TetosFileTTS
from xiaogpt.tts.live import TetosLiveTTS
from xiaogpt.utils import detect_language, parse_cookie_string

EOF = object()
PASS_TOKEN_KEYS = ("deviceId", "userId", "passToken")


class MiAccount(miservice.MiAccount):
    """Log in again with the last passToken before falling back to the password.

    MiService drops the whole token when a request is rejected, so its relogin
    would start from a new deviceId and may ask for a verification code again.
    """

    pass_token: dict | None = None

    def request(self, url, method="GET", **kwargs):
        request = super().request(url, method, **kwargs)
        if (
            method == "GET"
            and (kwargs.get("headers") or {}).get("User-Agent") == UA_OTP
        ):
            return self._follow_phone_confirmation(request, kwargs)
        return request

    @asynccontextmanager
    async def _follow_phone_confirmation(self, request, kwargs):
        # Backport Yonsm/MiService#64 until a release includes the OTP redirect.
        async with request as response:
            yield response
            page = response.url
            if (
                str(page.origin()) != ACCOUNT_BASE
                or page.path != "/fe/service/verifyPhone"
                or not (confirm_url := page.query.get("confirmUrl"))
            ):
                return

        target = page.join(URL(confirm_url))
        if str(target.origin()) != ACCOUNT_BASE:
            raise ValueError("Unexpected Xiaomi phone confirmation URL")
        async with super().request(str(target), **kwargs) as confirmation:
            confirmation.raise_for_status()
            await confirmation.read()

    async def mi_request(self, sid, url, data, headers, relogin=True):
        await self._load_token()
        return await super().mi_request(sid, url, data, headers, relogin)

    async def login(self, sid):
        await self._load_token()
        if not self.token and self.pass_token:
            self.token = dict(self.pass_token)
        return await super().login(sid)

    async def _load_token(self):
        if self.token is None and self.token_store:
            self.token = await self.token_store.load_token()
        if self.token and all(k in self.token for k in PASS_TOKEN_KEYS):
            self.pass_token = {k: self.token[k] for k in PASS_TOKEN_KEYS}


class MiGPT:
    def __init__(self, config: Config):
        self.config = config

        self.mi_token_home = Path(
            os.getenv("XIAOGPT_MI_TOKEN_PATH", Path.home() / ".mi.token")
        )
        self.last_timestamp = int(time.time() * 1000)  # timestamp last call mi speaker
        self.cookie_jar = None
        self.device_id = ""
        self.mina_service = None
        self.miio_service = None
        self.in_conversation = config.auto_conversation
        self.polling_event = asyncio.Event()
        self.last_record = asyncio.Queue(1)
        self.conversation_log = os.getenv("XIAOGPT_CONVERSATION_LOG", "")
        self.status_file = os.getenv("XIAOGPT_SPEAKER_STATUS_FILE", "")
        self._last_status_write = 0.0
        # setup logger
        # MiService can include authentication response bodies in error logs.
        logging.getLogger("miservice").setLevel(logging.CRITICAL)
        self.log = logging.getLogger("xiaogpt")
        self.log.setLevel(logging.DEBUG if config.verbose else logging.INFO)
        self.log.addHandler(RichHandler())
        self.mi_session = ClientSession()

    async def close(self):
        if "chatbot" in self.__dict__:
            await self.chatbot.close()
        await self.mi_session.close()

    async def poll_latest_ask(self):
        async with ClientSession() as session:
            session._cookie_jar = self.cookie_jar
            log_polling = int(self.config.verbose) > 1
            while True:
                if log_polling:
                    self.log.debug(
                        "Listening new message, timestamp: %s", self.last_timestamp
                    )
                new_record = await self.get_latest_ask_from_xiaoai(session)
                self._maybe_write_status()
                start = time.perf_counter()
                await self.polling_event.wait()
                if (
                    self.config.mute_xiaoai
                    and new_record
                    and self.need_ask_gpt(new_record)
                ):
                    await self.stop_if_xiaoai_is_playing()
                if (d := time.perf_counter() - start) < 1:
                    # sleep to avoid too many request
                    if log_polling:
                        self.log.debug(
                            "Sleep %f, timestamp: %s", d, self.last_timestamp
                        )
                    # if you want force mute xiaoai, comment this line below.
                    await asyncio.sleep(1 - d)

    async def init_all_data(self, refresh_token: bool = False):
        await self.login_miboy(refresh_token)
        await self._init_data_hardware()
        self.mi_session.cookie_jar.update_cookies(self.get_cookie())
        self.cookie_jar = self.mi_session.cookie_jar
        self.tts  # init tts

    async def login_miboy(self, refresh_token: bool = False):
        account = MiAccount(
            self.mi_session,
            self.config.account,
            self.config.password,
            str(self.mi_token_home),
        )
        # MiService loads persisted tokens on first request and reauthenticates
        # only when they are missing or rejected by the service.
        if refresh_token:
            await account.login("micoapi")
        self.mina_service = MiNAService(account)
        self.miio_service = MiIOService(account)

    async def _init_data_hardware(self):
        if self.config.cookie:
            # if use cookie do not need init
            return
        hardware_data = await self.mina_service.device_list()
        # fix multi xiaoai problems we check did first
        # why we use this way to fix?
        # some videos and articles already in the Internet
        # we do not want to change old way, so we check if miotDID in `env` first
        # to set device id

        for h in hardware_data:
            if did := self.config.mi_did:
                if h.get("miotDID", "") == str(did):
                    self.device_id = h.get("deviceID")
                    break
                else:
                    continue
            if h.get("hardware", "") == self.config.hardware:
                self.device_id = h.get("deviceID")
                break
        else:
            raise Exception(
                f"we have no hardware: {self.config.hardware} please use `miservice mina` to check"
            )
        if not self.config.mi_did:
            devices = await self.miio_service.device_list()
            try:
                self.config.mi_did = next(
                    d["did"]
                    for d in devices
                    if d["model"].endswith(self.config.hardware.lower())
                )
            except StopIteration:
                raise Exception(
                    f"cannot find did for hardware: {self.config.hardware} "
                    "please set it via MI_DID env"
                )

    def get_cookie(self) -> dict[str, str]:
        if self.config.cookie:
            cookies = parse_cookie_string(self.config.cookie)
            # set attr from cookie fix #134
            self.device_id = cookies["deviceId"]
            return cookies
        else:
            # use the live token, the persisted one may be missing or stale
            token = self.mina_service.account.token
            cookie_string = COOKIE_TEMPLATE.format(
                device_id=self.device_id,
                service_token=token["micoapi"][1],
                user_id=token["userId"],
            )
            return parse_cookie_string(cookie_string)

    @functools.cached_property
    def chatbot(self) -> Chatbot:
        return Chatbot(self.config)

    async def simulate_xiaoai_question(self):
        data = MI_ASK_SIMULATE_DATA
        # Convert the data['data'] value from a string to a dictionary
        data_dict = json.loads(data["data"])
        # Get the first item in the records list
        record = data_dict["records"][0]
        # Replace the query and time values with user input
        record["query"] = input("Enter the new query: ")
        record["time"] = int(time.time() * 1000)
        # Convert the updated data_dict back to a string and update the data['data'] value
        data["data"] = json.dumps(data_dict)
        await asyncio.sleep(1)

        return data

    def need_ask_gpt(self, record):
        if not record:
            return False
        query = record.get("query", "")
        return (
            self.in_conversation
            and not query.startswith(WAKEUP_KEYWORD)
            or query.lower().startswith(tuple(w.lower() for w in self.config.keyword))
        )

    def need_change_prompt(self, record):
        query = record.get("query", "")
        return query.startswith(tuple(self.config.change_prompt_keyword))

    def _change_prompt(self, new_prompt):
        new_prompt = re.sub(
            rf"^({'|'.join(self.config.change_prompt_keyword)})", "", new_prompt
        )
        new_prompt = "以下都" + new_prompt
        self.config.prompt = new_prompt

    async def get_latest_ask_from_xiaoai(self, session: ClientSession) -> dict | None:
        retries = 3
        for i in range(retries):
            try:
                timeout = ClientTimeout(total=15)
                r = await session.get(
                    LATEST_ASK_API.format(
                        hardware=self.config.hardware,
                        timestamp=str(int(time.time() * 1000)),
                    ),
                    timeout=timeout,
                )
            except Exception as e:
                self.log.warning(
                    "Exception when getting latest ask from xiaoai: %s",
                    type(e).__name__,
                )
                continue
            try:
                data = await r.json()
            except Exception:
                self.log.warning("get latest ask from xiaoai error, retry")
                if i == 1:
                    # tricky way to fix #282 #272 # if it is the third time we re init all data
                    print("Maybe outof date trying to re init it")
                    await self._retry()
            else:
                return self._get_last_query(data)
        return None

    async def _retry(self):
        # the conversation API may reject a serviceToken that mina still
        # accepts, so renew it with passToken instead of reusing it
        await self.init_all_data(refresh_token=True)

    def _get_last_query(self, data: dict) -> dict | None:
        if d := data.get("data"):
            records = json.loads(d).get("records")
            if not records:
                return None
            last_record = records[0]
            timestamp = last_record.get("time")
            if timestamp > self.last_timestamp:
                try:
                    self.last_record.put_nowait(last_record)
                    self.last_timestamp = timestamp
                    return last_record
                except asyncio.QueueFull:
                    pass
        return None

    async def do_tts(self, value):
        if not self.config.use_command:
            try:
                await self.mina_service.text_to_speech(self.device_id, value)
            except Exception:
                pass
        else:
            await miio_command(
                self.miio_service,
                self.config.mi_did,
                f"{self.config.tts_command} {value}",
            )

    @functools.cached_property
    def tts(self) -> TTS:
        if self.config.tts == "mi":
            return MiTTS(self.mina_service, self.device_id, self.config)
        elif self.config.tts == "fish":
            return TetosLiveTTS(self.mina_service, self.device_id, self.config)
        else:
            return TetosFileTTS(self.mina_service, self.device_id, self.config)

    async def wait_for_tts_finish(self):
        while True:
            if not await self.get_if_xiaoai_is_playing():
                break
            await asyncio.sleep(1)

    @staticmethod
    def _normalize(message: str) -> str:
        message = message.strip().replace(" ", "--")
        message = message.replace("\n", "，")
        message = message.replace('"', "，")
        message = message.replace("*", "")
        return message

    async def ask_gpt(self, query: str) -> AsyncIterator[str]:
        if not self.config.stream:
            answer = await self.chatbot.ask(query, **self.config.gpt_options)
            message = self._normalize(answer) if answer else ""
            yield message
            return

        async def collect_stream(queue):
            async for message in self.chatbot.ask_stream(
                query, **self.config.gpt_options
            ):
                await queue.put(message)

        def done_callback(future):
            queue.put_nowait(EOF)
            if not future.cancelled() and (error := future.exception()):
                self.log.error("LLM stream failed: %s", type(error).__name__)

        self.polling_event.set()
        queue = asyncio.Queue()
        is_eof = False
        task = asyncio.create_task(collect_stream(queue))
        task.add_done_callback(done_callback)
        while True:
            if is_eof or not self.last_record.empty():
                break
            message = await queue.get()
            if message is EOF:
                break
            while not queue.empty():
                if (next_msg := queue.get_nowait()) is EOF:
                    is_eof = True
                    break
                message += next_msg
            if message:
                yield self._normalize(message)
        self.polling_event.clear()
        task.cancel()

    async def get_if_xiaoai_is_playing(self):
        playing_info = await self.mina_service.player_get_status(self.device_id)
        return (playing_info or {}).get("status") == 1

    async def stop_if_xiaoai_is_playing(self):
        is_playing = await self.get_if_xiaoai_is_playing()
        if is_playing:
            self.log.debug("Muting xiaoai")
            # stop it
            await self.mina_service.player_pause(self.device_id)

    async def wakeup_xiaoai(self):
        return await miio_command(
            self.miio_service,
            self.config.mi_did,
            f"{self.config.wakeup_command} {WAKEUP_KEYWORD} 0",
        )

    async def try_wakeup_xiaoai(self):
        try:
            await self.wakeup_xiaoai()
        except Exception as e:
            self.log.warning("XiaoAI wakeup failed: %s", type(e).__name__)

    async def run_forever(self):
        await self.init_all_data()
        task = asyncio.create_task(self.poll_latest_ask())
        assert task is not None  # to keep the reference to task, do not remove this
        print("Running xiaogpt now")
        while True:
            self.polling_event.set()
            new_record = await self.last_record.get()
            self.polling_event.clear()  # stop polling when processing the question
            query = new_record.get("query", "").strip()
            if query == self.config.start_conversation:
                if not self.in_conversation:
                    print("开始对话")
                    self.in_conversation = True
                    await self.try_wakeup_xiaoai()
                await self.stop_if_xiaoai_is_playing()
                continue
            elif query == self.config.end_conversation:
                if self.in_conversation:
                    print("结束对话")
                    self.in_conversation = False
                await self.stop_if_xiaoai_is_playing()
                continue

            # we can change prompt
            if self.need_change_prompt(new_record):
                self._change_prompt(new_record.get("query", ""))

            if not self.need_ask_gpt(new_record):
                self.log.debug("No new xiao ai record")
                continue

            # drop key words
            query = re.sub(rf"^({'|'.join(self.config.keyword)})", "", query)

            if self.config.mute_xiaoai:
                await self.stop_if_xiaoai_is_playing()
            else:
                # waiting for xiaoai speaker done
                await asyncio.sleep(8)
            try:
                answer = await self.speak(self.ask_gpt(query))
            except Exception as e:
                self.log.error("Speaker reply failed: %s", type(e).__name__)
            else:
                self._record_conversation(query, answer)
            if self.in_conversation:
                await self.try_wakeup_xiaoai()

    async def speak(self, text_stream: AsyncIterator[str]) -> str:
        first_chunk = await text_stream.__anext__()
        # Detect the language from the first chunk
        # Add suffix '-' because tetos expects it to exist when selecting voices
        # however, the nation code is never used.
        lang = detect_language(first_chunk) + "-"

        answer = [first_chunk]

        async def gen():  # reconstruct the generator
            yield first_chunk
            async for text in text_stream:
                answer.append(text)
                yield text

        await self.tts.synthesize(lang, gen())
        return "".join(answer)

    def _record_conversation(self, question: str, answer: str) -> None:
        if not self.conversation_log:
            return
        record = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "source": "speaker",
            "question": question,
            "answer": answer,
        }
        try:
            flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
            fd = os.open(self.conversation_log, flags, 0o600)
            with os.fdopen(fd, "a", encoding="utf-8") as file:
                os.fchmod(file.fileno(), 0o600)
                file.write(json.dumps(record, ensure_ascii=False) + "\n")
        except OSError as e:
            self.log.error("Conversation log write failed: %s", type(e).__name__)

    def _maybe_write_status(self) -> None:
        if not self.status_file or time.monotonic() - self._last_status_write < 30:
            return
        self._last_status_write = time.monotonic()
        path = Path(self.status_file)
        temp_path = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=path.parent, delete=False
            ) as file:
                temp_path = Path(file.name)
                os.fchmod(file.fileno(), 0o600)
                json.dump({"timestamp": time.time()}, file)
            os.replace(temp_path, path)
        except OSError as e:
            self.log.error("Speaker status write failed: %s", type(e).__name__)
            if temp_path:
                temp_path.unlink(missing_ok=True)
