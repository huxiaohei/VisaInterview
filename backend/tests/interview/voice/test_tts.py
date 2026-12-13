"""流式合成客户端：SSE 解析、用量、重试。用 httpx 的假传输，不联网。"""

import base64
import json

import httpx
import pytest

from app.interview.voice.tts import RelaySynthesizer, SynthesisError


def sse(*events: dict) -> bytes:
    lines = [f"data: {json.dumps(e)}\n\n" for e in events] + ["data: [DONE]\n\n"]
    return "".join(lines).encode()


def delta(pcm: bytes) -> dict:
    return {"type": "speech.audio.delta", "audio": base64.b64encode(pcm).decode()}


DONE = {"type": "speech.audio.done", "usage": {"input_tokens": 10, "output_tokens": 40}}


def make(handler, **kw) -> RelaySynthesizer:
    return RelaySynthesizer(
        base_url="http://voice.test",
        headers={"Authorization": "Bearer test-key"},
        model="fake-tts",
        voices={"zh": "coral", "en": "ash"},
        instructions={"zh": "像签证官。", "en": "Like an officer."},
        first_chunk_seconds=1,
        retries=kw.pop("retries", 1),
        client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        **kw,
    )


async def collect(tts, text, language="zh") -> bytes:
    return b"".join([chunk async for chunk in tts.stream(text, language)])


async def test_streams_pcm_and_counts_usage():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.headers["Authorization"], json.loads(request.content)))
        # 第一块是奇数个字节：半个采样要留到下一块拼上
        return httpx.Response(
            200, content=sse(delta(b"\x01\x02\x03"), delta(b"\x04\x05\x06"), DONE)
        )

    tts = make(handler)
    assert await collect(tts, "你这次去美国做什么？") == b"\x01\x02\x03\x04\x05\x06"
    auth, body = seen[0]
    assert auth == "Bearer test-key"
    assert body == {
        "model": "fake-tts",
        "input": "你这次去美国做什么？",
        "voice": "coral",
        "instructions": "像签证官。",
        "response_format": "pcm",
        "stream_format": "sse",
    }
    await collect(tts, "What is the purpose of your trip?", "en")
    assert seen[1][1]["voice"] == "ash" and seen[1][1]["instructions"] == "Like an officer."
    assert tts.usage == {
        "model": "fake-tts",
        "requests": 2,
        "chars": 10 + 33,
        "input_tokens": 20,
        "output_tokens": 80,
        "failures": 0,
    }


async def test_chunks_are_whole_samples():
    def handler(request):
        return httpx.Response(200, content=sse(delta(b"\x01\x02\x03"), delta(b"\x04"), DONE))

    chunks = [c async for c in make(handler).stream("好。", "zh")]
    assert chunks == [b"\x01\x02", b"\x03\x04"]


async def test_retries_once_when_nothing_was_sent_yet():
    calls = []

    def handler(request):
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(502, content=b"bad gateway")
        return httpx.Response(200, content=sse(delta(b"\x01\x02"), DONE))

    tts = make(handler)
    assert await collect(tts, "好。") == b"\x01\x02"
    assert len(calls) == 2 and tts.usage["failures"] == 1


async def test_gives_up_with_an_error_that_does_not_leak_the_key():
    def handler(request):
        return httpx.Response(500, content=b"boom")

    tts = make(handler, retries=1)
    with pytest.raises(SynthesisError) as err:
        await collect(tts, "好。")
    assert "test-key" not in str(err.value) and "500" in str(err.value)
    assert tts.usage["failures"] == 2


async def test_speed_is_sent_per_language_and_left_out_at_normal_speed():
    seen = []

    def handler(request):
        seen.append(json.loads(request.content))
        return httpx.Response(200, content=sse(delta(b"\x01\x02"), DONE))

    tts = make(handler, speeds={"zh": 1.2, "en": 1.0})
    await collect(tts, "好。")
    await collect(tts, "OK.", "en")
    assert seen[0]["speed"] == 1.2
    assert "speed" not in seen[1]
