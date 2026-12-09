"""流式识别：把申请人的音频送给中转站的实时转写接口，拿回文字。

用法（一句话）：开口后逐帧 append → 说完时 commit() 拿整句；
说到一半时 partial() 是已经出来的部分文字。
服务端自己的"说完判定"关掉了，什么时候算说完由我们的 Endpointer 决定。

2026-12-08 实测的接口行为（gpt-live-transcribe）：
- 音频边送边出字（delta 事件，带 item_id），比说话晚约 1.5 秒；不提交也有。
- commit 之后约 1 秒给出整句（completed 事件，带 usage.seconds）。
- 提交不足 100 毫秒的音频会报 input_audio_buffer_commit_empty。
- clear 之后旧的那段不再出字，新送的音频是新的 item。
"""

import asyncio
import base64
import json
import logging
from collections import deque
from typing import Protocol

import websockets

from app.interview.voice.audio import FRAME_MS, RATE

logger = logging.getLogger(__name__)

_EVENT = "conversation.item.input_audio_transcription."
_MIN_COMMIT_MS = 100
_CONNECT_SECONDS = 10


class Transcriber(Protocol):
    """VoiceSession 需要的识别接口。测试里换成假的。"""

    usage: dict

    async def start(self) -> None: ...

    async def append(self, frame: bytes) -> None: ...

    async def commit(self) -> str: ...

    def partial(self) -> str: ...

    async def discard(self) -> None: ...

    async def close(self) -> None: ...


class RelayTranscriber:
    """中转站的实时转写客户端。连接断了自动重连；断线期间的音频丢掉，等着的结果用已有的部分文字顶上。"""

    def __init__(
        self, *, base_url: str, headers: dict[str, str], model: str, timeout: float
    ) -> None:
        ws_base = base_url.replace("https://", "wss://").replace("http://", "ws://")
        self._url = f"{ws_base}/v1/realtime?intent=transcription&model={model}"
        self._headers = headers
        self._model = model
        self._timeout = timeout
        self._ws: websockets.ClientConnection | None = None
        self._reader: asyncio.Task | None = None
        self._closed = False
        self.connected = False
        self._frames = 0  # 一共送出去多少帧
        self._buffered_ms = 0  # 上次提交之后送了多少音频
        self._text: dict[str, str] = {}  # 每个 item 已经出来的文字
        self._current: str | None = None  # 还没提交的那一段
        self._committed: set[str] = set()
        self._dropped: set[str] = set()
        self._clearing = False
        self._waiting: deque[asyncio.Future[str]] = deque()  # 已发 commit、还不知道是哪个 item
        self._by_item: dict[str, asyncio.Future[str]] = {}
        self._fallback: dict[asyncio.Future[str], str | None] = {}  # 超时或断线时用哪个 item 的文字
        self.usage: dict = {
            "model": model,
            "requests": 0,
            "seconds_sent": 0.0,
            "seconds_billed": 0,
            "reconnects": 0,
        }

    # ---------- 连接 ----------

    async def start(self) -> None:
        """连上识别服务。连不上抛 ConnectionError。"""
        try:
            await self._connect()
        except Exception as exc:
            raise ConnectionError(f"连不上语音识别服务（{_describe(exc)}）") from None
        self._reader = asyncio.create_task(self._run())

    async def _connect(self) -> None:
        ws = await websockets.connect(
            self._url,
            additional_headers=self._headers,
            max_size=None,
            open_timeout=_CONNECT_SECONDS,
        )
        await ws.send(
            json.dumps(
                {
                    "type": "session.update",
                    "session": {
                        "type": "transcription",
                        "audio": {
                            "input": {
                                "format": {"type": "audio/pcm", "rate": RATE},
                                "transcription": {"model": self._model},
                                "turn_detection": None,
                            }
                        },
                    },
                }
            )
        )
        self._ws = ws
        self._buffered_ms = 0
        self.connected = True

    async def _run(self) -> None:
        """读事件；连接断了就重连，直到 close()。"""
        while not self._closed:
            try:
                assert self._ws is not None
                async for raw in self._ws:
                    self._handle(json.loads(raw))
            except Exception as exc:
                logger.warning("语音识别连接出错：%s", _describe(exc))
            if self._closed:
                return
            self.connected = False
            self._settle_all()
            self.usage["reconnects"] += 1
            delay = 0.2
            while not self._closed:
                try:
                    await self._connect()
                    logger.info("语音识别连接已恢复")
                    break
                except Exception as exc:
                    logger.warning("语音识别重连失败：%s", _describe(exc))
                    await asyncio.sleep(delay)
                    delay = min(delay * 2, 5.0)

    async def close(self) -> None:
        self._closed = True
        self.connected = False
        if self._reader is not None:
            self._reader.cancel()
        if self._ws is not None:
            await self._ws.close()
        self._settle_all()

    # ---------- 收到的事件 ----------

    def _handle(self, m: dict) -> None:
        kind = m.get("type", "")
        item = m.get("item_id", "")
        if kind == _EVENT + "delta":
            if self._clearing:
                self._dropped.add(item)  # 清空之前那一段迟到的字
            if item in self._dropped:
                return
            self._text[item] = self._text.get(item, "") + m.get("delta", "")
            if item not in self._committed:
                self._current = item
        elif kind == "input_audio_buffer.committed":
            self._committed.add(item)
            if self._current == item:
                self._current = None
            if self._waiting:
                future = self._waiting.popleft()
                self._by_item[item] = future
                self._fallback[future] = item
        elif kind == _EVENT + "completed":
            usage = m.get("usage") or {}
            self.usage["requests"] += 1
            self.usage["seconds_billed"] += usage.get("seconds", 0)
            self._resolve(item, m.get("transcript", ""))
        elif kind == _EVENT + "failed":
            logger.warning("语音识别失败：%s", (m.get("error") or {}).get("message", ""))
            self._resolve(item, self._text.get(item, ""))
        elif kind == "input_audio_buffer.cleared":
            self._clearing = False
        elif kind == "error":
            error = m.get("error") or {}
            logger.warning("语音识别服务报错：%s %s", error.get("code"), error.get("message"))
            if error.get("code") == "input_audio_buffer_commit_empty" and self._waiting:
                self._finish(self._waiting.popleft(), "")

    def _resolve(self, item: str, text: str) -> None:
        self._text.pop(item, None)
        future = self._by_item.pop(item, None)
        if future is not None:
            self._finish(future, text)

    def _finish(self, future: asyncio.Future[str], text: str) -> None:
        self._fallback.pop(future, None)
        if not future.done():
            future.set_result(text.strip())

    def _settle_all(self) -> None:
        """连接断了：等着结果的都用已经出来的部分文字交差。"""
        for future in [*self._waiting, *self._by_item.values()]:
            self._finish(future, self._text.get(self._fallback.get(future) or "", ""))
        self._waiting.clear()
        self._by_item.clear()
        self._current = None
        self._clearing = False

    # ---------- 送音频、取文字 ----------

    async def _send(self, message: dict) -> bool:
        if not self.connected or self._ws is None:
            return False
        try:
            await self._ws.send(json.dumps(message))
            return True
        except Exception:
            return False  # 断线由 _run 处理

    async def append(self, frame: bytes) -> None:
        audio = base64.b64encode(frame).decode()
        if await self._send({"type": "input_audio_buffer.append", "audio": audio}):
            self._frames += 1
            self._buffered_ms += FRAME_MS
            self.usage["seconds_sent"] = round(self._frames * FRAME_MS / 1000, 2)

    def partial(self) -> str:
        """还没提交的这一段里已经识别出来的文字。"""
        return self._text.get(self._current or "", "")

    async def commit(self) -> str:
        """提交到目前为止送的音频，等整句文字。超时或断线时返回已经出来的部分；没有就是空串。"""
        if self._buffered_ms < _MIN_COMMIT_MS:
            await self.discard()
            return ""
        future: asyncio.Future[str] = asyncio.get_running_loop().create_future()
        self._fallback[future] = self._current
        self._waiting.append(future)
        self._buffered_ms = 0
        if not await self._send({"type": "input_audio_buffer.commit"}):
            self._waiting.remove(future)
            self._finish(future, "")
            return ""
        try:
            return await asyncio.wait_for(asyncio.shield(future), self._timeout)
        except TimeoutError:
            text = self._text.get(self._fallback.get(future) or "", "").strip()
            logger.warning("等语音识别结果超时，用已有的部分文字（%d 字）", len(text))
            return text

    async def discard(self) -> None:
        """丢掉还没提交的音频（面试官打断过长的回答之后用）。"""
        if self._current is not None:
            self._dropped.add(self._current)
            self._text.pop(self._current, None)
            self._current = None
        self._buffered_ms = 0
        if await self._send({"type": "input_audio_buffer.clear"}):
            self._clearing = True


def _describe(exc: BaseException) -> str:
    """异常的简短说明：类型和握手的状态码。不含请求头，所以不会带出密钥。"""
    out = type(exc).__name__
    status = getattr(getattr(exc, "response", None), "status_code", None)
    return f"{out} {status}" if status else out
