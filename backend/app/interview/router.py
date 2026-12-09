"""模拟面签接口：/api/interview。文字版页面用；语音通道（K5b）直接调 service.py 里的函数。

面试策略、考察点、对回答的判断都不经接口返回：申请人不可见。
"""

import uuid
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter
from pydantic import BaseModel, Field, StringConstraints

from app.core.db import DbSession
from app.core.domain_models import Case, InterviewSession
from app.core.enums import InterviewMode
from app.core.errors import not_found
from app.core.schemas import Page
from app.interview import service
from app.interview.bank import CASE_FOLLOWUP, CASE_FOLLOWUP_LABEL, CATEGORY_LABELS
from app.interview.schemas import Language, SessionState, SessionStatus, Verdict
from app.interview.voice.router import router as voice_router

router = APIRouter(prefix="/interview", tags=["interview"])

Utterance = Annotated[str, StringConstraints(strip_whitespace=True, max_length=4000)]


class CategoryOption(BaseModel):
    key: str
    label: str


class InterviewOptions(BaseModel):
    categories: list[CategoryOption]  # 训练模式可选的题目类别


class SessionCreate(BaseModel):
    case_id: uuid.UUID
    mode: InterviewMode
    language: Language
    categories: list[str] = Field(default_factory=list)  # 只在训练模式有用；空表示全部


class SessionBrief(BaseModel):
    id: uuid.UUID
    case_id: uuid.UUID
    mode: InterviewMode
    language: str
    status: SessionStatus
    created_at: datetime
    # 这场面试是否以基于 DS-160 的事实底稿为准；False 时页面提示"未基于 DS-160"。准备中为空。
    based_on_ds160: bool | None
    verdict: Verdict | None  # 仿真的模拟结论
    question_count: int  # 已经问到第几题


class MessageOut(BaseModel):
    role: Literal["interviewer", "applicant", "coach"]
    text: str
    kind: str  # 训练模式的点评是 feedback、提示是 hint；其余为空


class SessionOut(SessionBrief):
    categories: list[str]
    error: str | None
    messages: list[MessageOut]
    # 接下来等什么：answer 等申请人回答；review 训练模式里已点评，等"重答 / 下一题"；
    # 空表示不在进行中
    awaiting: Literal["answer", "review"] | None


class AnswerIn(BaseModel):
    text: Utterance  # 空字符串表示申请人一直没有应答


class PartialIn(BaseModel):
    text: Utterance
    elapsed_seconds: float = Field(ge=0)


class PartialOut(BaseModel):
    interrupted: bool
    session: SessionOut


class CommandIn(BaseModel):
    command: Literal["hint", "retry", "next", "end"]


def _brief_fields(session: InterviewSession, state: SessionState | None) -> dict:
    strategy = service.session_strategy(session)
    return {
        "id": session.id,
        "case_id": session.case_id,
        "mode": session.mode,
        "language": session.language,
        "status": session.status,
        "created_at": session.created_at,
        "based_on_ds160": strategy.based_on_ds160 if strategy else None,
        "verdict": state.verdict if state else None,
        "question_count": len(state.segments) if state else 0,
    }


async def _out(db: DbSession, session: InterviewSession) -> SessionOut:
    row = await service.get_state_row(db, session.id)
    state = service.session_state(row)
    strategy = service.session_strategy(session)
    simulation = session.mode == InterviewMode.simulation
    messages = [
        MessageOut(
            role=m.role,
            text=m.text,
            # 仿真模式不透露面试官这句话是追问还是下一题
            kind=m.kind if m.role == "coach" and not simulation else "",
        )
        for m in (state.messages if state else [])
    ]
    awaiting = None
    if state is not None and state.status == "in_progress":
        awaiting = "review" if state.phase == "reviewing" else "answer"
    request = (session.strategy or {}).get("request", {})
    return SessionOut(
        **_brief_fields(session, state),
        categories=strategy.categories if strategy else request.get("categories", []),
        error=row.error,
        messages=messages,
        awaiting=awaiting,
    )


@router.get("/options")
async def get_options() -> InterviewOptions:
    categories = [CategoryOption(key=k, label=v) for k, v in CATEGORY_LABELS.items()]
    categories.append(CategoryOption(key=CASE_FOLLOWUP, label=CASE_FOLLOWUP_LABEL))
    return InterviewOptions(categories=categories)


@router.post("/sessions", status_code=201)
async def create_session(body: SessionCreate, db: DbSession) -> SessionOut:
    """建一场面试。面试策略在后台生成，场次先是"准备中"，轮询到 ready 后再调 start。"""
    session = await service.create_session(
        db, body.case_id, body.mode, body.language, body.categories
    )
    return await _out(db, session)


@router.get("/sessions")
async def list_sessions(case_id: uuid.UUID, db: DbSession) -> Page[SessionBrief]:
    """该个案的全部场次，新的在前。"""
    if await db.get(Case, case_id) is None:
        raise not_found("个案不存在")
    sessions = await service.list_sessions(db, case_id)
    items = []
    for s in sessions:
        state = service.session_state(await service.get_state_row(db, s.id))
        items.append(SessionBrief(**_brief_fields(s, state)))
    return Page(items=items, total=len(items))


@router.get("/sessions/{session_id}")
async def get_session(session_id: uuid.UUID, db: DbSession) -> SessionOut:
    return await _out(db, await service.get_session(db, session_id))


@router.post("/sessions/{session_id}/start")
async def start_session(session_id: uuid.UUID, db: DbSession) -> SessionOut:
    """开始面试：面试官问第一题。"""
    await service.start_interview(db, session_id)
    return await _out(db, await service.get_session(db, session_id))


@router.post("/sessions/{session_id}/answer")
async def answer(session_id: uuid.UUID, body: AnswerIn, db: DbSession) -> SessionOut:
    """申请人说完一句话，面试官（训练模式是教练）给出下一句。"""
    await service.decide(db, session_id, body.text)
    return await _out(db, await service.get_session(db, session_id))


@router.post("/sessions/{session_id}/partial")
async def partial(session_id: uuid.UUID, body: PartialIn, db: DbSession) -> PartialOut:
    """申请人还在说：看要不要打断过长的回答（只在仿真模式会打断）。"""
    decision = await service.check_interrupt(db, session_id, body.text, body.elapsed_seconds)
    session = await service.get_session(db, session_id)
    return PartialOut(interrupted=decision is not None, session=await _out(db, session))


@router.post("/sessions/{session_id}/command")
async def run_command(session_id: uuid.UUID, body: CommandIn, db: DbSession) -> SessionOut:
    """按钮操作：hint 提示、retry 重答、next 下一题（训练模式）；end 提前结束。"""
    await service.command(db, session_id, body.command)
    return await _out(db, await service.get_session(db, session_id))


# 语音通道（K5b）：WebSocket 和它的几个 HTTP 接口，定义在 voice/router.py
router.include_router(voice_router)
