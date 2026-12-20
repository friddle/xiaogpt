"""A small, authenticated web console for a private XiaoGPT deployment.

Run with ``python -m xiaogpt.admin``. Secrets are read from the environment or
the private XiaoGPT configuration file; this module never returns their values.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import hmac
import json
import os
import secrets
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, AsyncIterator
from urllib.parse import urlsplit

import aiohttp
import yaml
from aiohttp import web

from xiaogpt.admin_page import PAGE

HTTP_KEY = web.AppKey("admin_http", aiohttp.ClientSession)


@dataclass(frozen=True)
class AdminSettings:
    username: str
    password: str = field(repr=False)
    deepseek_key: str = field(repr=False)
    minimax_key_present: bool
    xiaomi_auth_present: bool
    xiaomi_did_present: bool
    xiaomi_token_path: Path
    hardware: str
    model: str
    prompt: str = field(repr=False)
    deepseek_url: str = "https://api.deepseek.com/chat/completions"
    host: str = "127.0.0.1"
    port: int = 8767
    conversation_log: Path = Path("/config/conversations.jsonl")
    speaker_status_file: Path = Path("/config/speaker-status.json")
    allow_short_password: bool = False

    @classmethod
    def from_env(cls) -> AdminSettings:
        password = os.environ.get("XIAOGPT_ADMIN_PASSWORD", "")
        allow_short_password = (
            os.environ.get("XIAOGPT_ADMIN_ALLOW_SHORT_PASSWORD") == "1"
        )
        minimum_length = 8 if allow_short_password else 16
        if len(password) < minimum_length:
            raise ValueError(
                f"XIAOGPT_ADMIN_PASSWORD must contain at least {minimum_length} characters"
            )

        config_path = Path(os.environ.get("XIAOGPT_CONFIG", "/config/config.yaml"))
        config: dict[str, Any] = {}
        if config_path.is_file():
            with config_path.open("r", encoding="utf-8") as file:
                parsed = yaml.safe_load(file) or {}
            if not isinstance(parsed, dict):
                raise ValueError("XIAOGPT_CONFIG must be a YAML or JSON mapping")
            config = parsed

        tts_options = config.get("tts_options") or {}
        if not isinstance(tts_options, dict):
            tts_options = {}
        configured_model = str(config.get("model") or os.getenv("XIAOGPT_MODEL") or "")
        model = os.getenv("DEEPSEEK_MODEL", "")
        if not model:
            model = (
                configured_model.split(":", 1)[1]
                if configured_model.startswith("deepseek:")
                else "deepseek-chat"
            )
        deepseek_key = (
            os.getenv("DEEPSEEK_API_KEY")
            or os.getenv("REPUBLIC_DEEPSEEK_API_KEY")
            or (
                config.get("api_key")
                if configured_model.startswith("deepseek:")
                else ""
            )
            or ""
        )
        token_path = Path(os.getenv("XIAOGPT_MI_TOKEN_PATH", "/config/.mi.token"))
        xiaomi_account = bool(os.getenv("MI_USER") or config.get("account"))
        xiaomi_password = bool(os.getenv("MI_PASS") or config.get("password"))
        xiaomi_cookie = bool(config.get("cookie"))
        return cls(
            username=os.getenv("XIAOGPT_ADMIN_USER", "admin"),
            password=password,
            deepseek_key=str(deepseek_key),
            minimax_key_present=bool(
                os.getenv("MINIMAX_API_KEY") or tts_options.get("api_key")
            ),
            xiaomi_auth_present=(xiaomi_account and xiaomi_password)
            or xiaomi_cookie
            or token_path.is_file(),
            xiaomi_did_present=bool(os.getenv("MI_DID") or config.get("mi_did")),
            xiaomi_token_path=token_path,
            hardware=str(config.get("hardware") or "未配置"),
            model=model,
            prompt=str(config.get("prompt") or "请用简短自然的中文回答。"),
            deepseek_url=os.getenv(
                "DEEPSEEK_API_URL", "https://api.deepseek.com/chat/completions"
            ),
            host=os.getenv("XIAOGPT_ADMIN_HOST", "127.0.0.1"),
            port=int(os.getenv("XIAOGPT_ADMIN_PORT", "8767")),
            conversation_log=Path(
                os.getenv("XIAOGPT_CONVERSATION_LOG", "/config/conversations.jsonl")
            ),
            speaker_status_file=Path(
                os.getenv("XIAOGPT_SPEAKER_STATUS_FILE", "/config/speaker-status.json")
            ),
            allow_short_password=allow_short_password,
        )


def _read_recent(path: Path, limit: int = 20) -> list[dict[str, str]]:
    """Return only expected fields from the private local dialogue log."""
    entries: deque[dict[str, str]] = deque(maxlen=limit)
    try:
        with path.open("r", encoding="utf-8") as file:
            for line in file:
                try:
                    value = json.loads(line)
                except (ValueError, TypeError):
                    continue
                if not isinstance(value, dict):
                    continue
                entries.append(
                    {
                        "timestamp": str(value.get("timestamp", ""))[:40],
                        "source": str(value.get("source", ""))[:20],
                        "question": str(value.get("question", ""))[:8000],
                        "answer": str(value.get("answer", ""))[:40000],
                    }
                )
    except FileNotFoundError:
        return []
    return list(reversed(entries))


def _append_dialogue(path: Path, question: str, answer: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    record = {
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "source": "web",
        "question": question,
        "answer": answer,
    }
    payload = (json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8")
    flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    descriptor = os.open(path, flags, 0o600)
    try:
        os.fchmod(descriptor, 0o600)
        remaining = memoryview(payload)
        while remaining:
            written = os.write(descriptor, remaining)
            if written == 0:
                raise OSError("Dialogue log write returned zero bytes")
            remaining = remaining[written:]
    finally:
        os.close(descriptor)


def _speaker_state(path: Path) -> str:
    try:
        with path.open("r", encoding="utf-8") as file:
            value = json.load(file)
        updated = float(value.get("timestamp", 0))
    except (OSError, ValueError, TypeError, AttributeError):
        return "unknown"
    return "running" if 0 <= time.time() - updated < 90 else "stale"


def _authenticated(request: web.Request, settings: AdminSettings) -> bool:
    auth = request.headers.get("Authorization", "")
    if not auth.startswith("Basic "):
        return False
    try:
        raw = base64.b64decode(auth[6:], validate=True).decode("utf-8")
        username, password = raw.split(":", 1)
    except (ValueError, UnicodeDecodeError, binascii.Error):
        return False
    return hmac.compare_digest(username, settings.username) and hmac.compare_digest(
        password, settings.password
    )


def _csrf_valid(request: web.Request, csrf_token: str) -> bool:
    if not hmac.compare_digest(request.headers.get("X-CSRF-Token", ""), csrf_token):
        return False
    if request.headers.get("Sec-Fetch-Site") == "cross-site":
        return False
    origin = request.headers.get("Origin")
    if origin:
        parsed = urlsplit(origin)
        if parsed.scheme not in ("http", "https") or parsed.netloc != request.host:
            return False
    return True


def _sse(event: str, data: dict[str, str]) -> bytes:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n".encode(
        "utf-8"
    )


async def _deepseek_deltas(content: aiohttp.StreamReader) -> AsyncIterator[str]:
    data_lines: list[str] = []
    saw_done = False
    async for raw_line in content:
        line = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
        if line.startswith("data:"):
            data_lines.append(line[5:].lstrip())
            continue
        if line or not data_lines:
            continue
        data = "\n".join(data_lines)
        data_lines.clear()
        if data == "[DONE]":
            saw_done = True
            break
        try:
            chunk = json.loads(data)
            delta = chunk["choices"][0]["delta"].get("content")
        except (ValueError, TypeError, KeyError, IndexError, AttributeError):
            continue
        if isinstance(delta, str) and delta:
            yield delta
    if not saw_done:
        raise RuntimeError("Incomplete upstream stream")


def create_app(settings: AdminSettings) -> web.Application:
    if len(settings.password) < (8 if settings.allow_short_password else 16):
        raise ValueError("Admin password is missing or too short")
    if not settings.username or ":" in settings.username:
        raise ValueError("Invalid admin username")

    csrf_token = secrets.token_urlsafe(32)

    @web.middleware
    async def security(request: web.Request, handler):
        if not _authenticated(request, settings):
            raise web.HTTPUnauthorized(
                headers={"WWW-Authenticate": 'Basic realm="XiaoGPT Admin"'}
            )
        if request.method not in ("GET", "HEAD") and not _csrf_valid(
            request, csrf_token
        ):
            raise web.HTTPForbidden(text="CSRF check failed")
        response = await handler(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    app = web.Application(middlewares=[security], client_max_size=16 * 1024)
    history: list[dict[str, str]] = []
    chat_lock = asyncio.Lock()
    started_at = time.time()

    async def startup(application: web.Application) -> None:
        timeout = aiohttp.ClientTimeout(total=None, sock_connect=15, sock_read=90)
        application[HTTP_KEY] = aiohttp.ClientSession(timeout=timeout)

    async def cleanup(application: web.Application) -> None:
        await application[HTTP_KEY].close()

    app.on_startup.append(startup)
    app.on_cleanup.append(cleanup)

    async def index(request: web.Request) -> web.Response:
        nonce = secrets.token_urlsafe(16)
        response = web.Response(
            text=PAGE.replace("__CSP_NONCE__", nonce),
            content_type="text/html",
            charset="utf-8",
        )
        response.headers["Content-Security-Policy"] = (
            "default-src 'none'; base-uri 'none'; form-action 'self'; "
            f"script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; "
            "connect-src 'self'; frame-ancestors 'none'"
        )
        return response

    async def status(request: web.Request) -> web.Response:
        return web.json_response(
            {
                "admin": "running",
                "uptime_seconds": int(time.time() - started_at),
                "speaker": _speaker_state(settings.speaker_status_file),
                "hardware": settings.hardware,
                "model": settings.model,
                "configured": {
                    "deepseek_key": bool(settings.deepseek_key),
                    "minimax_key": settings.minimax_key_present,
                    "xiaomi_auth": settings.xiaomi_auth_present,
                    "xiaomi_did": settings.xiaomi_did_present,
                    "xiaomi_token_cached": settings.xiaomi_token_path.is_file(),
                },
                "csrf_token": csrf_token,
            }
        )

    async def recent(request: web.Request) -> web.Response:
        return web.json_response({"items": _read_recent(settings.conversation_log)})

    async def chat(request: web.Request) -> web.StreamResponse:
        try:
            payload = await request.json()
        except (ValueError, TypeError):
            raise web.HTTPBadRequest(text="Invalid JSON") from None
        question = payload.get("question") if isinstance(payload, dict) else None
        if not isinstance(question, str) or not question.strip():
            raise web.HTTPBadRequest(text="Question is required")
        question = question.strip()
        if len(question) > 4000:
            raise web.HTTPRequestEntityTooLarge(
                max_size=4000, actual_size=len(question)
            )
        if not settings.deepseek_key:
            raise web.HTTPServiceUnavailable(text="DeepSeek API key is not configured")

        response = web.StreamResponse(
            status=200,
            headers={
                "Content-Type": "text/event-stream; charset=utf-8",
                "Cache-Control": "no-store, no-transform",
                "X-Accel-Buffering": "no",
            },
        )
        await response.prepare(request)
        answer: list[str] = []
        completed = False
        try:
            async with chat_lock:
                messages = [
                    {"role": "system", "content": settings.prompt},
                    *history,
                    {"role": "user", "content": question},
                ]
                async with app[HTTP_KEY].post(
                    settings.deepseek_url,
                    headers={
                        "Authorization": f"Bearer {settings.deepseek_key}",
                        "Content-Type": "application/json",
                        "Accept": "text/event-stream",
                    },
                    json={
                        "model": settings.model,
                        "messages": messages,
                        "stream": True,
                    },
                ) as upstream:
                    if upstream.status != 200:
                        await response.write(
                            _sse(
                                "error", {"message": f"DeepSeek HTTP {upstream.status}"}
                            )
                        )
                    else:
                        async for delta in _deepseek_deltas(upstream.content):
                            answer.append(delta)
                            await response.write(_sse("delta", {"text": delta}))
                        completed = True
                        full_answer = "".join(answer)
                        history.extend(
                            [
                                {"role": "user", "content": question},
                                {"role": "assistant", "content": full_answer},
                            ]
                        )
                        del history[:-20]
                        try:
                            _append_dialogue(
                                settings.conversation_log, question, full_answer
                            )
                        except OSError:
                            # Dialogue remains usable if the volume is read-only.
                            pass
                        await response.write(_sse("done", {"message": "完成"}))
        except (aiohttp.ClientError, asyncio.TimeoutError, RuntimeError):
            await response.write(
                _sse("error", {"message": "DeepSeek 连接或流式响应失败"})
            )
        except ConnectionResetError:
            return response
        finally:
            if not completed:
                answer.clear()
            try:
                await response.write_eof()
            except ConnectionResetError:
                pass
        return response

    app.router.add_get("/", index)
    app.router.add_get("/api/status", status)
    app.router.add_get("/api/recent", recent)
    app.router.add_post("/api/chat", chat)
    return app


def main() -> None:
    settings = AdminSettings.from_env()
    web.run_app(
        create_app(settings), host=settings.host, port=settings.port, access_log=None
    )


if __name__ == "__main__":
    main()
