"""个案接口：/api/cases。"""

import uuid
from datetime import date, datetime
from typing import Annotated

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import func, select

from app.cases.delete import delete_case
from app.cases.status import STATUS_LABELS, Progress, load_progress, next_step
from app.core.db import DbSession
from app.core.domain_models import Case
from app.core.enums import CaseStatus, TripPurpose
from app.core.errors import AppError, not_found
from app.core.schemas import Page

router = APIRouter(prefix="/cases", tags=["cases"])

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
ShortText = Annotated[str, StringConstraints(strip_whitespace=True, max_length=100)]
Purposes = Annotated[list[TripPurpose], Field(min_length=1)]


class CaseCreate(BaseModel):
    applicant_name: Name
    applicant_department: ShortText = ""
    applicant_position: ShortText = ""
    purposes: Purposes
    planned_start: date | None = None
    planned_end: date | None = None
    is_first_time: bool = True
    interview_city: ShortText | None = None  # 面签城市和日期可以后补
    interview_date: date | None = None


class CaseUpdate(BaseModel):
    """只改传了的字段。"""

    applicant_name: Name | None = None
    applicant_department: ShortText | None = None
    applicant_position: ShortText | None = None
    purposes: Purposes | None = None
    planned_start: date | None = None
    planned_end: date | None = None
    is_first_time: bool | None = None
    interview_city: ShortText | None = None
    interview_date: date | None = None


class CaseOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    applicant_name: str
    applicant_department: str
    applicant_position: str
    purposes: list[TripPurpose]
    planned_start: date | None
    planned_end: date | None
    is_first_time: bool
    interview_city: str | None
    interview_date: date | None
    status: CaseStatus
    status_label: str
    next_step: str  # 下一步做什么。只是提示，不拦人
    material_count: int
    unconfirmed_count: int
    has_fact_sheet: bool
    created_at: datetime


# 这些字段不允许清空（数据库里不能为空）
_NOT_NULL = {"applicant_name", "applicant_department", "applicant_position", "purposes",
             "is_first_time"}  # fmt: skip


def _check_dates(start: date | None, end: date | None) -> None:
    if start and end and end < start:
        raise AppError(422, "validation_error", "计划出行的结束日期不能早于开始日期")


def _out(case: Case, progress: Progress) -> CaseOut:
    return CaseOut(
        id=case.id,
        applicant_name=case.applicant_name,
        applicant_department=case.applicant_department,
        applicant_position=case.applicant_position,
        purposes=[TripPurpose(p) for p in case.purposes],
        planned_start=case.planned_start,
        planned_end=case.planned_end,
        is_first_time=case.is_first_time,
        interview_city=case.interview_city,
        interview_date=case.interview_date,
        status=case.status,
        status_label=STATUS_LABELS[case.status],
        next_step=next_step(case, progress),
        material_count=progress.material_count,
        unconfirmed_count=progress.unconfirmed_count,
        has_fact_sheet=progress.has_fact_sheet,
        created_at=case.created_at,
    )


async def _one(db: DbSession, case: Case) -> CaseOut:
    return _out(case, (await load_progress(db, [case.id]))[case.id])


@router.post("", status_code=201)
async def create_case(body: CaseCreate, db: DbSession) -> CaseOut:
    _check_dates(body.planned_start, body.planned_end)
    fields = body.model_dump()
    fields["purposes"] = [p.value for p in body.purposes]
    fields["interview_city"] = body.interview_city or None
    case = Case(**fields)
    db.add(case)
    await db.flush()
    return await _one(db, case)


@router.get("")
async def list_cases(db: DbSession) -> Page[CaseOut]:
    cases = (await db.scalars(select(Case).order_by(Case.created_at.desc()))).all()
    progress = await load_progress(db, [c.id for c in cases])
    total = await db.scalar(select(func.count()).select_from(Case)) or 0
    return Page(items=[_out(c, progress[c.id]) for c in cases], total=total)


@router.get("/{case_id}")
async def get_case(case_id: uuid.UUID, db: DbSession) -> CaseOut:
    case = await db.get(Case, case_id)
    if case is None:
        raise not_found("个案不存在")
    return await _one(db, case)


@router.patch("/{case_id}")
async def update_case(case_id: uuid.UUID, body: CaseUpdate, db: DbSession) -> CaseOut:
    case = await db.get(Case, case_id)
    if case is None:
        raise not_found("个案不存在")
    changes = body.model_dump(exclude_unset=True)
    for key, value in changes.items():
        if value is None and key in _NOT_NULL:
            raise AppError(422, "validation_error", "请求参数不正确：" + key)
        if key == "purposes":
            value = [TripPurpose(p).value for p in value]
        if key == "interview_city":
            value = value or None
        setattr(case, key, value)
    _check_dates(case.planned_start, case.planned_end)
    await db.flush()
    return await _one(db, case)


@router.delete("/{case_id}", status_code=204)
async def remove_case(case_id: uuid.UUID, db: DbSession) -> None:
    """删除个案，连同材料、原文件、预检、DS-160 核对、面试和评估一起删掉，不能恢复。"""
    case = await db.get(Case, case_id)
    if case is None:
        raise not_found("个案不存在")
    await delete_case(db, case)
