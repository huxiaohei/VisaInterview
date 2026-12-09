"""公共小工具：环境变量、共享的 HTTP 连接、音频帧能量。"""
import array
import math
import os
import time

import httpx

# 与产品代码一致：地址读 LLM_BASE_URL（站点根地址，不带 /v1），密钥读 LLM_KEY
BASE = os.environ.get("LLM_BASE_URL", "https://aihubmix.com").rstrip("/")
WS_BASE = BASE.replace("https://", "wss://").replace("http://", "ws://")
RATE = 24000          # 全链路统一 24kHz 单声道 16 位 PCM
FRAME_MS = 20
FRAME_BYTES = RATE * FRAME_MS // 1000 * 2


def auth() -> dict:
    # 密钥只从环境变量读，不落盘、不打印
    return {"Authorization": "Bearer " + os.environ["LLM_KEY"]}


_client: httpx.AsyncClient | None = None


def http() -> httpx.AsyncClient:
    """全进程共用一个连接池，避免每轮重新握手。"""
    global _client
    if _client is None:
        _client = httpx.AsyncClient(timeout=httpx.Timeout(40, connect=10),
                                    limits=httpx.Limits(max_keepalive_connections=20, keepalive_expiry=120))
    return _client


def now_ms() -> float:
    return time.time() * 1000


def rms(frame: bytes) -> float:
    a = array.array("h")
    a.frombytes(frame[: len(frame) // 2 * 2])
    if not a:
        return 0.0
    return math.sqrt(sum(x * x for x in a) / len(a))


def wav_bytes(pcm: bytes) -> bytes:
    import struct
    return (b"RIFF" + struct.pack("<I", 36 + len(pcm)) + b"WAVEfmt " +
            struct.pack("<IHHIIHH", 16, 1, 1, RATE, RATE * 2, 2, 16) +
            b"data" + struct.pack("<I", len(pcm)) + pcm)


def describe(e: Exception) -> str:
    """异常的简短说明：类型，加上 HTTP / WebSocket 握手的状态码和返回体开头（不含请求头，所以不会带出密钥）。"""
    out = type(e).__name__
    resp = getattr(e, "response", None)
    if resp is not None:
        code = getattr(resp, "status_code", None)
        body = getattr(resp, "body", None)
        if body is None:
            try:
                body = resp.content
            except Exception:  # noqa: BLE001
                body = b""
        out += f" status={code} body={(body or b'')[:200].decode('utf-8', 'replace')}"
    return out
