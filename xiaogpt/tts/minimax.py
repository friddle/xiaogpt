"""MiniMax T2A v2 synthesis with bearer authentication and no GroupId."""

from __future__ import annotations

import os
from pathlib import Path

from aiohttp import ClientSession, ClientTimeout


API_URL = "https://api.minimax.chat/v1/t2a_v2"


class MinimaxSpeaker:
    def __init__(
        self,
        api_key: str | None = None,
        model: str = "speech-02-hd",
        voice: str = "female-shaonv",
        speed: float = 1.0,
        vol: float = 3.0,
        pitch: int = 0,
    ) -> None:
        self.api_key = api_key or os.getenv("MINIMAX_API_KEY", "")
        if not self.api_key:
            raise ValueError("MINIMAX_API_KEY is required for MiniMax TTS")
        self.model = model
        self.voice = voice
        self.speed = speed
        self.vol = vol
        self.pitch = pitch

    async def synthesize(self, text: str, out_file: str | Path, lang: str = "zh-") -> float:
        payload = {
            "model": self.model,
            "text": text,
            "stream": False,
            "voice_setting": {
                "voice_id": self.voice,
                "speed": self.speed,
                "vol": self.vol,
                "pitch": self.pitch,
            },
            "audio_setting": {
                "sample_rate": 32000,
                "bitrate": 128000,
                "format": "mp3",
                "channel": 1,
            },
        }
        headers = {"Authorization": f"Bearer {self.api_key}"}
        async with ClientSession(timeout=ClientTimeout(total=60)) as session:
            async with session.post(API_URL, json=payload, headers=headers) as response:
                if response.status != 200:
                    raise RuntimeError(f"MiniMax TTS HTTP {response.status}")
                result = await response.json()
        code = result.get("base_resp", {}).get("status_code", 0)
        if code != 0:
            raise RuntimeError(f"MiniMax TTS error code {code}")
        try:
            audio = bytes.fromhex(result["data"]["audio"])
        except (KeyError, TypeError, ValueError) as e:
            raise RuntimeError("MiniMax TTS returned invalid audio") from e
        if not audio:
            raise RuntimeError("MiniMax TTS returned empty audio")
        Path(out_file).write_bytes(audio)
        return len(audio) * 8 / 128000
