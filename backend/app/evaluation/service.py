"""评估报告的发起和读取。给其他模块用的入口：

    # 面试结束时调：仿真正常结束的就在后台出报告
    await on_interview_finished(db, session_id) -> Evaluation | None
    # 让一场面试有报告（页面和接口用）
    await ensure_evaluation(db, session_id, regenerate=False) -> Evaluation
    # 个案最近一次评估的结论
    await get_latest_evaluation(db, case_id) -> LatestEvaluation | None

这里的函数都不提交事务，由调用方的会话提交。
"""

import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.domain_models import InterviewSession
from app.core.enums import InterviewMode
from app.core.errors import AppError, not_found
from app.core.jobs import enqueue
from app.evaluation.models import DONE, FAILED, PENDING, Evaluation
from app.evaluation.schemas import CONCLUSION_LABELS, EvaluationSummary, LatestEvaluation
from app.interview.schemas import ABORTED, FINISHED
from app.interview.service import session_strategy

RUN_JOB = "evaluation.run"  # 任务名与模型调用的 purpose 一致

TRAINING_HAS_NO_REPORT = "训练模式不出评估报告，只有仿真模式的面试有。"
NOT_FINISHED = "这场面试还没有结束，结束后才能生成评估报告。"
ENDED_EARLY = "这场面试是提前结束的，没有完整的问答，不出评估报告。"
ALREADY_RUNNING = "这场面试的评估报告正在生成，请等它完成。"


def _eligibility_error(session: InterviewSession) -> str | None:
    """这场面试能不能出评估报告；不能时返回原因。"""
    if session.mode != InterviewMode.simulation:
        return TRAINING_HAS_NO_REPORT
    if session.status == ABORTED:
        return ENDED_EARLY
    if session.status != FINISHED:
        return NOT_FINISHED
    return None


def evaluation_summary(evaluation: Evaluation) -> EvaluationSummary | None:
    """报告的结构化结论；没生成完（或失败）时没有。"""
    if evaluation.status != DONE or not evaluation.summary:
        return None
    return EvaluationSummary.model_validate(evaluation.summary)


async def list_evaluations(
    db: AsyncSession, *, case_id: uuid.UUID, session_id: uuid.UUID | None = None
) -> list[Evaluation]:
    """该个案（或其中一场面试）的全部评估报告，新的在前。"""
    stmt = select(Evaluation).where(Evaluation.case_id == case_id)
    if session_id is not None:
        stmt = stmt.where(Evaluation.session_id == session_id)
    stmt = stmt.order_by(Evaluation.created_at.desc(), Evaluation.version.desc())
    return list((await db.scalars(stmt)).all())


async def ensure_evaluation(
    db: AsyncSession, session_id: uuid.UUID, *, regenerate: bool = False
) -> Evaluation:
    """让这场面试有一份评估报告，返回它（可能还在生成中）。

    还没有报告（或上一份失败了）时新建一份并交给后台生成；已经有时直接返回最新的那份。
    regenerate=True：不管有没有，重新生成一份，旧的保留。训练模式、没结束或提前结束的面试抛 409。
    """
    # 锁住场次这一行：页面重复打开、面试结束的钩子同时到达时，只建一份
    stmt = select(InterviewSession).where(InterviewSession.id == session_id).with_for_update()
    session = (await db.scalars(stmt)).first()
    if session is None:
        raise not_found("这场模拟面签不存在")
    error = _eligibility_error(session)
    if error:
        raise AppError(409, "conflict", error)

    existing = await list_evaluations(db, case_id=session.case_id, session_id=session_id)
    latest = existing[0] if existing else None
    if latest is not None and latest.status == PENDING:
        if regenerate:
            raise AppError(409, "conflict", ALREADY_RUNNING)
        return latest
    if latest is not None and latest.status != FAILED and not regenerate:
        return latest

    last_version = await db.scalar(
        select(func.max(Evaluation.version)).where(Evaluation.session_id == session_id)
    )
    evaluation = Evaluation(
        session_id=session_id, case_id=session.case_id, version=(last_version or 0) + 1
    )
    db.add(evaluation)
    await db.flush()
    await enqueue(db, RUN_JOB, {"evaluation_id": str(evaluation.id)}, case_id=session.case_id)
    return evaluation


async def on_interview_finished(db: AsyncSession, session_id: uuid.UUID) -> Evaluation | None:
    """面试结束时调：仿真正常结束的，让后台去生成评估报告。

    训练模式和提前结束的什么都不做，返回 None。
    可以重复调：已经有报告时不会再建。
    """
    session = await db.get(InterviewSession, session_id)
    if session is None or _eligibility_error(session):
        return None
    return await ensure_evaluation(db, session_id)


async def get_latest_evaluation(db: AsyncSession, case_id: uuid.UUID) -> LatestEvaluation | None:
    """该个案最近一份已完成的评估报告的结论；没有返回 None。生成中和失败的不算。

    "最近"按报告生成完成的时间：对旧场次重新生成的，也算最近的一份。
    """
    stmt = (
        select(Evaluation)
        .where(Evaluation.case_id == case_id, Evaluation.status == DONE)
        .order_by(Evaluation.finished_at.desc())
        .limit(1)
    )
    evaluation = (await db.scalars(stmt)).first()
    summary = evaluation_summary(evaluation) if evaluation is not None else None
    if evaluation is None or summary is None or evaluation.finished_at is None:
        return None
    return LatestEvaluation(
        evaluation_id=evaluation.id,
        session_id=evaluation.session_id,
        case_id=evaluation.case_id,
        language=evaluation.trace.get("language", ""),
        based_on_ds160=bool(evaluation.trace.get("based_on_ds160")),
        conclusion=summary.conclusion,
        conclusion_label=CONCLUSION_LABELS[summary.conclusion],
        dimensions=summary.dimensions,
        inconsistency_count=summary.inconsistency_count,
        risky_statement_count=summary.risky_statement_count,
        practice_categories=summary.practice_categories,
        finished_at=evaluation.finished_at,
    )


async def session_basics(db: AsyncSession, evaluation: Evaluation) -> tuple[str, bool | None]:
    """报告对应的那场面试的语言，和是否基于 DS-160。"""
    session = await db.get(InterviewSession, evaluation.session_id)
    strategy = session_strategy(session) if session is not None else None
    language = session.language if session is not None else ""
    return language, (strategy.based_on_ds160 if strategy else None)
