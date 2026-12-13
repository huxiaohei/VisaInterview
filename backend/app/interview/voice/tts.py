"""流式合成：把面试官的一句话变成音频，边合成边给。

走中转站的 /v1/audio/speech，加 stream_format: "sse" 才是流式（否则整段合成完才返回）。
一次只送一句：2026-12-07 实测几百字的长文本会卡住不返回。输出是 24kHz 单声道 16 位 PCM。
"""

import base64
import json
import logging
from collections.abc import AsyncIterator
from typing import Protocol

import httpx

logger = logging.getLogger(__name__)


class SynthesisError(RuntimeError):
    """这一句没合成出来（重试之后仍然失败）。"""


class Synthesizer(Protocol):
    """VoiceSession 需要的合成接口。测试里换成假的。"""

    usage: dict

    def stream(self, text: str, language: str) -> AsyncIterator[bytes]: ...


_client: httpx.AsyncClient | None = None


def shared_client() -> httpx.AsyncClient:
    """全进程共用一个连接池，免得每句话重新握手。"""
    global _client
    if _client is None:
        _client = httpx.AsyncClient(
            limits=httpx.Limits(max_keepalive_connections=20, keepalive_expiry=120)
        )
    return _client


class RelaySynthesizer:
    def __init__(
        self,
        *,
        base_url: str,
        headers: dict[str, str],
        model: str,
        voices: dict[str, str],
        instructions: dict[str, str],
        first_chunk_seconds: float,
        speeds: dict[str, float] | None = None,
        retries: int,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._url = f"{base_url}/v1/audio/speech"
        self._headers = headers
        self._model = model
        self._voices = voices
        self._instructions = instructions
        self._speeds = speeds or {}
        # 读超时管的是"两块音频之间最多等多久"，第一块也算
        self._timeout = httpx.Timeout(first_chunk_seconds, connect=5.0)
        self._retries = retries
        self._client = client or shared_client()
        self.usage: dict = {
            "model": model,
            "requests": 0,
            "chars": 0,
            "input_tokens": 0,
            "output_tokens": 0,
            "failures": 0,
        }

    async def stream(self, text: str, language: str) -> AsyncIterator[bytes]:
        """逐块给出这句话的音频。每块都是整数个采样。

        还没给出任何音频就失败时重试；已经给出一部分后失败就到此为止（不重头再说一遍）。
        """
        body = {
            "model": self._model,
            "input": text,
            "voice": self._voices[language],
            "instructions": self._instructions[language],
            "response_format": "pcm",
            "stream_format": "sse",
        }
        speed = self._speeds.get(language, 1.0)
        if speed != 1.0:
            body["speed"] = speed
        for attempt in range(self._retries + 1):
            started = False
            try:
                async for chunk in self._once(body):
                    started = True
                    yield chunk
                self.usage["requests"] += 1
                self.usage["chars"] += len(text)
                return
            except (httpx.HTTPError, ValueError) as exc:
                self.usage["failures"] += 1
                reason = _describe(exc)
                logger.warning("语音合成失败（第 %d 次）：%s", attempt + 1, reason)
                if started:
                    return
                if attempt == self._retries:
                    raise SynthesisError(f"语音合成失败：{reason}") from None

    async def _once(self, body: dict) -> AsyncIterator[bytes]:
        carry = b""  # 上一块末尾落单的半个采样
        async with self._client.stream(
            "POST", self._url, headers=self._headers, json=body, timeout=self._timeout
        ) as response:
            if response.status_code != 200:
                await response.aread()
                raise httpx.HTTPStatusError(
                    f"HTTP {response.status_code}", request=response.request, response=response
                )
            async for line in response.aiter_lines():
                if not line.startswith("data:") or line.strip() == "data: [DONE]":
                    continue
                event = json.loads(line[5:])
                if event.get("type") == "speech.audio.delta":
                    data = carry + base64.b64decode(event["audio"])
                    whole = len(data) // 2 * 2
                    carry = data[whole:]
                    if whole:
                        yield data[:whole]
                elif event.get("type") == "speech.audio.done":
                    usage = event.get("usage") or {}
                    self.usage["input_tokens"] += usage.get("input_tokens", 0)
                    self.usage["output_tokens"] += usage.get("output_tokens", 0)


def _describe(exc: BaseException) -> str:
    """异常的简短说明：类型和状态码。不含请求头，所以不会带出密钥。"""
    if isinstance(exc, httpx.HTTPStatusError):
        return f"HTTP {exc.response.status_code}"
    return type(exc).__name__
