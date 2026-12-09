"""模拟面签的存取，以及给语音通道（K5b）和评估报告（K6）用的入口。

控制层（K5b 直接调，文字版页面的接口也是调它们）：

    await start_interview(db, session_id) -> Decision
    await decide(db, session_id, utterance, replace_last=False) -> Decision
    await check_interrupt(db, session_id, partial_text, elapsed_seconds) -> Decision | None
    await command(db, session_id, name) -> Decision          # hint / retry / next / end

转写记录（K6 读）：

    await get_transcript(db, session_id) -> Transcript
    await get_latest_finished_session(db, case_id) -> InterviewSession | None

这里的函数都不提交事务，由调用方的会话提交。
"""

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.domain_models import Case, FactSheet, InterviewSession
from app.core.enums import CaseStatus, InterviewMode
from app.core.errors import AppError, not_found
from app.core.jobs import enqueue
from app.facts.service import get_latest_fact_sheet, to_data
from app.interview import controller
from app.interview.bank import CASE_FOLLOWUP, CATEGORY_LABELS
from app.interview.models import InterviewState
from app.interview.prompts import Runtime, facts_text
from app.interview.schemas import (
    FINISHED,
    PREPARING,
    Decision,
    SessionState,
    Strategy,
    Transcript,
)
from app.precheck.prompt import sensitive_values

PREPARE_JOB = "interview.prepare"
NO_FACT_SHEET = "这个个案还没有事实底稿，无法开始模拟面签。请先确认材料并生成事实底稿。"

# 模拟面签开始时，还在这些状态的个案推进到"模拟面签中"；已经走到后面的不往回拨
_BEFORE_SIMULATING = (
    CaseStatus.created,
    CaseStatus.collecting,
    CaseStatus.prechecked,
    CaseStatus.ds160_checking,
    CaseStatus.ds160_confirmed,
)


# ---------- 场次 ----------


async def create_session(
    db: AsyncSession,
    case_id: uuid.UUID,
    mode: InterviewMode,
    language: str,
    categories: list[str] | None = None,
) -> InterviewSession:
    """建一场面试并让后台去生成面试策略。场次先是"准备中"，策略好了变成"可以开始"。"""
    if await db.get(Case, case_id) is None:
        raise not_found("个案不存在")
    if await get_latest_fact_sheet(db, case_id) is None:
        raise AppError(409, "conflict", NO_FACT_SHEET)
    categories = list(dict.fromkeys(categories or []))
    unknown = [c for c in categories if c not in CATEGORY_LABELS and c != CASE_FOLLOWUP]
    if unknown:
        raise AppError(422, "validation_error", f"不认识的题目类别：{'、'.join(unknown)}")
    if mode != InterviewMode.training:
        categories = []  # 只有训练模式可以选类别
    session = InterviewSession(
        case_id=case_id,
        mode=mode,
        language=language,
        status=PREPARING,
        strategy={"request": {"categories": categories}},
    )
    db.add(session)
    await db.flush()
    db.add(InterviewState(session_id=session.id, state={}))
    await db.flush()
    await enqueue(db, PREPARE_JOB, {"session_id": str(session.id)}, case_id=case_id)
    return session


async def get_session(db: AsyncSession, session_id: uuid.UUID) -> InterviewSession:
    session = await db.get(InterviewSession, session_id)
    if session is None:
        raise not_found("这场模拟面签不存在")
    return session


async def get_state_row(
    db: AsyncSession, session_id: uuid.UUID, *, lock: bool = False
) -> InterviewState:
    stmt = select(InterviewState).where(InterviewState.session_id == session_id)
    if lock:
        # 同一场面试的决定一个一个来：语音通道可能同时发来"说到一半"和"说完了"
        stmt = stmt.with_for_update()
    row = (await db.scalars(stmt)).first()
    if row is None:
        raise not_found("这场模拟面签不存在")
    return row


async def list_sessions(db: AsyncSession, case_id: uuid.UUID) -> list[InterviewSession]:
    """该个案的全部场次，新的在前。"""
    stmt = (
        select(InterviewSession)
        .where(InterviewSession.case_id == case_id)
        .order_by(InterviewSession.created_at.desc())
    )
    return list((await db.scalars(stmt)).all())


def session_strategy(session: InterviewSession) -> Strategy | None:
    """场次的面试策略；还在准备中（或准备失败）时没有，返回 None。"""
    if "items" not in (session.strategy or {}):
        return None
    return Strategy.model_validate(session.strategy)


def session_state(row: InterviewState) -> SessionState | None:
    return SessionState.model_validate(row.state) if row.state else None


# ---------- 控制层 ----------


async def _load(
    db: AsyncSession, session_id: uuid.UUID
) -> tuple[InterviewSession, InterviewState, Runtime]:
    session = await get_session(db, session_id)
    row = await get_state_row(db, session_id, lock=True)
    strategy = session_strategy(session)
    state = session_state(row)
    if strategy is None or state is None:
        if session.status == PREPARING:
            raise controller.conflict("面试策略还在准备中，请稍等")
        raise controller.conflict("这场面试没有准备成功，请重新开始一场")
    sheet_row = await db.get(FactSheet, strategy.fact_sheet_id)
    if sheet_row is None:
        raise not_found("这场面试依据的事实底稿不存在")
    sheet = to_data(sheet_row)
    runtime = Runtime(
        strategy=strategy,
        state=state,
        facts_text=facts_text(sheet),
        sensitive=sensitive_values(sheet),
        case_id=session.case_id,
    )
    return session, row, runtime


def build_transcript(
    session: InterviewSession, strategy: Strategy, state: SessionState
) -> Transcript:
    return Transcript(
        session_id=session.id,
        case_id=session.case_id,
        mode=strategy.mode,
        language=strategy.language,
        status=state.status,
        based_on_ds160=strategy.based_on_ds160,
        fact_sheet_id=strategy.fact_sheet_id,
        fact_sheet_version=strategy.fact_sheet_version,
        verdict=state.verdict,
        started_at=state.started_at,
        finished_at=state.finished_at,
        segments=state.segments,
        skipped_questions=[i for i in strategy.items if i.id in state.skipped],
    )


async def _save(
    db: AsyncSession,
    session: InterviewSession,
    row: InterviewState,
    rt: Runtime,
    *,
    undo: dict | None = None,
) -> None:
    state = rt.state
    row.state = state.model_dump(mode="json")
    row.undo = undo
    session.status = state.status
    session.transcript = build_transcript(session, rt.strategy, state).model_dump(mode="json")
    if state.started_at and state.finished_at:
        session.duration_seconds = int((state.finished_at - state.started_at).total_seconds())
    else:
        session.duration_seconds = None
    await db.flush()
    if state.status == FINISHED:
        # 面试结束：让后台去生成评估报告（训练模式、提前结束的它自己会跳过；重复调不会多建）。
        # 在函数里导入，避免和 evaluation 模块循环导入。
        from app.evaluation.service import on_interview_finished

        await on_interview_finished(db, session.id)


async def start_interview(db: AsyncSession, session_id: uuid.UUID) -> Decision:
    """开始面试，返回第一题。"""
    session, row, rt = await _load(db, session_id)
    decision = await controller.begin(rt)
    await _save(db, session, row, rt)
    case = await db.get(Case, session.case_id)
    if case is not None and case.status in _BEFORE_SIMULATING:
        case.status = CaseStatus.simulating
    return decision


async def decide(
    db: AsyncSession,
    session_id: uuid.UUID,
    utterance: str,
    *,
    replace_last: bool = False,
    early: controller.Early | None = None,
    ahead: controller.Early | None = None,
) -> Decision:
    """申请人说完了一句话，决定面试官下一句说什么。

    utterance 为空字符串表示申请人一直没有应答（仿真模式：重复一次问题，再没有就进入下一题）。

    replace_last=True：上一次 decide 作废，用这次的 utterance 重新决定。语音通道把句中停顿误判成
    "说完了"、而申请人在面试官出声之前又接着说时用：把前后两段合成一句传进来。

    early：仿真模式里，模型的判断一出来、面试官要说的话已经确定时（还没落库），先用那句话调它一次，
    语音通道可以马上去合成。返回的 Decision.text 与之相同。要结束面试时不调。

    ahead：仿真模式里，调模型之前先用"答得清楚时要问的下一题"调它一次，语音通道可以先合成着；
    最后说的不一定是它。下一步是结束时不调。
    """
    session, row, rt = await _load(db, session_id)
    if replace_last:
        if not row.undo:
            raise controller.conflict("没有可以作废的上一轮")
        rt.state = SessionState.model_validate(row.undo)
    before = rt.state.model_dump(mode="json")
    decision = await controller.on_utterance(db, rt, utterance, early, ahead)
    await _save(db, session, row, rt, undo=before)
    return decision


async def check_interrupt(
    db: AsyncSession, session_id: uuid.UUID, partial_text: str, elapsed_seconds: float
) -> Decision | None:
    """申请人还在说：要不要打断过长的回答。

    partial_text 是这一轮到目前为止识别出的文字，elapsed_seconds 是这一轮已经说了多久。
    返回 None 表示不打断（什么都没有改）。返回 Decision 表示打断：action 是 "interrupt"
    （或 "end"，如果这已经是最后一题），text 是面试官要说的话，已说出的部分记为这道题的回答。
    不调模型，可以每隔一两秒调一次。
    """
    session, row, rt = await _load(db, session_id)
    decision = controller.on_partial(rt, partial_text, elapsed_seconds)
    if decision is not None:
        await _save(db, session, row, rt)
    return decision


async def check_interrupt_replacing_last(
    db: AsyncSession, session_id: uuid.UUID, partial_text: str, elapsed_seconds: float
) -> Decision | None:
    """申请人续说期间要不要打断（K5b 语音通道用）。

    语音通道把句中停顿判成"说完了"并已经 decide 过前半句、而申请人在面试官出声前又接着说时，
    控制层的状态已经按前半句往前走了。这时按"作废上一次 decide 之后"的状态判断：
    返回 None 表示不打断，什么都没有改（上一次 decide 照旧可以用 replace_last 作废）；
    返回 Decision 表示打断，上一次 decide 作废，partial_text 记为那道题被打断的回答。
    没有可以作废的上一轮时返回 None。不调模型。
    """
    session, row, rt = await _load(db, session_id)
    if not row.undo:
        return None
    rt.state = SessionState.model_validate(row.undo)
    decision = controller.on_partial(rt, partial_text, elapsed_seconds)
    if decision is not None:
        await _save(db, session, row, rt)
    return decision


async def command(db: AsyncSession, session_id: uuid.UUID, name: str) -> Decision:
    """申请人点了按钮。hint 提示、retry 重答、next 下一题只在训练模式有；end 提前结束，都有。"""
    session, row, rt = await _load(db, session_id)
    decision = await controller.on_command(db, rt, name)
    await _save(db, session, row, rt)
    return decision


# ---------- 转写记录 ----------


async def get_transcript(db: AsyncSession, session_id: uuid.UUID) -> Transcript:
    """一场面试的转写记录，按题分段：每题有问题、申请人的回答、是否追问及原因。

    面试进行中也能读（读到的是到目前为止的部分）；还没开始时 segments 为空。
    """
    session = await get_session(db, session_id)
    strategy = session_strategy(session)
    if strategy is None:
        raise controller.conflict("这场面试还没有准备好，没有转写记录")
    row = await get_state_row(db, session_id)
    return build_transcript(session, strategy, session_state(row) or SessionState())


async def get_latest_finished_session(
    db: AsyncSession, case_id: uuid.UUID, mode: InterviewMode = InterviewMode.simulation
) -> InterviewSession | None:
    """该个案最近一场正常结束的面试（默认找仿真）；没有返回 None。提前结束的不算。"""
    stmt = (
        select(InterviewSession)
        .where(
            InterviewSession.case_id == case_id,
            InterviewSession.mode == mode,
            InterviewSession.status == FINISHED,
        )
        .order_by(InterviewSession.created_at.desc())
        .limit(1)
    )
    return (await db.scalars(stmt)).first()
