import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, IdMixin, TimestampMixin

PENDING = "pending"  # 已发起，后台还在生成
DONE = "done"
FAILED = "failed"


class Evaluation(IdMixin, TimestampMixin, Base):
    """一场面试的一份评估报告。重新生成是新的一行，旧的保留。

    地基的 evaluation_reports 没有"状态""报告正文""第几次"，结论列还不能为空（生成中的报告
    没有结论）。这一版报告是模型直接写的 Markdown，所以用自己的表；那张表留着不用。
    """

    __tablename__ = "interview_evaluations"

    session_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("interview_sessions.id"), index=True)
    case_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("cases.id"), index=True)
    version: Mapped[int]  # 这场面试的第几份报告，从 1 起
    status: Mapped[str] = mapped_column(Text, default=PENDING)
    error: Mapped[str | None] = mapped_column(Text)  # 失败原因，给使用者看的中文
    markdown: Mapped[str] = mapped_column(Text, default="")  # 报告正文
    # 结构化的结论，结构见 schemas.EvaluationSummary；没生成完是空的
    summary: Mapped[dict] = mapped_column(JSONB, default=dict)
    # 追溯：用的是哪版事实底稿、哪些资料库条目、哪个模型、模型调用花了多久
    trace: Mapped[dict] = mapped_column(JSONB, default=dict)
    llm_call_id: Mapped[uuid.UUID | None]
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
