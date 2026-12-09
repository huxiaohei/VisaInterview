"""后台任务：ds160.check（抽取 + 比对，出差异报告）、ds160.summarize（要点摘要）。

两个处理函数都可以安全地重复执行：记录不是"进行中"就直接返回。
"""

import logging
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import utcnow
from app.core.domain_models import Case
from app.core.enums import FactBasis
from app.core.files import read_file
from app.core.jobs import enqueue, job
from app.core.models import File
from app.core.notify import notify
from app.ds160.models import DONE, FAILED, PENDING, Ds160Check
from app.ds160.prompt import (
    LOCAL_TZ,
    PROMPTS_SHA256,
    CompareInput,
    build_compare_request,
    build_extract_request,
    build_summary_request,
    case_info,
)
from app.ds160.schemas import KIND_LABELS, CompareOutput, Extraction, SummaryOutput
from app.ds160.service import (
    all_settled,
    check_diffs,
    check_form,
    number_and_inherit,
    previous_done,
    to_fix,
    undecided,
)
from app.facts.ds160 import get_latest_fact_sheet_of
from app.facts.schemas import FactSheetData
from app.llm.constraints import CONSTRAINTS_VERSION
from app.llm.gateway import LLMError, complete

logger = logging.getLogger(__name__)

CHECK_JOB = "ds160.check"
SUMMARY_JOB = "ds160.summarize"

# 粗体的结束符号要紧跟在文字后面（见 precheck/jobs.py 的说明）
DISCLAIMER = (
    "**仅供参考**。本报告由 AI 对照已确认的材料生成，可能有遗漏或误判。两边不一样时，"
    "哪一边符合实际情况需要申请人核实后自己判断；涉及政策的问题请向签证专员确认。"
)
NO_FACT_SHEET = "这个个案还没有基于材料的事实底稿，没有可以对照的内容。请先确认材料并生成事实底稿。"
EXTRACT_FAILED = "没能从上传的文件里读出 DS-160 的内容，请稍后重新上传核对。"
NOT_DS160 = "上传的文件看起来不是 DS-160（草稿、确认页或申请表打印页），请检查后重新上传。"
COMPARE_FAILED = "模型没有生成出可用的差异报告，请稍后重新上传核对。"
JOB_FAILED = "核对过程出错，请稍后重新上传核对；仍不行请联系系统负责人。"
SUMMARY_FAILED = "要点摘要没有生成出来，请点“重新生成摘要”。"


def link(check: Ds160Check) -> str:
    return f"/cases/{check.case_id}/ds160"


def report_header(case: Case, check: Ds160Check, sheet: FactSheetData, filenames: list[str]) -> str:
    """报告最前面的标题、"仅供参考"声明和基本信息。由代码写，不依赖模型。"""
    now = utcnow().astimezone(LOCAL_TZ).strftime("%Y-%m-%d %H:%M")
    return (
        "# DS-160 核对报告\n\n"
        f"> {DISCLAIMER}\n\n"
        f"- 申请人：{case.applicant_name}\n"
        f"- 第 {check.version} 次核对，生成于 {now}（北京时间）\n"
        f"- DS-160 文件：{'、'.join(filenames)}\n"
        f"- 对照：事实底稿第 {sheet.version} 版（基于原始材料，{len(sheet.materials)} 份材料）\n\n"
    )


async def filenames_of(db: AsyncSession, check: Ds160Check) -> dict[str, str]:
    """这次核对上传的文件：id → 文件名。"""
    ids = [uuid.UUID(i) for i in check.file_ids]
    if not ids:
        return {}
    rows = (await db.scalars(select(File).where(File.id.in_(ids)))).all()
    return {str(f.id): f.filename for f in rows}


async def _fail(db: AsyncSession, check: Ds160Check, error: str) -> None:
    check.status = FAILED
    check.error = error
    check.finished_at = utcnow()
    await notify(
        db,
        kind="ds160.failed",
        title="DS-160 核对没有完成",
        body=error,
        link=link(check),
        case_id=check.case_id,
    )


async def mark_failed(db: AsyncSession, payload: dict, error: str) -> None:
    """任务重试到头仍失败：把核对标为失败，否则页面会一直显示进行中。"""
    check = await db.get(Ds160Check, uuid.UUID(payload["check_id"]))
    if check is not None and check.status == PENDING:
        await _fail(db, check, JOB_FAILED)


async def start_summary(db: AsyncSession, check: Ds160Check) -> None:
    """没有未处理的差异了：让后台生成要点摘要。已经生成过或正在生成就不重复。"""
    if check.summary_status in (PENDING, DONE):
        return
    check.summary_status = PENDING
    await enqueue(db, SUMMARY_JOB, {"check_id": str(check.id)}, case_id=check.case_id)


@job(CHECK_JOB, on_failed=mark_failed)
async def run_check(db: AsyncSession, payload: dict) -> None:
    check = await db.get(Ds160Check, uuid.UUID(payload["check_id"]))
    if check is None or check.status != PENDING:
        return  # 已处理过（任务被重复执行时）
    case = await db.get(Case, check.case_id)
    # 对照的永远是基于原始材料的那版底稿：确认过一次之后，最新的底稿已经是基于 DS-160 的了，
    # 不能拿它自己比自己
    sheet = await get_latest_fact_sheet_of(db, check.case_id, FactBasis.materials)
    if case is None or sheet is None:
        await _fail(db, check, NO_FACT_SHEET)
        return

    files = []
    for file_id in check.file_ids:
        file, data = await read_file(db, uuid.UUID(file_id))
        files.append((file.filename, file.content_type, data))
    filenames = [name for name, _, _ in files]

    # 第一步：抽取。模型失败是业务结果：记下来让页面显示，不抛出（抛出会让整个任务重试）。
    try:
        extracted = await complete(db, build_extract_request(files, case_id=case.id))
    except LLMError:
        await _fail(db, check, EXTRACT_FAILED)
        return
    assert isinstance(extracted.parsed, Extraction)
    form = [f for f in extracted.parsed.fields if f.label.strip()]
    if not extracted.parsed.is_ds160 or not form:
        await _fail(db, check, NOT_DS160)
        return
    check.form = [f.model_dump(mode="json") for f in form]
    check.form_notes = extracted.parsed.notes.strip()
    check.extract_call_id = extracted.call_id

    # 第二步：比对
    data = CompareInput(
        case_info=case_info(case),
        fact_sheet=sheet,
        form=form,
        form_notes=check.form_notes,
        note=check.note,
    )
    try:
        compared = await complete(db, build_compare_request(data, case_id=case.id))
    except LLMError:
        await _fail(db, check, COMPARE_FAILED)
        return
    assert isinstance(compared.parsed, CompareOutput)
    previous = await previous_done(db, check)
    diffs = number_and_inherit(compared.parsed.diffs, check_diffs(previous) if previous else [])
    check.diffs = [d.model_dump(mode="json") for d in diffs]
    check.markdown = (
        report_header(case, check, sheet, filenames) + compared.parsed.report_markdown.strip()
    )
    check.compare_call_id = compared.call_id
    check.trace = {
        "fact_sheet_id": str(sheet.id),
        "fact_sheet_version": sheet.version,
        "prompts_sha256": PROMPTS_SHA256,
        "constraints_version": CONSTRAINTS_VERSION,
        "extract_model": extracted.model,
        "compare_model": compared.model,
    }
    check.status = DONE
    check.finished_at = utcnow()

    if all_settled(diffs):
        await start_summary(db, check)

    if diffs:
        kinds = "、".join(
            f"{label} {n} 项"
            for kind, label in KIND_LABELS.items()
            if (n := sum(d.kind == kind for d in diffs))
        )
        body = f"共 {len(diffs)} 项差异：{kinds}。"
        carried = len(diffs) - undecided(diffs)
        if carried:
            body += f"其中 {carried} 项沿用了上次的选择（{to_fix(diffs)} 项仍待旅行社修改）。"
    else:
        body = "没有发现差异，正在生成要点摘要。"
    await notify(
        db,
        kind="ds160.done",
        title=f"{case.applicant_name}的 DS-160 核对已完成",
        body=body,
        link=link(check),
        case_id=case.id,
    )


async def summary_failed(db: AsyncSession, payload: dict, error: str) -> None:
    """摘要任务重试到头仍失败：标为失败，页面上可以点重新生成。"""
    check = await db.get(Ds160Check, uuid.UUID(payload["check_id"]))
    if check is not None and check.summary_status == PENDING:
        check.summary_status = FAILED


@job(SUMMARY_JOB, on_failed=summary_failed)
async def summarize(db: AsyncSession, payload: dict) -> None:
    check = await db.get(Ds160Check, uuid.UUID(payload["check_id"]))
    if check is None or check.summary_status != PENDING:
        return
    try:
        resp = await complete(db, build_summary_request(check_form(check), case_id=check.case_id))
    except LLMError:
        check.summary_status = FAILED
        await notify(
            db,
            kind="ds160.summary_failed",
            title="DS-160 要点摘要没有生成出来",
            body=SUMMARY_FAILED,
            link=link(check),
            case_id=check.case_id,
        )
        return
    assert isinstance(resp.parsed, SummaryOutput)
    check.summary_markdown = resp.parsed.summary_markdown.strip()
    check.summary_call_id = resp.call_id
    check.summary_status = DONE
    check.trace = {**(check.trace or {}), "summary_model": resp.model}
    await notify(
        db,
        kind="ds160.summary_ready",
        title="DS-160 要点摘要已生成，请阅读并确认",
        body="请逐项读一遍表上写了什么，全部属实再点“已阅读并确认属实”。",
        link=link(check),
        case_id=check.case_id,
    )
