import uuid

from sqlalchemy import ForeignKey, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, IdMixin, TimestampMixin


class ExampleRun(IdMixin, TimestampMixin, Base):
    """表名用模块名作前缀。"""

    __tablename__ = "example_runs"

    file_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("files.id"))
    status: Mapped[str] = mapped_column(Text, default="pending")  # pending / done / failed
    summary: Mapped[str | None] = mapped_column(Text)
    llm_call_id: Mapped[uuid.UUID | None]  # 追溯到 llm_calls（N18）
