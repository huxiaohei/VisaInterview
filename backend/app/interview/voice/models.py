import uuid

from sqlalchemy import ForeignKey
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, IdMixin, TimestampMixin


class InterviewVoice(IdMixin, TimestampMixin, Base):
    """一场面试的语音记录，和 interview_sessions 一对一：用量、逐轮耗时、连接次数。

    录音文件本身记在地基的 interview_sessions.recording_file_id 上。
    """

    __tablename__ = "interview_voice"

    session_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("interview_sessions.id"), unique=True, index=True
    )
    # 语音服务的用量，算费用用。结构见 voice/stats.py 的 merged_usage：
    # {"asr": {model, requests, seconds_sent, seconds_billed, reconnects},
    #  "tts": {model, requests, chars, input_tokens, output_tokens, failures}}
    usage: Mapped[dict] = mapped_column(JSONB, default=dict)
    # 逐轮记录：面试官每开口一次记一条，含各段耗时（毫秒）。结构见 voice/session.py 的 _entry
    turns: Mapped[list] = mapped_column(JSONB, default=list)
    # 浏览器连上来过几次（大于 1 说明中途断线重连过）
    connections: Mapped[int] = mapped_column(default=0)
    recording_seconds: Mapped[float | None]
