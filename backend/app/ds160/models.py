import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, IdMixin, TimestampMixin

PENDING = "pending"  # 已发起，后台还在处理
DONE = "done"
FAILED = "failed"
NONE = "none"  # 要点摘要还没到生成的时候


class Ds160Check(IdMixin, TimestampMixin, Base):
    """一次 DS-160 核对。重新上传再核对是新的一行，旧的保留。

    和预检一样用自己的表：地基的 check_reports / risk_items 没有状态和报告正文。
    """

    __tablename__ = "ds160_checks"

    case_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("cases.id"), index=True)
    version: Mapped[int]  # 该个案的第几次核对，从 1 起
    status: Mapped[str] = mapped_column(Text, default=PENDING)
    error: Mapped[str | None] = mapped_column(Text)  # 失败原因，给使用者看的中文
    note: Mapped[str] = mapped_column(Text, default="")  # 发起时的留言
    file_ids: Mapped[list] = mapped_column(JSONB, default=list)  # 上传的 DS-160 文件，按页序
    # 从文件里抄出来的全部栏目：[{section, label, label_zh, value, key}]，见 schemas.FormField
    form: Mapped[list] = mapped_column(JSONB, default=list)
    form_notes: Mapped[str] = mapped_column(Text, default="")  # 抽取时的说明（看不清的地方等）
    markdown: Mapped[str] = mapped_column(Text, default="")  # 差异报告正文
    # 差异清单和每项的选择：[{id, key, field, ds160_value, material_value, kind, note,
    #   decision, correct_value, inherited}]，见 schemas.Diff
    diffs: Mapped[list] = mapped_column(JSONB, default=list)
    summary_status: Mapped[str] = mapped_column(Text, default=NONE)  # none/pending/done/failed
    summary_markdown: Mapped[str] = mapped_column(Text, default="")  # DS-160 要点摘要
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    fact_sheet_id: Mapped[uuid.UUID | None]  # 确认后写出的那版事实底稿
    # 追溯（N18）：对照的是哪版事实底稿、用的哪个模型、提示词的指纹
    trace: Mapped[dict] = mapped_column(JSONB, default=dict)
    extract_call_id: Mapped[uuid.UUID | None]
    compare_call_id: Mapped[uuid.UUID | None]
    summary_call_id: Mapped[uuid.UUID | None]
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
