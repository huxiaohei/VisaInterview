import uuid

from sqlalchemy import ForeignKey, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, IdMixin, TimestampMixin


class InterviewState(IdMixin, TimestampMixin, Base):
    """一场面试的运行状态，和 interview_sessions 一对一。

    地基的 interview_sessions 表放场次本身（模式、语言、策略、转写、状态）。逐句推进时要反复改写的
    东西放这里，免得为了加列去改 core/domain_models.py。
    """

    __tablename__ = "interview_states"

    session_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("interview_sessions.id"), unique=True, index=True
    )
    # 当前的运行状态，结构见 schemas.SessionState
    state: Mapped[dict] = mapped_column(JSONB, default=dict)
    # 最近一次"申请人说完一句"之前的状态。语音通道发现申请人其实没说完（句中停顿被当成说完）时，
    # 用它把上一轮作废，再拿合并后的整句话重新决定。其他操作之后清空。
    undo: Mapped[dict | None] = mapped_column(JSONB)
    # 准备阶段出错时给使用者看的中文说明
    error: Mapped[str | None] = mapped_column(Text)


# 语音通道（K5b）的表定义在 voice/models.py。模块发现只认 models.py 这个文件名，所以在这里带上。
from app.interview.voice.models import InterviewVoice  # noqa: E402, F401
