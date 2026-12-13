"""语音面试的接口，挂在 /api/interview 下面：

- WebSocket /sessions/{id}/voice   一场面试的语音通道（协议见下）
- GET /voice/ping                  面试前的检测：量浏览器到后端的网络延迟
- GET /voice/check                 面试前的检测：语音服务配好没有、后端到语音服务的网络延迟
- GET /sessions/{id}/voice         这场面试的录音、语音用量和响应延迟

WebSocket 协议。浏览器 → 后端：
  二进制                       麦克风音频，24kHz 单声道 16 位 PCM，每帧 20 毫秒（960 字节）；
                               无声时也持续送
  {type: "barge", stop_ms}     浏览器本地检测到申请人开口，已经停了面试官的播放
  {type: "playback_start", rid, n1_ms}   开始播放一段话；n1_ms 是浏览器量到的响应延迟
  {type: "playback_end", rid}  这段话播完了
  {type: "command", name}      按钮：hint / retry / next（训练模式）、end
  {type: "done"}               "我说完了"按钮：不等静音，马上把这句话交给面试官
  {type: "ping", id}
后端 → 浏览器：
  {type: "ready", status, mode, language, resumed, awaiting, vad}
  {type: "state", value}       thinking：申请人说完了，在准备回应；listening：继续听
  {type: "audio_start", rid, speaker, no_barge, text, awaiting}，随后是二进制音频（同样的格式），
  最后 {type: "audio_end", rid}。text 是面试官这段话的文字（两种模式都给，页面上当字幕）
  {type: "clear"}              停止播放并清空缓冲
  {type: "partial", text}      申请人正在说的话，已经识别出来的部分（比说话晚一两秒）
  {type: "heard", text}        申请人这句话最后识别成的文字
  {type: "coach", kind, text, awaiting}   只在训练模式
  面试官的判断、理由、结论只在面试结束后的报告里，不经过这条通道
  {type: "ended", status, verdict, recording_file_id}
  {type: "error", code, message}
  {type: "pong", id}
"""

import asyncio
import json
import logging
import statistics
import time
import uuid
from urllib.parse import urlparse

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from pydantic import BaseModel
from sqlalchemy import select

from app.core.db import DbSession
from app.core.errors import AppError, log_exception
from app.interview import service
from app.interview.voice.asr import RelayTranscriber, Transcriber
from app.interview.voice.audio import FRAME_BYTES
from app.interview.voice.config import (
    VoiceNotConfigured,
    VoiceSettings,
    get_voice_settings,
    service_endpoint,
)
from app.interview.voice.control import ServiceControl
from app.interview.voice.models import InterviewVoice
from app.interview.voice.recording import Recorder
from app.interview.voice.session import INTERNAL, VoiceSession
from app.interview.voice.store import VoiceStore
from app.interview.voice.tts import RelaySynthesizer, Synthesizer
from app.llm.gateway import warm_up

logger = logging.getLogger(__name__)

router = APIRouter()

NOT_CONFIGURED = "语音服务还没有配置，暂时不能用语音面试。请联系系统负责人，或改用文字版。"
REPLACED = 4001  # 关闭码：同一场面试在别处又连上来了

# 每场面试只留一条连接：新的连上来，旧的关掉。进程内的表，只管"现在连着谁"，不存面试状态。
_live: dict[uuid.UUID, WebSocket] = {}
_locks: dict[uuid.UUID, asyncio.Lock] = {}


def make_transcriber(settings: VoiceSettings) -> Transcriber:
    base_url, headers = service_endpoint()
    return RelayTranscriber(
        base_url=base_url,
        headers=headers,
        model=settings.ASR_MODEL,
        timeout=settings.ASR_TIMEOUT_SECONDS,
    )


def make_synthesizer(settings: VoiceSettings) -> Synthesizer:
    base_url, headers = service_endpoint()
    return RelaySynthesizer(
        base_url=base_url,
        headers=headers,
        model=settings.TTS_MODEL,
        voices={"zh": settings.TTS_VOICE_ZH, "en": settings.TTS_VOICE_EN},
        instructions={"zh": settings.TTS_INSTRUCTIONS_ZH, "en": settings.TTS_INSTRUCTIONS_EN},
        speeds={"zh": settings.TTS_SPEED_ZH, "en": settings.TTS_SPEED_EN},
        first_chunk_seconds=settings.TTS_FIRST_CHUNK_SECONDS,
        retries=settings.TTS_RETRIES,
    )


class _WsTransport:
    """往浏览器发。连接已经断了就算了，不让管线因为发不出去而出错。"""

    def __init__(self, ws: WebSocket) -> None:
        self._ws = ws
        self.open = True

    async def send_json(self, message: dict) -> None:
        await self._do(self._ws.send_text(json.dumps(message, ensure_ascii=False)))

    async def send_bytes(self, data: bytes) -> None:
        await self._do(self._ws.send_bytes(data))

    async def _do(self, sending) -> None:
        if not self.open:
            sending.close()
            return
        try:
            await sending
        except (WebSocketDisconnect, RuntimeError):
            self.open = False

    async def close(self, code: int = 1000) -> None:
        if self.open:
            self.open = False
            try:
                await self._ws.close(code)
            except (WebSocketDisconnect, RuntimeError):
                pass  # 浏览器那头已经断了


@router.websocket("/sessions/{session_id}/voice")
async def voice_channel(ws: WebSocket, session_id: uuid.UUID) -> None:
    await ws.accept()
    transport = _WsTransport(ws)
    settings = get_voice_settings()
    try:
        transcriber, synthesizer = make_transcriber(settings), make_synthesizer(settings)
    except VoiceNotConfigured:
        await transport.send_json(
            {"type": "error", "code": "not_configured", "message": NOT_CONFIGURED}
        )
        await transport.close()
        return

    previous = _live.get(session_id)
    _live[session_id] = ws
    if previous is not None:
        try:
            await previous.close(REPLACED)
        except (WebSocketDisconnect, RuntimeError):
            pass
    lock = _locks.setdefault(session_id, asyncio.Lock())
    try:
        async with lock:  # 等上一条连接把录音和记录存完
            await _serve(ws, transport, session_id, settings, transcriber, synthesizer)
    finally:
        if _live.get(session_id) is ws:
            del _live[session_id]
            _locks.pop(session_id, None)
        await transport.close()


async def _serve(
    ws: WebSocket,
    transport: _WsTransport,
    session_id: uuid.UUID,
    settings: VoiceSettings,
    transcriber: Transcriber,
    synthesizer: Synthesizer,
) -> None:
    store = VoiceStore(session_id, settings.RECORDING_MAX_MINUTES * 60)
    try:
        stats = await store.load()
    except AppError as exc:
        await transport.send_json({"type": "error", "code": exc.code, "message": exc.message})
        return
    recorder = Recorder(store.seconds_left)

    async def persist() -> str | None:
        return await store.save(recorder, stats, session.usage())

    session = VoiceSession(
        control=ServiceControl(session_id),
        transcriber=transcriber,
        synthesizer=synthesizer,
        transport=transport,
        settings=settings,
        recorder=recorder,
        stats=stats,
        persist=persist,
    )
    # 模型客户端第一次用要准备约 2 秒：开场时就在后台准备好，免得算进第一句回答的等待
    warm = asyncio.ensure_future(warm_up())
    warm.add_done_callback(lambda t: t.cancelled() or t.exception())
    try:
        if not await session.start():
            return
        while True:
            message = await ws.receive()
            if message["type"] == "websocket.disconnect":
                break
            if (frame := message.get("bytes")) is not None:
                if len(frame) == FRAME_BYTES:
                    await session.on_audio(frame)
            elif text := message.get("text"):
                try:
                    data = json.loads(text)
                except ValueError:
                    continue
                if isinstance(data, dict):
                    await session.on_message(data)
    except WebSocketDisconnect:
        pass
    except AppError as exc:
        await transport.send_json({"type": "error", "code": exc.code, "message": exc.message})
    except Exception as exc:
        log_exception(logger, "语音通道出错", exc)
        await transport.send_json({"type": "error", "code": "internal_error", "message": INTERNAL})
    finally:
        transport.open = transport.open and _live.get(session_id) is ws
        await session.close()
        try:
            await persist()
        except Exception as exc:
            log_exception(logger, "保存面试录音和语音记录出错", exc)


# ---------- HTTP ----------


class VoiceCheck(BaseModel):
    configured: bool  # 语音服务的地址和密钥配好了没有
    # 后端到语音服务的网络往返（TCP 建连耗时的中位数，毫秒）；没配置或连不上时为空
    upstream_ms: float | None


class LatencySummary(BaseModel):
    count: int
    median_ms: int
    p95_ms: int
    max_ms: int


class VoiceInfo(BaseModel):
    recording_file_id: uuid.UUID | None
    recording_seconds: float | None
    connections: int
    usage: dict
    # 响应延迟：申请人语音结束 → 浏览器开始播放面试官的回应（浏览器量的）。没有数据时为空
    response_latency: LatencySummary | None
    fallbacks: int  # 控制层用了兜底的次数


async def _tcp_connect_ms(host: str, port: int) -> float:
    started = time.monotonic()
    _, writer = await asyncio.wait_for(asyncio.open_connection(host, port), 3)
    elapsed = (time.monotonic() - started) * 1000
    writer.close()
    return elapsed


@router.get("/voice/ping")
async def ping() -> dict[str, bool]:
    """什么也不做。面试前的检测用它量浏览器到后端的网络延迟。"""
    return {"ok": True}


@router.get("/voice/check")
async def check_voice() -> VoiceCheck:
    """面试前的检测用：语音服务能不能用、后端到它的网络延迟。不发任何音频，不产生费用。"""
    try:
        base_url, _ = service_endpoint()
    except VoiceNotConfigured:
        return VoiceCheck(configured=False, upstream_ms=None)
    url = urlparse(base_url)
    port = url.port or (443 if url.scheme == "https" else 80)
    try:
        samples = [await _tcp_connect_ms(url.hostname or "", port) for _ in range(3)]
    except (OSError, TimeoutError):
        return VoiceCheck(configured=True, upstream_ms=None)
    return VoiceCheck(configured=True, upstream_ms=round(statistics.median(samples), 1))


def summarize_latency(values: list[float]) -> LatencySummary | None:
    values = sorted(values)
    if not values:
        return None
    p95 = values[min(len(values) - 1, max(0, round(0.95 * len(values)) - 1))]
    return LatencySummary(
        count=len(values),
        median_ms=round(statistics.median(values)),
        p95_ms=round(p95),
        max_ms=round(values[-1]),
    )


@router.get("/sessions/{session_id}/voice")
async def get_voice_info(session_id: uuid.UUID, db: DbSession) -> VoiceInfo:
    session = await service.get_session(db, session_id)
    stmt = select(InterviewVoice).where(InterviewVoice.session_id == session_id)
    row = (await db.scalars(stmt)).first()
    turns = row.turns if row else []
    return VoiceInfo(
        recording_file_id=session.recording_file_id,
        recording_seconds=row.recording_seconds if row else None,
        connections=row.connections if row else 0,
        usage=row.usage if row else {},
        response_latency=summarize_latency(
            [t["client_n1_ms"] for t in turns if t.get("kind") == "answer" and "client_n1_ms" in t]
        ),
        fallbacks=sum(1 for t in turns if t.get("fallback")),
    )
