"""Exercise the admin boundary and streaming flow with a local fake provider."""

import base64
import json
import os
import stat
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from xiaogpt.admin import AdminSettings, create_app


class AdminTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.home = Path(self.temporary.name)
        self.calls = []
        self.provider_status = 200

        async def provider(request):
            self.calls.append(
                {
                    "authorization": request.headers.get("Authorization"),
                    "body": await request.json(),
                }
            )
            if self.provider_status != 200:
                return web.Response(
                    status=self.provider_status, text="private provider error"
                )
            response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
            await response.prepare(request)
            for text in ("你好，", "世界。"):
                payload = {
                    "choices": [{"delta": {"content": text}}],
                }
                await response.write(
                    f"data: {json.dumps(payload, ensure_ascii=False)}\n\n".encode()
                )
            await response.write(b"data: [DONE]\n\n")
            await response.write_eof()
            return response

        upstream = web.Application()
        upstream.router.add_post("/chat", provider)
        self.upstream = TestServer(upstream)
        await self.upstream.start_server()
        self.addAsyncCleanup(self.upstream.close)

        self.settings = AdminSettings(
            username="admin",
            password="a-long-private-password",
            deepseek_key="test-secret-key",
            minimax_key_present=True,
            xiaomi_auth_present=True,
            xiaomi_did_present=True,
            xiaomi_token_path=self.home / ".mi.token",
            hardware="S12",
            model="deepseek-chat",
            prompt="Respond briefly.",
            deepseek_url=str(self.upstream.make_url("/chat")),
            conversation_log=self.home / "conversations.jsonl",
            speaker_status_file=self.home / "speaker-status.json",
        )
        self.server = TestServer(create_app(self.settings))
        self.client = TestClient(self.server)
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        credentials = base64.b64encode(b"admin:a-long-private-password").decode()
        self.auth = {"Authorization": f"Basic {credentials}"}

    async def csrf(self):
        response = await self.client.get("/api/status", headers=self.auth)
        self.assertEqual(response.status, 200)
        return (await response.json())["csrf_token"]

    async def test_authentication_csrf_and_origin(self):
        response = await self.client.get("/api/status")
        self.assertEqual(response.status, 401)
        self.assertIn("Basic", response.headers["WWW-Authenticate"])
        response = await self.client.get(
            "/api/status", headers={"Authorization": "Basic !!!"}
        )
        self.assertEqual(response.status, 401)
        token = await self.csrf()
        response = await self.client.post(
            "/api/chat", headers=self.auth, json={"question": "test"}
        )
        self.assertEqual(response.status, 403)
        response = await self.client.post(
            "/api/chat",
            headers={**self.auth, "X-CSRF-Token": token, "Origin": "https://evil.test"},
            json={"question": "test"},
        )
        self.assertEqual(response.status, 403)
        self.assertFalse(self.calls)

    async def test_status_and_page_do_not_expose_secrets(self):
        response = await self.client.get("/api/status", headers=self.auth)
        content = await response.text()
        self.assertEqual(response.status, 200)
        self.assertNotIn("test-secret-key", content)
        self.assertNotIn("a-long-private-password", content)
        value = json.loads(content)
        self.assertEqual(value["speaker"], "unknown")
        self.assertTrue(value["configured"]["deepseek_key"])
        self.assertTrue(value["configured"]["minimax_key"])
        self.assertNotIn("minimax_group", value["configured"])
        response = await self.client.get("/", headers=self.auth)
        page = await response.text()
        self.assertIn("小爱对话后台", page)
        self.assertIn("Content-Security-Policy", response.headers)
        self.assertNotIn("test-secret-key", page)
        self.assertNotIn("http://", page)
        self.assertNotIn("https://", page)

    async def test_streaming_conversation_and_private_log(self):
        token = await self.csrf()
        headers = {**self.auth, "X-CSRF-Token": token}
        response = await self.client.post(
            "/api/chat", headers=headers, json={"question": "第一句"}
        )
        body = await response.text()
        self.assertEqual(response.status, 200)
        self.assertEqual(
            response.headers["Content-Type"], "text/event-stream; charset=utf-8"
        )
        self.assertIn('event: delta\ndata: {"text": "你好，"}', body)
        self.assertIn('event: delta\ndata: {"text": "世界。"}', body)
        self.assertIn("event: done", body)
        self.assertEqual(self.calls[0]["authorization"], "Bearer test-secret-key")
        self.assertEqual(
            self.calls[0]["body"]["messages"],
            [
                {"role": "system", "content": "Respond briefly."},
                {"role": "user", "content": "第一句"},
            ],
        )
        response = await self.client.post(
            "/api/chat", headers=headers, json={"question": "第二句"}
        )
        self.assertIn("event: done", await response.text())
        self.assertEqual(
            self.calls[1]["body"]["messages"][1:3],
            [
                {"role": "user", "content": "第一句"},
                {"role": "assistant", "content": "你好，世界。"},
            ],
        )
        self.assertEqual(
            stat.S_IMODE(self.settings.conversation_log.stat().st_mode), 0o600
        )
        response = await self.client.get("/api/recent", headers=self.auth)
        records = (await response.json())["items"]
        self.assertEqual([item["question"] for item in records], ["第二句", "第一句"])
        self.assertEqual(records[0]["source"], "web")

    async def test_upstream_error_is_sanitized(self):
        self.provider_status = 401
        token = await self.csrf()
        response = await self.client.post(
            "/api/chat",
            headers={**self.auth, "X-CSRF-Token": token},
            json={"question": "hello"},
        )
        content = await response.text()
        self.assertIn("DeepSeek HTTP 401", content)
        self.assertNotIn("private provider error", content)
        self.assertNotIn("test-secret-key", content)
        self.assertFalse(self.settings.conversation_log.exists())


class SettingsTests(unittest.TestCase):
    def test_missing_admin_password_fails_closed(self):
        with patch.dict(
            os.environ,
            {
                "XIAOGPT_ADMIN_PASSWORD": "",
                "XIAOGPT_ADMIN_ALLOW_SHORT_PASSWORD": "0",
            },
        ):
            with self.assertRaisesRegex(ValueError, "at least 16"):
                AdminSettings.from_env()

    def test_short_admin_password_requires_explicit_private_opt_in(self):
        overrides = {
            "XIAOGPT_ADMIN_USER": "example",
            "XIAOGPT_ADMIN_PASSWORD": "sample-pass12",
            "XIAOGPT_ADMIN_ALLOW_SHORT_PASSWORD": "0",
            "XIAOGPT_CONFIG": "/nonexistent/xiaogpt-test-config.json",
        }
        with patch.dict(os.environ, overrides):
            with self.assertRaisesRegex(ValueError, "at least 16"):
                AdminSettings.from_env()
            os.environ["XIAOGPT_ADMIN_ALLOW_SHORT_PASSWORD"] = "1"
            settings = AdminSettings.from_env()
        self.assertEqual(settings.username, "example")
        self.assertTrue(settings.allow_short_password)
        create_app(settings)

    def test_config_secret_values_are_hidden_from_repr(self):
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "config.yaml"
            config_path.write_text(
                "model: deepseek:deepseek-chat\n"
                "api_key: deepseek-private-key\n"
                "tts_options:\n  api_key: minimax-private-key\n"
                "account: xiaomi-user\npassword: xiaomi-private-password\n"
                "hardware: S12\nmi_did: private-did\n",
                encoding="utf-8",
            )
            with patch.dict(
                os.environ,
                {
                    "XIAOGPT_ADMIN_PASSWORD": "a-long-private-password",
                    "XIAOGPT_CONFIG": str(config_path),
                    "DEEPSEEK_API_KEY": "",
                    "REPUBLIC_DEEPSEEK_API_KEY": "",
                    "MI_USER": "",
                    "MI_PASS": "",
                    "MI_DID": "",
                    "MINIMAX_API_KEY": "",
                },
            ):
                settings = AdminSettings.from_env()
        self.assertEqual(settings.deepseek_key, "deepseek-private-key")
        self.assertTrue(settings.minimax_key_present)
        self.assertTrue(settings.xiaomi_auth_present)
        self.assertNotIn("deepseek-private-key", repr(settings))
        self.assertNotIn("a-long-private-password", repr(settings))
        self.assertNotIn("xiaomi-private-password", repr(settings))

    def test_private_json_config_detects_provider_keys(self):
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "config.json"
            config_path.write_text(
                json.dumps(
                    {
                        "model": "deepseek:deepseek-chat",
                        "api_key": "json-deepseek-key",
                        "tts": "minimax",
                        "tts_options": {"api_key": "json-minimax-key"},
                        "hardware": "LX5A",
                        "mi_did": "local-device-id",
                    }
                ),
                encoding="utf-8",
            )
            with patch.dict(
                os.environ,
                {
                    "XIAOGPT_ADMIN_PASSWORD": "a-long-private-password",
                    "XIAOGPT_CONFIG": str(config_path),
                    "DEEPSEEK_API_KEY": "",
                    "REPUBLIC_DEEPSEEK_API_KEY": "",
                    "MINIMAX_API_KEY": "",
                    "MI_DID": "",
                },
            ):
                settings = AdminSettings.from_env()
        self.assertEqual(settings.deepseek_key, "json-deepseek-key")
        self.assertTrue(settings.minimax_key_present)
        self.assertEqual(settings.hardware, "LX5A")
        self.assertTrue(settings.xiaomi_did_present)


if __name__ == "__main__":
    unittest.main()
