"""预检接口：/api/precheck。"""

import uuid
from datetime import datetime
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Response
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, StringConstraints

from app.core.db import DbSession
from app.core.domain_models import Case
from app.core.enums import RiskLevel
from app.core.errors import AppError, not_found
from app.core.jobs import enqueue
from app.core.pdf import markdown_to_pdf
from app.core.schemas import Page
from app.facts.service import get_latest_fact_sheet
from app.precheck.jobs import NO_FACT_SHEET, RUN_JOB
from app.precheck.models import DONE, PrecheckReport
from app.precheck.schemas import Issue
from app.precheck.service import has_pending, list_reports, next_version, report_issues

router = APIRouter(prefix="/precheck", tags=["precheck"])

Note = Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)]


class PrecheckStart(BaseModel):
    case_id: uuid.UUID
    # 申请人或经办人想补充的情况（如"签证照片下周补"）。会作为资料交给模型，不是给模型的指示。
    note: Note = ""


class PrecheckBrief(BaseModel):
    id: uuid.UUID
    case_id: uuid.UUID
    version: int
    status: str  # pending / done / failed
    error: str | None
    created_at: datetime
    finished_at: datetime | None
    fact_sheet_version: int | None  # 依据的事实底稿版本；没完成时为空
    issue_counts: dict[RiskLevel, int]  # 各等级的问题数


class PrecheckOut(PrecheckBrief):
    note: str
    markdown: str
    issues: list[Issue]
    # 报告生成之后事实底稿又出了新版本：页面提示重新预检
    stale: bool


def _brief_fields(report: PrecheckReport) -> dict:
    issues = report_issues(report)
    return {
        "id": report.id,
        "case_id": report.case_id,
        "version": report.version,
        "status": report.status,
        "error": report.error,
        "created_at": report.created_at,
        "finished_at": report.finished_at,
        "fact_sheet_version": (report.trace or {}).get("fact_sheet_version"),
        "issue_counts": {level: sum(1 for i in issues if i.level == level) for level in RiskLevel},
    }


async def _out(db: DbSession, report: PrecheckReport) -> PrecheckOut:
    fields = _brief_fields(report)
    latest = await get_latest_fact_sheet(db, report.case_id)
    used = fields["fact_sheet_version"]
    return PrecheckOut(
        **fields,
        note=report.note,
        markdown=report.markdown,
        issues=report_issues(report),
        stale=bool(used is not None and latest is not None and latest.version > used),
    )


async def _get_report(db: DbSession, report_id: uuid.UUID) -> PrecheckReport:
    report = await db.get(PrecheckReport, report_id)
    if report is None:
        raise not_found("预检报告不存在")
    return report


@router.post("/reports", status_code=201)
async def start_precheck(body: PrecheckStart, db: DbSession) -> PrecheckOut:
    """发起一次预检（第一次或重新预检）。报告在后台生成，旧报告保留。"""
    if await db.get(Case, body.case_id) is None:
        raise not_found("个案不存在")
    if await get_latest_fact_sheet(db, body.case_id) is None:
        raise AppError(409, "conflict", NO_FACT_SHEET)
    if await has_pending(db, body.case_id):
        raise AppError(409, "conflict", "已经有一次预检在进行中，请等它完成")
    report = PrecheckReport(
        case_id=body.case_id, version=await next_version(db, body.case_id), note=body.note
    )
    db.add(report)
    await db.flush()
    await enqueue(db, RUN_JOB, {"report_id": str(report.id)}, case_id=body.case_id)
    return await _out(db, report)


@router.get("/reports")
async def list_precheck_reports(case_id: uuid.UUID, db: DbSession) -> Page[PrecheckBrief]:
    """该个案的全部预检报告，新的在前。"""
    if await db.get(Case, case_id) is None:
        raise not_found("个案不存在")
    reports = await list_reports(db, case_id)
    return Page(items=[PrecheckBrief(**_brief_fields(r)) for r in reports], total=len(reports))


@router.get("/reports/{report_id}")
async def get_precheck_report(report_id: uuid.UUID, db: DbSession) -> PrecheckOut:
    return await _out(db, await _get_report(db, report_id))


@router.get(
    "/reports/{report_id}/pdf",
    response_class=Response,
    responses={200: {"content": {"application/pdf": {}}}},
)
async def download_precheck_pdf(report_id: uuid.UUID, db: DbSession) -> Response:
    report = await _get_report(db, report_id)
    if report.status != DONE:
        raise AppError(409, "conflict", "这份预检报告还没有生成完成，不能下载")
    case = await db.get(Case, report.case_id)
    name = case.applicant_name if case is not None else ""
    title = f"材料预检报告 · {name} · 第 {report.version} 次"
    # 排版是同步的计算，放到线程池里做，不堵住其他请求
    data = await run_in_threadpool(markdown_to_pdf, report.markdown, title=title)
    filename = quote(f"材料预检报告-{name}-第{report.version}次.pdf")
    return Response(
        content=data,
        media_type="application/pdf",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{filename}"},
    )
