"""后台任务 precheck.run：生成一份预检报告。

处理函数可以安全地重复执行：报告不是"进行中"就直接返回。
"""

import logging
import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import utcnow
from app.core.domain_models import Case
from app.core.enums import CaseStatus, FactBasis
from app.core.jobs import job
from app.core.notify import notify
from app.facts.schemas import FactSheetData
from app.facts.service import get_latest_fact_sheet
from app.llm.constraints import CONSTRAINTS_VERSION
from app.llm.gateway import LLMError, complete
from app.precheck.models import DONE, FAILED, PENDING, PrecheckReport
from app.precheck.prompt import (
    LOCAL_TZ,
    PURPOSE,
    RULES_SHA256,
    PrecheckInput,
    build_request,
    gather_input,
)
from app.precheck.schemas import LEVEL_ORDER, PrecheckOutput

logger = logging.getLogger(__name__)

RUN_JOB = PURPOSE  # 任务名与模型调用的 purpose 一致："precheck.run"

# 粗体的结束符号要紧跟在文字后面：写成 **仅供参考。** 后面直接跟汉字时，Markdown 不认它是粗体。
DISCLAIMER = (
    "**仅供参考**。本报告由 AI 根据已确认的材料生成，可能有遗漏或误判，不代表签证结果，"
    "也不能代替签证专员的判断；涉及政策的内容以官方信息和签证专员的意见为准。"
)
LLM_FAILED = "模型没有生成出可用的报告，请稍后重新预检。"
JOB_FAILED = "预检过程出错，请稍后重新预检；仍不行请联系系统负责人。"
NO_FACT_SHEET = "这个个案还没有事实底稿，无法预检。请先确认材料并生成事实底稿。"


def report_header(case: Case, report: PrecheckReport, sheet: FactSheetData) -> str:
    """报告最前面的标题、"仅供参考"声明和基本信息。由代码写，不依赖模型。"""
    basis = "DS-160" if sheet.basis == FactBasis.ds160 else "原始材料"
    now = utcnow().astimezone(LOCAL_TZ).strftime("%Y-%m-%d %H:%M")
    return (
        "# 材料预检报告\n\n"
        f"> {DISCLAIMER}\n\n"
        f"- 申请人：{case.applicant_name}\n"
        f"- 第 {report.version} 次预检，生成于 {now}（北京时间）\n"
        f"- 依据：事实底稿第 {sheet.version} 版（基于{basis}，{len(sheet.materials)} 份材料）\n\n"
    )


def _trace(data: PrecheckInput, model: str) -> dict:
    sheet = data.fact_sheet
    return {
        "fact_sheet_id": str(sheet.id),
        "fact_sheet_version": sheet.version,
        "materials": [
            {"material_id": m.material_id, "type": m.type, "version": m.version}
            for m in data.materials
        ],
        "policy_entry_ids": [p.id for p in data.policies],
        "company_entry_ids": [c.id for c in data.company],
        "rules_sha256": RULES_SHA256,
        "constraints_version": CONSTRAINTS_VERSION,
        "model": model,
    }


async def _fail(db: AsyncSession, report: PrecheckReport, error: str) -> None:
    report.status = FAILED
    report.error = error
    report.finished_at = utcnow()
    await notify(
        db,
        kind="precheck.failed",
        title="材料预检没有完成",
        body=error,
        link=f"/cases/{report.case_id}/precheck",
        case_id=report.case_id,
    )


async def mark_failed(db: AsyncSession, payload: dict, error: str) -> None:
    """任务重试到头仍失败：把报告标为失败，否则页面会一直显示进行中。"""
    report = await db.get(PrecheckReport, uuid.UUID(payload["report_id"]))
    if report is not None and report.status == PENDING:
        await _fail(db, report, JOB_FAILED)


@job(RUN_JOB, on_failed=mark_failed)
async def run(db: AsyncSession, payload: dict) -> None:
    report = await db.get(PrecheckReport, uuid.UUID(payload["report_id"]))
    if report is None or report.status != PENDING:
        return  # 已处理过（任务被重复执行时）
    case = await db.get(Case, report.case_id)
    sheet = await get_latest_fact_sheet(db, report.case_id)
    if case is None or sheet is None:
        await _fail(db, report, NO_FACT_SHEET)
        return

    data = await gather_input(db, case, sheet, report.note)
    try:
        resp = await complete(db, build_request(data, case_id=case.id))
    except LLMError:
        # 模型失败是业务结果：记下来让页面显示，不抛出（抛出会让整个任务重试）。
        await _fail(db, report, LLM_FAILED)
        return

    assert isinstance(resp.parsed, PrecheckOutput)
    issues = sorted(resp.parsed.issues, key=lambda i: LEVEL_ORDER[i.level])
    report.markdown = report_header(case, report, sheet) + resp.parsed.report_markdown.strip()
    report.issues = [i.model_dump(mode="json") for i in issues]
    report.trace = _trace(data, resp.model)
    report.llm_call_id = resp.call_id
    report.status = DONE
    report.finished_at = utcnow()

    # 状态只做提示：还在材料阶段的个案推进到"预检完成"，已经走到后面的不往回拨。
    if case.status in (CaseStatus.created, CaseStatus.collecting):
        case.status = CaseStatus.prechecked

    counts = {level: sum(1 for i in issues if i.level == level) for level in LEVEL_ORDER}
    summary = "、".join(
        f"{label} {counts[level]} 项"
        for level, label in zip(LEVEL_ORDER, ("高风险", "中风险", "低风险"), strict=True)
    )
    await notify(
        db,
        kind="precheck.done",
        title=f"{case.applicant_name}的材料预检已完成",
        body=f"共 {len(issues)} 项问题：{summary}。" if issues else "没有发现问题。",
        link=f"/cases/{case.id}/precheck",
        case_id=case.id,
    )
