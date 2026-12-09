"""DS-160 核对接口：/api/ds160。"""

import uuid
from datetime import datetime
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Response
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field, StringConstraints

from app.core.db import DbSession, utcnow
from app.core.domain_models import Case
from app.core.enums import CaseStatus, FactBasis
from app.core.errors import AppError, not_found
from app.core.jobs import enqueue
from app.core.models import File
from app.core.pdf import markdown_to_pdf
from app.core.schemas import Page
from app.ds160.jobs import CHECK_JOB, NO_FACT_SHEET, filenames_of, start_summary
from app.ds160.models import DONE, FAILED, NONE, Ds160Check
from app.ds160.schemas import Decision, Diff, FormField
from app.ds160.service import (
    all_settled,
    amendment_text,
    check_diffs,
    check_form,
    export_markdown,
    has_pending,
    latest_version,
    list_checks,
    to_fix,
    undecided,
)
from app.facts.ds160 import (
    Ds160Entry,
    create_ds160_fact_sheet,
    get_fact_sheet,
    get_latest_fact_sheet_of,
)

router = APIRouter(prefix="/ds160", tags=["ds160"])

Note = Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)]
ShortText = Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)]
# DS-160 只收 PDF 或截图：要让模型直接看原件
ACCEPTED = {"application/pdf", "image/jpeg", "image/png"}
MAX_FILES = 10


class CheckStart(BaseModel):
    case_id: uuid.UUID
    # 已经通过 POST /api/files 上传好的文件，按页序。可以是一个多页 PDF，也可以是几张截图
    file_ids: list[uuid.UUID] = Field(min_length=1, max_length=MAX_FILES)
    # 申请人或经办人想说明的情况。会作为资料交给模型，不是给模型的指示
    note: Note = ""


class DecisionIn(BaseModel):
    decision: Decision | None  # null 表示清掉选择
    correct_value: ShortText = ""  # 选"以材料为准"时可以写明应改成什么


class CheckFile(BaseModel):
    id: uuid.UUID
    filename: str


class CheckBrief(BaseModel):
    id: uuid.UUID
    case_id: uuid.UUID
    version: int
    status: str  # pending / done / failed
    error: str | None
    created_at: datetime
    finished_at: datetime | None
    diff_count: int
    undecided_count: int  # 还没选的
    to_fix_count: int  # 选了"以材料为准"、等旅行社修改的
    confirmed_at: datetime | None


class CheckOut(CheckBrief):
    note: str
    files: list[CheckFile]
    is_latest: bool  # 只有最新的一次可以选择和确认，旧的只读
    fact_sheet_version: int | None  # 对照的是事实底稿的哪一版；没完成时为空
    stale: bool  # 核对之后材料的事实底稿又更新了：提示重新核对
    form: list[FormField]  # 从文件里抄出来的全部栏目
    form_notes: str
    markdown: str
    diffs: list[Diff]
    amendment_text: str  # 给旅行社的修改清单；没有要改的是空字符串
    summary_status: str  # none / pending / done / failed
    summary_markdown: str
    confirmed_fact_sheet_version: int | None  # 确认后写出的事实底稿版本


def _brief_fields(check: Ds160Check) -> dict:
    diffs = check_diffs(check)
    return {
        "id": check.id,
        "case_id": check.case_id,
        "version": check.version,
        "status": check.status,
        "error": check.error,
        "created_at": check.created_at,
        "finished_at": check.finished_at,
        "diff_count": len(diffs),
        "undecided_count": undecided(diffs),
        "to_fix_count": to_fix(diffs),
        "confirmed_at": check.confirmed_at,
    }


async def _out(db: DbSession, check: Ds160Check) -> CheckOut:
    case = await db.get(Case, check.case_id)
    names = await filenames_of(db, check)
    used = (check.trace or {}).get("fact_sheet_version")
    materials_sheet = await get_latest_fact_sheet_of(db, check.case_id, FactBasis.materials)
    confirmed = (
        await get_fact_sheet(db, check.fact_sheet_id) if check.fact_sheet_id is not None else None
    )
    return CheckOut(
        **_brief_fields(check),
        note=check.note,
        files=[CheckFile(id=uuid.UUID(i), filename=names.get(i, "")) for i in check.file_ids],
        is_latest=check.version == await latest_version(db, check.case_id),
        fact_sheet_version=used,
        stale=bool(
            used is not None
            and check.confirmed_at is None
            and materials_sheet is not None
            and materials_sheet.version > used
        ),
        form=check_form(check),
        form_notes=check.form_notes,
        markdown=check.markdown,
        diffs=check_diffs(check),
        amendment_text=amendment_text(case, check),
        summary_status=check.summary_status,
        summary_markdown=check.summary_markdown,
        confirmed_fact_sheet_version=confirmed.version if confirmed is not None else None,
    )


async def _get_check(db: DbSession, check_id: uuid.UUID) -> Ds160Check:
    check = await db.get(Ds160Check, check_id)
    if check is None:
        raise not_found("核对记录不存在")
    return check


async def _editable(db: DbSession, check_id: uuid.UUID) -> Ds160Check:
    """可以选择、确认的核对：已完成，并且是最新的一次。"""
    check = await _get_check(db, check_id)
    if check.status != DONE:
        raise AppError(409, "conflict", "这次核对还没有完成")
    if check.version != await latest_version(db, check.case_id):
        raise AppError(409, "conflict", "这是旧的核对记录，只能查看。请在最新的一次核对上操作")
    return check


@router.post("/checks", status_code=201)
async def start_check(body: CheckStart, db: DbSession) -> CheckOut:
    """上传 DS-160 后发起一次核对（第一次或重新核对）。在后台进行，旧的核对记录保留。"""
    case = await db.get(Case, body.case_id)
    if case is None:
        raise not_found("个案不存在")
    for file_id in body.file_ids:
        file = await db.get(File, file_id)
        if file is None or file.case_id != case.id:
            raise not_found("文件不存在")
        if file.content_type not in ACCEPTED:
            raise AppError(
                415,
                "unsupported_file_type",
                f"《{file.filename}》不行：DS-160 只接受 PDF 或截图（JPG、PNG）",
            )
    if await get_latest_fact_sheet_of(db, case.id, FactBasis.materials) is None:
        raise AppError(409, "conflict", NO_FACT_SHEET)
    if await has_pending(db, case.id):
        raise AppError(409, "conflict", "已经有一次核对在进行中，请等它完成")
    check = Ds160Check(
        case_id=case.id,
        version=await latest_version(db, case.id) + 1,
        note=body.note,
        file_ids=[str(i) for i in body.file_ids],
    )
    db.add(check)
    await db.flush()
    await enqueue(db, CHECK_JOB, {"check_id": str(check.id)}, case_id=case.id)
    # 状态只做提示：材料阶段的个案推进到"DS-160 核对中"；确认过之后又传了新的，也回到核对中。
    # 已经走到模拟面签之后的不往回拨。
    if case.status in (
        CaseStatus.created,
        CaseStatus.collecting,
        CaseStatus.prechecked,
        CaseStatus.ds160_confirmed,
    ):
        case.status = CaseStatus.ds160_checking
    return await _out(db, check)


@router.get("/checks")
async def list_ds160_checks(case_id: uuid.UUID, db: DbSession) -> Page[CheckBrief]:
    """该个案的全部核对记录，新的在前。"""
    if await db.get(Case, case_id) is None:
        raise not_found("个案不存在")
    checks = await list_checks(db, case_id)
    return Page(items=[CheckBrief(**_brief_fields(c)) for c in checks], total=len(checks))


@router.get("/checks/{check_id}")
async def get_ds160_check(check_id: uuid.UUID, db: DbSession) -> CheckOut:
    return await _out(db, await _get_check(db, check_id))


@router.put("/checks/{check_id}/diffs/{diff_id}")
async def decide_diff(
    check_id: uuid.UUID, diff_id: str, body: DecisionIn, db: DbSession
) -> CheckOut:
    """对一项差异做选择：以 DS-160 为准、以材料为准，或清掉选择。"""
    check = await _editable(db, check_id)
    if check.confirmed_at is not None:
        raise AppError(
            409, "conflict", "这份 DS-160 已经确认属实，不能再改选择。要改请重新上传核对"
        )
    diffs = check_diffs(check)
    target = next((d for d in diffs if d.id == diff_id), None)
    if target is None:
        raise not_found("这项差异不存在")
    target.decision = body.decision
    target.correct_value = body.correct_value if body.decision == "materials" else ""
    target.inherited = False
    check.diffs = [d.model_dump(mode="json") for d in diffs]
    if all_settled(diffs):
        await start_summary(db, check)
    return await _out(db, check)


@router.post("/checks/{check_id}/summary")
async def retry_summary(check_id: uuid.UUID, db: DbSession) -> CheckOut:
    """要点摘要没生成出来时重新生成。"""
    check = await _editable(db, check_id)
    if not all_settled(check_diffs(check)):
        raise AppError(409, "conflict", "还有没处理完的差异，处理完才生成要点摘要")
    if check.summary_status in (NONE, FAILED):
        await start_summary(db, check)
    return await _out(db, check)


@router.post("/checks/{check_id}/confirm")
async def confirm_check(check_id: uuid.UUID, db: DbSession) -> CheckOut:
    """申请人"已阅读并确认属实"：事实底稿更新为基于 DS-160 的版本。"""
    check = await _editable(db, check_id)
    if check.confirmed_at is not None:
        return await _out(db, check)  # 重复点击不再出新版本
    if not all_settled(check_diffs(check)):
        raise AppError(
            409,
            "conflict",
            "还有没处理完的差异：没选的要先选；选了“以材料为准”的，要等旅行社改好后重新上传核对",
        )
    if check.summary_status != DONE:
        raise AppError(409, "conflict", "要点摘要还没有生成好，读过摘要才能确认")
    case = await db.get(Case, check.case_id)
    names = await filenames_of(db, check)
    sheet = await create_ds160_fact_sheet(
        db,
        check.case_id,
        entries=[
            Ds160Entry(
                key=f.key, label=f.label, label_zh=f.label_zh, value=f.value, section=f.section
            )
            for f in check_form(check)
        ],
        source_id=check.id,
        source_version=check.version,
        filename="、".join(names.get(i, "") for i in check.file_ids),
    )
    check.confirmed_at = utcnow()
    check.fact_sheet_id = sheet.id
    # 状态只做提示；已经走到模拟面签之后的不往回拨
    if case is not None and case.status in (
        CaseStatus.created,
        CaseStatus.collecting,
        CaseStatus.prechecked,
        CaseStatus.ds160_checking,
    ):
        case.status = CaseStatus.ds160_confirmed
    return await _out(db, check)


@router.get(
    "/checks/{check_id}/pdf",
    response_class=Response,
    responses={200: {"content": {"application/pdf": {}}}},
)
async def download_ds160_pdf(check_id: uuid.UUID, db: DbSession) -> Response:
    check = await _get_check(db, check_id)
    if check.status != DONE:
        raise AppError(409, "conflict", "这次核对还没有完成，不能下载")
    case = await db.get(Case, check.case_id)
    name = case.applicant_name if case is not None else ""
    title = f"DS-160 核对报告 · {name} · 第 {check.version} 次"
    # 排版是同步的计算，放到线程池里做，不堵住其他请求
    data = await run_in_threadpool(markdown_to_pdf, export_markdown(case, check), title=title)
    filename = quote(f"DS-160核对报告-{name}-第{check.version}次.pdf")
    return Response(
        content=data,
        media_type="application/pdf",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{filename}"},
    )
