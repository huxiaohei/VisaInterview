"""语音通道调对话控制层的那一层薄壳：每次调用开一个独立的数据库会话，调完就提交。

对话状态全部在数据库里（app.interview.service），所以浏览器断线重连、换一条连接，都能接着来。
"""

import uuid
from collections.abc import Callable
from dataclasses import dataclass

from app.core.db import session_scope
from app.core.enums import InterviewMode
from app.interview import service
from app.interview.schemas import Decision


@dataclass
class Snapshot:
    """连上来时这场面试的样子。"""

    status: str
    mode: InterviewMode
    language: str
    case_id: uuid.UUID
    awaiting: str | None  # answer 等回答；review 训练模式里已点评；None 不在进行中
    open_question: str | None  # 正在等回答的那一问（重连后要再说一遍）
    coach: tuple[str, str] | None  # 训练模式里最近一条教练的话（kind, text）
    verdict: str | None


class ServiceControl:
    def __init__(self, session_id: uuid.UUID) -> None:
        self.session_id = session_id

    async def snapshot(self) -> Snapshot:
        async with session_scope() as db:
            session = await service.get_session(db, self.session_id)
            state = service.session_state(await service.get_state_row(db, self.session_id))
        awaiting = open_question = coach = None
        if state is not None and state.status == "in_progress":
            awaiting = "review" if state.phase == "reviewing" else "answer"
            if state.open_exchange is not None:
                open_question = state.open_exchange.question
            last = state.messages[-1] if state.messages else None
            if last is not None and last.role == "coach":
                coach = (last.kind, last.text)
        return Snapshot(
            status=session.status,
            mode=session.mode,
            language=session.language,
            case_id=session.case_id,
            awaiting=awaiting,
            open_question=open_question,
            coach=coach,
            verdict=state.verdict if state else None,
        )

    async def start(self) -> Decision:
        async with session_scope() as db:
            return await service.start_interview(db, self.session_id)

    async def decide(
        self,
        utterance: str,
        *,
        replace_last: bool = False,
        early: Callable[[str], None] | None = None,
        ahead: Callable[[str], None] | None = None,
    ) -> Decision:
        """early：模型判断一出来、面试官要说的话已经确定时先调它（还没落库）；
        ahead：调模型之前先预告答得清楚时要问的下一题。见 service.decide。"""
        async with session_scope() as db:
            return await service.decide(
                db,
                self.session_id,
                utterance,
                replace_last=replace_last,
                early=early,
                ahead=ahead,
            )

    async def check_interrupt(self, partial_text: str, elapsed_seconds: float) -> Decision | None:
        async with session_scope() as db:
            return await service.check_interrupt(db, self.session_id, partial_text, elapsed_seconds)

    async def check_interrupt_replacing_last(
        self, partial_text: str, elapsed_seconds: float
    ) -> Decision | None:
        async with session_scope() as db:
            return await service.check_interrupt_replacing_last(
                db, self.session_id, partial_text, elapsed_seconds
            )

    async def command(self, name: str) -> Decision:
        async with session_scope() as db:
            return await service.command(db, self.session_id, name)
