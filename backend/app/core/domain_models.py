"""PRD 第 9 章的业务表。

这里只建"关键内容"。各功能模块需要更多列时，在自己的迁移里加，并在这里的类上补字段
（改这个文件属于改 core，要先报告负责人）。
"""

import uuid
from datetime import date, datetime

from sqlalchemy import Date, DateTime, ForeignKey, Text
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, EnumText, IdMixin, TimestampMixin
from app.core.enums import (
    AdviceKind,
    CaseStatus,
    EntryStatus,
    FactBasis,
    InterviewMode,
    ReportKind,
    RiskLevel,
)


def _case_fk() -> Mapped[uuid.UUID]:
    return mapped_column(ForeignKey("cases.id"), index=True)


class Case(IdMixin, TimestampMixin, Base):
    __tablename__ = "cases"

    # 申请人信息直接记在个案上（系统里没有用户表）
    applicant_name: Mapped[str] = mapped_column(Text, default="", server_default="")
    applicant_department: Mapped[str] = mapped_column(Text, default="", server_default="")
    applicant_position: Mapped[str] = mapped_column(Text, default="", server_default="")
    country: Mapped[str] = mapped_column(Text, default="US")
    visa_type: Mapped[str] = mapped_column(Text, default="B1")
    purposes: Mapped[list[str]] = mapped_column(ARRAY(Text), default=list)  # TripPurpose 的值
    planned_start: Mapped[date | None] = mapped_column(Date)
    planned_end: Mapped[date | None] = mapped_column(Date)
    is_first_time: Mapped[bool] = mapped_column(default=True)
    interview_city: Mapped[str | None] = mapped_column(Text)
    interview_date: Mapped[date | None] = mapped_column(Date)
    status: Mapped[CaseStatus] = mapped_column(EnumText(CaseStatus), default=CaseStatus.created)


class Material(IdMixin, TimestampMixin, Base):
    __tablename__ = "materials"

    case_id: Mapped[uuid.UUID] = _case_fk()
    type: Mapped[str] = mapped_column(Text)
    file_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("files.id"))
    version: Mapped[int] = mapped_column(default=1)
    supersedes_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("materials.id"))
    extracted: Mapped[dict] = mapped_column(JSONB, default=dict)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class FactSheet(IdMixin, TimestampMixin, Base):
    __tablename__ = "fact_sheets"

    case_id: Mapped[uuid.UUID] = _case_fk()
    version: Mapped[int] = mapped_column(default=1)
    basis: Mapped[FactBasis] = mapped_column(EnumText(FactBasis))
    facts: Mapped[dict] = mapped_column(JSONB, default=dict)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class CheckReport(IdMixin, TimestampMixin, Base):
    __tablename__ = "check_reports"

    case_id: Mapped[uuid.UUID] = _case_fk()
    kind: Mapped[ReportKind] = mapped_column(EnumText(ReportKind))
    version: Mapped[int] = mapped_column(default=1)
    trace: Mapped[dict] = mapped_column(
        JSONB, default=dict
    )  # 材料版本、知识库版本、模型版本（N18）


class RiskItem(IdMixin, TimestampMixin, Base):
    __tablename__ = "risk_items"

    report_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("check_reports.id"), index=True)
    case_id: Mapped[uuid.UUID] = _case_fk()
    level: Mapped[RiskLevel] = mapped_column(EnumText(RiskLevel))
    category: Mapped[str] = mapped_column(Text)
    title: Mapped[str] = mapped_column(Text)
    evidence: Mapped[list | dict] = mapped_column(JSONB, default=list)
    reason: Mapped[str] = mapped_column(Text, default="")
    advice_kind: Mapped[AdviceKind] = mapped_column(EnumText(AdviceKind))
    advice: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(Text, default="open")
    specialist_mark: Mapped[str | None] = mapped_column(Text)
    specialist_note: Mapped[str | None] = mapped_column(Text)


class ResearchRecord(IdMixin, TimestampMixin, Base):
    __tablename__ = "research_records"

    case_id: Mapped[uuid.UUID] = _case_fk()
    topic: Mapped[str] = mapped_column(Text)
    conclusion: Mapped[str] = mapped_column(Text, default="")
    sources: Mapped[list | dict] = mapped_column(JSONB, default=list)
    is_official: Mapped[bool] = mapped_column(default=False)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class InterviewSession(IdMixin, TimestampMixin, Base):
    __tablename__ = "interview_sessions"

    case_id: Mapped[uuid.UUID] = _case_fk()
    mode: Mapped[InterviewMode] = mapped_column(EnumText(InterviewMode))
    language: Mapped[str] = mapped_column(Text)
    strategy: Mapped[dict] = mapped_column(JSONB, default=dict)
    recording_file_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("files.id"))
    transcript: Mapped[list | dict] = mapped_column(JSONB, default=list)
    duration_seconds: Mapped[int | None]
    status: Mapped[str] = mapped_column(Text, default="created")


class EvaluationReport(IdMixin, TimestampMixin, Base):
    __tablename__ = "evaluation_reports"

    session_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("interview_sessions.id"), index=True)
    case_id: Mapped[uuid.UUID] = _case_fk()
    conclusion: Mapped[str] = mapped_column(Text)
    dimensions: Mapped[list | dict] = mapped_column(JSONB, default=dict)
    per_question: Mapped[list | dict] = mapped_column(JSONB, default=list)
    specialist_comment: Mapped[str | None] = mapped_column(Text)
    trace: Mapped[dict] = mapped_column(JSONB, default=dict)


class FeedbackRecord(IdMixin, TimestampMixin, Base):
    __tablename__ = "feedback_records"

    case_id: Mapped[uuid.UUID] = _case_fk()
    result: Mapped[str] = mapped_column(Text)
    language: Mapped[str] = mapped_column(Text, default="")
    duration_minutes: Mapped[int] = mapped_column(default=0)
    questions: Mapped[list | dict] = mapped_column(JSONB, default=list)
    notes: Mapped[str] = mapped_column(Text, default="")
    review_status: Mapped[str] = mapped_column(Text, default="pending")


class CompanyEntry(IdMixin, TimestampMixin, Base):
    __tablename__ = "company_entries"

    type: Mapped[str] = mapped_column(Text)
    title: Mapped[str] = mapped_column(Text)
    content_zh: Mapped[str] = mapped_column(Text, default="")
    content_en: Mapped[str] = mapped_column(Text, default="")
    version: Mapped[int] = mapped_column(default=1)


class PolicyEntry(IdMixin, TimestampMixin, Base):
    __tablename__ = "policy_entries"

    country: Mapped[str] = mapped_column(Text, default="US")
    visa_type: Mapped[str] = mapped_column(Text, default="B1")
    category: Mapped[str] = mapped_column(Text)
    content: Mapped[str] = mapped_column(Text)
    source_url: Mapped[str] = mapped_column(Text, default="")
    source_type: Mapped[str] = mapped_column(Text, default="")
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[EntryStatus] = mapped_column(EnumText(EntryStatus), default=EntryStatus.draft)


class Question(IdMixin, TimestampMixin, Base):
    __tablename__ = "questions"

    country: Mapped[str] = mapped_column(Text, default="US")
    visa_type: Mapped[str] = mapped_column(Text, default="B1")
    text_zh: Mapped[str] = mapped_column(Text)
    text_en: Mapped[str] = mapped_column(Text)
    category: Mapped[str] = mapped_column(Text)
    conditions: Mapped[dict] = mapped_column(JSONB, default=dict)
    checkpoints: Mapped[str] = mapped_column(Text, default="")
    common_mistakes: Mapped[str] = mapped_column(Text, default="")
    source: Mapped[str] = mapped_column(Text, default="")
    is_real: Mapped[bool] = mapped_column(default=False)
    status: Mapped[EntryStatus] = mapped_column(EnumText(EntryStatus), default=EntryStatus.draft)
