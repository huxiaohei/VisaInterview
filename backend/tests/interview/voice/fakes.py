"""假的识别、合成和连接，给 VoiceSession 的测试用。"""

import asyncio
from collections import deque

from app.interview.voice.tts import SynthesisError

CHUNK = b"\x10\x20" * 2400  # 0.1 秒的音频


class FakeTranscriber:
    def __init__(self) -> None:
        self.texts: deque[str] = deque()  # 之后每次 commit 依次返回的文字
        self.partial_text = ""
        self.frames = 0
        self.commits = 0
        self.discards = 0
        self.closed = False
        self.gate: asyncio.Event | None = None  # 设了就卡住 commit，直到 set()
        self.fail_start = False
        self.usage = {
            "model": "fake-asr",
            "requests": 0,
            "seconds_sent": 0.0,
            "seconds_billed": 0,
            "reconnects": 0,
        }

    async def start(self) -> None:
        if self.fail_start:
            raise ConnectionError("连不上语音识别服务")

    async def append(self, frame: bytes) -> None:
        self.frames += 1
        self.usage["seconds_sent"] = round(self.frames * 0.02, 2)

    async def commit(self) -> str:
        self.commits += 1
        text = self.texts.popleft() if self.texts else ""
        if self.gate is not None:
            await self.gate.wait()
        self.usage["requests"] += 1
        return text

    def partial(self) -> str:
        return self.partial_text

    async def discard(self) -> None:
        self.discards += 1

    async def close(self) -> None:
        self.closed = True


class FakeSynthesizer:
    def __init__(self) -> None:
        self.spoken: list[str] = []
        self.gate: asyncio.Event | None = None  # 卡在第一块音频之前
        self.mid_gate: asyncio.Event | None = None  # 卡在第一块和第二块之间
        self.fail = False
        self.usage = {
            "model": "fake-tts",
            "requests": 0,
            "chars": 0,
            "input_tokens": 0,
            "output_tokens": 0,
            "failures": 0,
        }

    async def stream(self, text: str, language: str):
        self.spoken.append(text)
        if self.gate is not None:
            await self.gate.wait()
        if self.fail:
            raise SynthesisError("语音合成失败：HTTP 500")
        yield CHUNK
        if self.mid_gate is not None:
            await self.mid_gate.wait()
        yield CHUNK
        self.usage["requests"] += 1
        self.usage["chars"] += len(text)


class FakeTransport:
    def __init__(self) -> None:
        self.sent: list[dict | bytes] = []

    async def send_json(self, message: dict) -> None:
        self.sent.append(message)

    async def send_bytes(self, data: bytes) -> None:
        self.sent.append(data)

    def of(self, kind: str) -> list[dict]:
        return [m for m in self.sent if isinstance(m, dict) and m["type"] == kind]

    def last(self, kind: str) -> dict:
        return self.of(kind)[-1]

    @property
    def audio_bytes(self) -> int:
        return sum(len(m) for m in self.sent if isinstance(m, bytes))
