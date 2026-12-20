import asyncio
import functools
import os
import random
import re
import secrets
import socket
import tempfile
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import AsyncIterator

from miservice import MiNAService

from xiaogpt.config import Config
from xiaogpt.tts.base import TTS, logger
from xiaogpt.utils import get_hostname


class HTTPRequestHandler(SimpleHTTPRequestHandler):
    def do_GET(self):
        if not re.fullmatch(r"/[A-Za-z0-9_-]{32}\.mp3", self.path):
            self.send_error(404)
            return
        super().do_GET()

    def do_HEAD(self):
        if not re.fullmatch(r"/[A-Za-z0-9_-]{32}\.mp3", self.path):
            self.send_error(404)
            return
        super().do_HEAD()

    def list_directory(self, path):
        self.send_error(404)
        return None

    def log_message(self, format, *args):
        pass

    def log_error(self, format, *args):
        pass

    def copyfile(self, source, outputfile):
        try:
            super().copyfile(source, outputfile)
        except (socket.error, ConnectionResetError, BrokenPipeError):
            # ignore this or TODO find out why the error later
            pass


class TetosFileTTS(TTS):
    """A TTS model that generates audio files locally and plays them via URL."""

    def __init__(
        self, mina_service: MiNAService, device_id: str, config: Config
    ) -> None:
        super().__init__(mina_service, device_id, config)
        self.dirname = tempfile.TemporaryDirectory(prefix="xiaogpt-tts-")

        assert config.tts and config.tts != "mi"
        if config.tts == "minimax":
            from xiaogpt.tts.minimax import MinimaxSpeaker

            speaker_cls = MinimaxSpeaker
        else:
            from tetos import get_speaker

            speaker_cls = get_speaker(config.tts)
        try:
            self.speaker = speaker_cls(**config.tts_options)
        except TypeError as e:
            raise ValueError(f"{e}. Please add them via `tts_options` config") from e
        self._start_http_server()

    async def make_audio_file(self, lang: str, text: str) -> tuple[Path, float]:
        path = Path(self.dirname.name) / f"{secrets.token_urlsafe(24)}.mp3"
        duration = await self.speaker.synthesize(text, path, lang=lang)
        return path, duration

    async def synthesize(self, lang: str, text_stream: AsyncIterator[str]) -> None:
        queue: asyncio.Queue[tuple[str, float]] = asyncio.Queue()
        finished = asyncio.Event()

        async def worker():
            async for text in text_stream:
                path, duration = await self.make_audio_file(lang, text)
                url = f"http://{self.hostname}:{self.port}/{path.name}"
                await queue.put((url, duration))
            finished.set()

        task = asyncio.create_task(worker())

        while True:
            try:
                url, duration = queue.get_nowait()
            except asyncio.QueueEmpty:
                if finished.is_set():
                    break
                else:
                    await asyncio.sleep(0.1)
                    continue
            await asyncio.gather(
                self.mina_service.play_by_url(self.device_id, url, _type=1),
                self.wait_for_duration(duration),
            )
        await task

    def _start_http_server(self):
        # set the port range
        port_range = range(8050, 8090)
        # get a random port from the range
        self.port = int(os.getenv("XIAOGPT_PORT", random.choice(port_range)))
        # create the server
        handler = functools.partial(HTTPRequestHandler, directory=self.dirname.name)
        self.hostname = get_hostname()
        bind_host = os.getenv("XIAOGPT_BIND_HOST", self.hostname)
        httpd = ThreadingHTTPServer((bind_host, self.port), handler)
        # start the server in a new thread
        server_thread = threading.Thread(target=httpd.serve_forever)
        server_thread.daemon = True
        server_thread.start()

        logger.info(f"Serving on {self.hostname}:{self.port}")
