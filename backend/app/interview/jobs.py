"""后台任务 interview.prepare：为一场面试生成策略。

可以安全地重复执行：场次不是"准备中"就直接返回。
"""

import logging
import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.domain_models import Case, InterviewSession
from app.core.jobs import job
from app.facts.service import get_latest_fact_sheet
from app.interview.models import InterviewState
from app.interview.schemas import FAILED, PREPARING, READY, SessionState
from app.interview.service import NO_FACT_SHEET, PREPARE_JOB, get_state_row
from app.interview.strategy import gather_plan_input, prepare_strategy
from app.precheck.service import get_latest_done_report

logger = logging.getLogger(__name__)

JOB_FAILED = "准备面试时出错，请重新开始一场；仍不行请联系系统负责人。"


async def _fail(db: AsyncSession, session: InterviewSession, error: str) -> None:
    session.status = FAILED
    row: InterviewState = await get_state_row(db, session.id)
    row.error = error


async def mark_failed(db: AsyncSession, payload: dict, error: str) -> None:
    """任务重试到头仍失败：把场次标为失败，否则页面会一直显示准备中。"""
    session = await db.get(InterviewSession, uuid.UUID(payload["session_id"]))
    if session is not None and session.status == PREPARING:
        await _fail(db, session, JOB_FAILED)


@job(PREPARE_JOB, on_failed=mark_failed)
async def prepare(db: AsyncSession, payload: dict) -> None:
    session = await db.get(InterviewSession, uuid.UUID(payload["session_id"]))
    if session is None or session.status != PREPARING:
        return  # 已处理过（任务被重复执行时）
    case = await db.get(Case, session.case_id)
    # 没有基于 DS-160 的事实底稿时，最新一版就是基于材料的那版，策略里会记下"未基于 DS-160"
    sheet = await get_latest_fact_sheet(db, session.case_id)
    if case is None or sheet is None:
        await _fail(db, session, NO_FACT_SHEET)
        return

    categories = (session.strategy or {}).get("request", {}).get("categories", [])
    data, company_reference = await gather_plan_input(
        db, case, sheet, session.mode, session.language, categories
    )
    report = await get_latest_done_report(db, case.id)
    # 模型没成时 prepare_strategy 自己退回题库题单，不抛异常：面试照样能开始
    strategy = await prepare_strategy(
        db, data, sheet, company_reference, report_id=report.id if report else None
    )
    session.strategy = strategy.model_dump(mode="json")
    row = await get_state_row(db, session.id)
    row.state = SessionState(status=READY).model_dump(mode="json")
    session.status = READY
