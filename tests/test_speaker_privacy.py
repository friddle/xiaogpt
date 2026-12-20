"""Offline checks for the speaker's private storage and audio serving."""

from __future__ import annotations

import functools
import json
import os
import stat
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from aiohttp import web

from xiaogpt.config import Config
from xiaogpt.tts.file import HTTPRequestHandler, TetosFileTTS
from xiaogpt.tts.minimax import MinimaxSpeaker
from xiaogpt.xiaogpt import MiGPT


class SpeakerPrivacyTests(unittest.IsolatedAsyncioTestCase):
    async def test_default_conversation_and_private_files(self):
        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory) / "conversations.jsonl"
            status = Path(directory) / "speaker-status.json"
            with patch.dict(
                os.environ,
                {
                    "XIAOGPT_CONVERSATION_LOG": str(log),
                    "XIAOGPT_SPEAKER_STATUS_FILE": str(status),
                },
            ):
                speaker = MiGPT(Config(model="deepseek:deepseek-chat"))
            try:
                self.assertTrue(speaker.in_conversation)
                speaker._record_conversation("私密问题", "私密回答")
                speaker._maybe_write_status()
                record = json.loads(log.read_text().strip())
                self.assertEqual(record["source"], "speaker")
                self.assertEqual(record["question"], "私密问题")
                self.assertEqual(record["answer"], "私密回答")
                self.assertEqual(stat.S_IMODE(log.stat().st_mode), 0o600)
                self.assertEqual(stat.S_IMODE(status.stat().st_mode), 0o600)
                self.assertGreater(json.loads(status.read_text())["timestamp"], 0)
            finally:
                await speaker.close()

        with patch.dict(os.environ, {}, clear=True):
            speaker = MiGPT(
                Config(model="deepseek:deepseek-chat", auto_conversation=False)
            )
        try:
            self.assertFalse(speaker.in_conversation)
        finally:
            await speaker.close()

    async def test_minimax_t2a_v2_uses_bearer_without_group_id(self):
        requests = []

        async def synthesize(request):
            requests.append((dict(request.headers), await request.json(), request.query))
            return web.json_response(
                {"base_resp": {"status_code": 0}, "data": {"audio": "fffb"}}
            )

        app = web.Application()
        app.router.add_post("/v1/t2a_v2", synthesize)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        try:
            with tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "output.mp3"
                with patch("xiaogpt.tts.minimax.API_URL", f"http://127.0.0.1:{port}/v1/t2a_v2"):
                    duration = await MinimaxSpeaker(api_key="test-key").synthesize(
                        "你好", path
                    )
                self.assertEqual(path.read_bytes(), bytes.fromhex("fffb"))
                self.assertGreater(duration, 0)
            headers, payload, query = requests[0]
            self.assertEqual(headers["Authorization"], "Bearer test-key")
            self.assertEqual(payload["text"], "你好")
            self.assertFalse(query)
        finally:
            await runner.cleanup()


class AudioServerTests(unittest.TestCase):
    def test_minimax_file_tts_does_not_need_tetos(self):
        with patch.dict(os.environ, {"MINIMAX_API_KEY": "test-key"}):
            with patch.object(TetosFileTTS, "_start_http_server"):
                tts = TetosFileTTS(
                    None, "speaker", Config(tts="minimax", model="deepseek:deepseek-chat")
                )
        self.assertIsInstance(tts.speaker, MinimaxSpeaker)
        tts.dirname.cleanup()

    def test_only_random_audio_names_are_served(self):
        with tempfile.TemporaryDirectory() as directory:
            name = "a" * 32 + ".mp3"
            (Path(directory) / name).write_bytes(b"audio")
            (Path(directory) / "private.txt").write_text("secret")
            server = ThreadingHTTPServer(
                ("127.0.0.1", 0),
                functools.partial(HTTPRequestHandler, directory=directory),
            )
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            base = f"http://127.0.0.1:{server.server_address[1]}"
            try:
                for path in ("/", "/private.txt", "/short.mp3", "/../private.txt"):
                    with self.assertRaises(urllib.error.HTTPError) as error:
                        urllib.request.urlopen(base + path, timeout=2)
                    self.assertEqual(error.exception.code, 404)
                    error.exception.close()
                with urllib.request.urlopen(base + "/" + name, timeout=2) as response:
                    self.assertEqual(response.read(), b"audio")
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=2)
