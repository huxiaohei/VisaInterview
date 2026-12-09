"""一场面试的语音记录的存取：录音文件、用量、逐轮耗时。

浏览器断线后重连是一条新的连接：连上来时把已有的录音和记录读回来接着记，
断开（或面试结束）时存回去。所以后端进程里不留跨连接的状态。
"""

import asyncio
import uuid

from sqlalchemy import select

from app.core import files
from app.core.db import session_scope
from app.core.domain_models import InterviewSession
from app.core.models import File
from app.interview.voice.audio import RECORD_RATE, wav_mulaw, wav_payload
from app.interview.voice.models import InterviewVoice
from app.interview.voice.recording import Recorder
from app.interview.voice.stats import VoiceStats

RECORDING_TYPE = "audio/wav"


class VoiceStore:
    def __init__(self, session_id: uuid.UUID, max_seconds: float) -> None:
        self.session_id = session_id
        self._max_bytes = int(max_seconds * RECORD_RATE)  # μ-law：一个采样一个字节
        self._previous = b""  # 之前各次连接录下的部分（μ-law 数据）
        self._saved_seconds = -1.0  # 上次存盘时这条连接录了多久；没变就不重存
        self.file_id: uuid.UUID | None = None

    @property
    def seconds_left(self) -> float:
        """还能录多久（总上限减去之前已经录的）。"""
        return max(0.0, (self._max_bytes - len(self._previous)) / RECORD_RATE)

    async def load(self) -> VoiceStats:
        """连上来时调：读回之前的记录和录音。"""
        async with session_scope() as db:
            row = await _row(db, self.session_id)
            session = await db.get(InterviewSession, self.session_id)
            if session is not None and session.recording_file_id is not None:
                self.file_id = session.recording_file_id
                _, data = await files.read_file(db, session.recording_file_id)
                self._previous = wav_payload(data)
        if row is None:
            return VoiceStats()
        return VoiceStats(usage=row.usage, turns=list(row.turns), connections=row.connections)

    async def save(self, recorder: Recorder, stats: VoiceStats, usage: dict) -> str | None:
        """存用量和逐轮记录；录音有新内容时重写录音文件。返回录音文件的 ID。"""
        wav = None
        if recorder.seconds != self._saved_seconds and (recorder.seconds or self._previous):
            # 混音和编码是纯计算，长录音要一两秒，放到线程里免得卡住别的连接
            data = self._previous + await asyncio.to_thread(recorder.render)
            wav = wav_mulaw(data[: self._max_bytes])
        async with session_scope() as db:
            session = await db.get(InterviewSession, self.session_id)
            if session is None:
                return None
            row = await _row(db, self.session_id)
            if row is None:
                row = InterviewVoice(session_id=self.session_id)
                db.add(row)
            row.usage, row.turns, row.connections = usage, list(stats.turns), stats.connections
            if wav is not None:
                old = session.recording_file_id
                file = await files.save_bytes(
                    db,
                    wav,
                    filename=f"模拟面签录音-{str(self.session_id)[:8]}.wav",
                    content_type=RECORDING_TYPE,
                    case_id=session.case_id,
                )
                session.recording_file_id = file.id
                row.recording_seconds = round((len(wav) - 58) / RECORD_RATE, 1)
                await db.flush()
                if old is not None and (old_file := await db.get(File, old)) is not None:
                    await files.delete_file(db, old_file)
                self.file_id = file.id
                self._saved_seconds = recorder.seconds
        return str(self.file_id) if self.file_id else None


async def _row(db, session_id: uuid.UUID) -> InterviewVoice | None:
    stmt = select(InterviewVoice).where(InterviewVoice.session_id == session_id)
    return (await db.scalars(stmt)).first()
