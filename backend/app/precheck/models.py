import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, IdMixin, TimestampMixin

PENDING = "pending"  # 已发起，后台还在生成
DONE = "done"
FAILED = "failed"


class PrecheckReport(IdMixin, TimestampMixin, Base):
    """一次预检。重新预检是新的一行，旧的保留。

    地基的 check_reports / risk_items 没有"状态"和"报告正文"，这一版报告是模型直接写的 Markdown，
    所以用自己的表；那两张表留着不用。
    """

    __tablename__ = "precheck_reports"

    case_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("cases.id"), index=True)
    version: Mapped[int]  # 该个案的第几次预检，从 1 起
    status: Mapped[str] = mapped_column(Text, default=PENDING)
    error: Mapped[str | None] = mapped_column(Text)  # 失败原因，给使用者看的中文
    note: Mapped[str] = mapped_column(Text, default="")  # 发起时附的补充说明
    markdown: Mapped[str] = mapped_column(Text, default="")  # 报告正文
    # 结构化的问题清单：[{title, level, category, advice_kind, summary}]，见 schemas.Issue
    issues: Mapped[list] = mapped_column(JSONB, default=list)
    # 追溯（N18）：用的是哪版事实底稿、哪些材料版本、哪些资料库条目、规则清单的指纹、哪个模型
    trace: Mapped[dict] = mapped_column(JSONB, default=dict)
    llm_call_id: Mapped[uuid.UUID | None]
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
