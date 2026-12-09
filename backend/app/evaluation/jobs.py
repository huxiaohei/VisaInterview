"""后台任务 evaluation.run：生成一份评估报告。

处理函数可以安全地重复执行：报告不是"生成中"就直接返回。
"""

import logging
import time
import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import utcnow
from app.core.domain_models import Case, InterviewSession
from app.core.jobs import job
from app.core.notify import notify
from app.evaluation.models import DONE, FAILED, PENDING, Evaluation
from app.evaluation.prompt import EvaluationInput, build_request, gather_input
from app.evaluation.render import compose_report, normalize_summary
from app.evaluation.schemas import CONCLUSION_LABELS, EvaluationOutput
from app.evaluation.service import RUN_JOB
from app.llm.constraints import CONSTRAINTS_VERSION
from app.llm.gateway import LLMError, complete

logger = logging.getLogger(__name__)

LLM_FAILED = "模型没有生成出可用的评估报告，请稍后重新生成。"
JOB_FAILED = "生成评估报告时出错，请稍后重新生成；仍不行请联系系统负责人。"
SESSION_GONE = "这场面试的记录不完整，无法生成评估报告。"


def report_link(evaluation: Evaluation) -> str:
    return f"/cases/{evaluation.case_id}/interview/{evaluation.session_id}/report"


def _trace(data: EvaluationInput, model: str, llm_seconds: float) -> dict:
    t = data.transcript
    return {
        "fact_sheet_id": data.fact_sheet_id,
        "fact_sheet_version": data.fact_sheet_version,
        "based_on_ds160": t.based_on_ds160,
        "language": t.language,
        "question_count": len(t.segments),
        "company_reference": data.company_reference,
        "policy_entry_ids": [p.id for p in data.policies],
        "constraints_version": CONSTRAINTS_VERSION,
        "model": model,
        "llm_seconds": round(llm_seconds, 1),
    }


async def _fail(db: AsyncSession, evaluation: Evaluation, error: str) -> None:
    evaluation.status = FAILED
    evaluation.error = error
    evaluation.finished_at = utcnow()
    await notify(
        db,
        kind="evaluation.failed",
        title="面签评估报告没有生成出来",
        body=error,
        link=report_link(evaluation),
        case_id=evaluation.case_id,
    )


async def mark_failed(db: AsyncSession, payload: dict, error: str) -> None:
    """任务重试到头仍失败：把报告标为失败，否则页面会一直显示生成中。"""
    evaluation = await db.get(Evaluation, uuid.UUID(payload["evaluation_id"]))
    if evaluation is not None and evaluation.status == PENDING:
        await _fail(db, evaluation, JOB_FAILED)


@job(RUN_JOB, on_failed=mark_failed)
async def run(db: AsyncSession, payload: dict) -> None:
    evaluation = await db.get(Evaluation, uuid.UUID(payload["evaluation_id"]))
    if evaluation is None or evaluation.status != PENDING:
        return  # 已处理过（任务被重复执行时）
    session = await db.get(InterviewSession, evaluation.session_id)
    case = await db.get(Case, evaluation.case_id)
    if session is None or case is None:
        await _fail(db, evaluation, SESSION_GONE)
        return

    data = await gather_input(db, session)
    started = time.monotonic()
    try:
        resp = await complete(db, build_request(data, case_id=case.id))
    except LLMError:
        # 模型失败是业务结果：记下来让页面显示，不抛出（抛出会让整个任务重试）。
        await _fail(db, evaluation, LLM_FAILED)
        return

    assert isinstance(resp.parsed, EvaluationOutput)
    summary = normalize_summary(
        resp.parsed.summary,
        language=data.transcript.language,
        company_evaluated=data.company_evaluated,
    )
    evaluation.markdown = compose_report(
        case.applicant_name, evaluation.version, data.transcript, resp.parsed.report_markdown
    )
    evaluation.summary = summary.model_dump(mode="json")
    evaluation.trace = _trace(data, resp.model, time.monotonic() - started)
    evaluation.llm_call_id = resp.call_id
    evaluation.status = DONE
    evaluation.finished_at = utcnow()

    await notify(
        db,
        kind="evaluation.done",
        title=f"{case.applicant_name}的面签评估报告已生成",
        body=(
            f"总体结论：{CONCLUSION_LABELS[summary.conclusion]}。"
            f"与事实底稿不一致 {summary.inconsistency_count} 处，"
            f"风险表述 {summary.risky_statement_count} 次。"
        ),
        link=report_link(evaluation),
        case_id=case.id,
    )
