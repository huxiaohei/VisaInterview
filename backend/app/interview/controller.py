"""对话控制层：逐句决定面试官下一句说什么。

骨架是确定的状态机：现在第几题、这道题追问过几次、整场问了多少、下一题是什么，都由这里的代码管。
模型每句只做一件事：判断申请人刚说的话（清楚 / 含糊 / 与底稿不符 / 风险表述 / 没听懂 / 没作答），
需要时写出追问的那一句。"进入下一题"说的是面试策略里预先写好的题，不经模型改写。
所以模型超时或失败时总有话可说：直接问预备好的下一题。

这里的函数只改内存里的 Runtime（策略 + 运行状态），不读写数据库；存取在 service.py。
db 参数只是原样传给模型网关。
"""

import json
import logging
import re
import time
from collections.abc import Callable
from typing import Any, get_args

from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import utcnow
from app.core.enums import InterviewMode
from app.core.errors import AppError
from app.interview.config import get_interview_settings
from app.interview.prompts import (
    REPLY_LIMIT_EN,
    REPLY_LIMIT_ZH,
    Runtime,
    build_coach_request,
    build_judge_request,
)
from app.interview.schemas import (
    VERDICT_LABELS,
    Assessment,
    ChatMessage,
    CoachOutput,
    Decision,
    DecisionLog,
    Exchange,
    Segment,
    SessionState,
    TurnJudgement,
    Verdict,
)
from app.interview.strategy import drop_key, drop_rank
from app.llm.gateway import LLMError, LLMRequest, complete, stream

logger = logging.getLogger(__name__)

# 预备好的句子：不经模型，随时可用
LINES: dict[str, dict[str, str]] = {
    "zh": {
        "follow_up": "请说得具体一些。",
        "redirect": "请直接回答我的问题：",
        "thanks": "谢谢。",
        "closing": "好的，今天的面谈到这里。",
        "verdict": "本次模拟的结论：{verdict}。",
        "aborted": "本次模拟面签已提前结束，没有结论。",
        "training_done": "这次选的题都练完了，练习结束。",
        "training_stopped": "练习已结束。",
    },
    "en": {
        "follow_up": "Please be more specific.",
        "redirect": "Please answer my question: ",
        "thanks": "Thank you.",
        "closing": "All right, that is all for today.",
        "verdict": "Result of this mock interview: {verdict}.",
        "aborted": "This mock interview was ended early. There is no result.",
        "training_done": "You have finished all the selected questions. Practice is over.",
        "training_stopped": "The practice session is over.",
    },
}
# 教练的话一律用中文
COACH_FAILED = "这一题的点评暂时没有生成出来。你可以重新回答这一题，或者进入下一题。"
HINT_FAILED = "提示暂时没有生成出来。可以稍后再点一次“提示”，或者先按自己的理解回答。"

_SEVERITY = {"pass": 0, "further_review": 1, "fail": 2}
_SENTENCE_END = re.compile(r"(?<=[。！？!?])\s*|(?<=[.])\s+")
_CJK = re.compile(r"[一-鿿]")
_WORD = re.compile(r"[A-Za-z0-9']+")


def conflict(message: str) -> AppError:
    return AppError(409, "conflict", message)


def split_sentences(text: str) -> list[str]:
    """把一段话按句切开。语音通道要逐句送去合成（长文本整段送会卡住）。"""
    return [s.strip() for s in _SENTENCE_END.split(text) if s and s.strip()]


def speech_length(text: str) -> int:
    """一段话有多长：汉字按字数，英文和数字按词数。"""
    return len(_CJK.findall(text)) + len(_WORD.findall(_CJK.sub(" ", text)))


def _usable_reply(text: str, language: str) -> str | None:
    """模型写的那句话能不能用：不能为空，不能超过长度上限。不能用就返回 None，由预备的句子顶上。"""
    text = " ".join(text.split())
    limit = REPLY_LIMIT_ZH if language == "zh" else REPLY_LIMIT_EN
    if not text or speech_length(text) > limit:
        return None
    return text


# 申请人刚说的话一判断出来、面试官要说什么已经确定时，控制层把那句话先交给调用方（语音通道去合成），
# 不等模型写完 verdict 和 reason。参数是面试官要说的话（全文）。
Early = Callable[[str], None]

_ASSESSMENTS = set(get_args(Assessment))
_FENCE_HEAD = re.compile(r"^\s*```[a-zA-Z]*\s*")


def _string_field(text: str, name: str) -> str | None:
    """在（可能还没写完的）JSON 文字里找字符串字段 name 的完整取值；还没写完返回 None。"""
    m = re.search(rf'"{name}"\s*:\s*"((?:[^"\\]|\\.)*)"', text)
    if m is None:
        return None
    try:
        return json.loads(f'"{m.group(1)}"')
    except json.JSONDecodeError:
        return None


def judgement_head(text: str) -> tuple[str, str] | None:
    """模型边写边读：assessment 和 reply 都写完了就返回（assessment, reply），否则 None。
    assessment 不是认得的取值也返回 None（整段读完后按输出不合规处理）。"""
    text = _FENCE_HEAD.sub("", text, count=1)
    assessment = _string_field(text, "assessment")
    if assessment is None or assessment not in _ASSESSMENTS:
        return None
    reply = _string_field(text, "reply")
    return None if reply is None else (assessment, reply)


class _Turn:
    """一次决定的过程记录：计时、模型调用的结果。"""

    def __init__(self, trigger: str) -> None:
        self.trigger = trigger
        self.started = time.monotonic()
        self.llm_ms: int | None = None
        self.fallback = False
        self.error = ""
        self.call_id = None

    async def call(
        self, db: AsyncSession | None, request: LLMRequest, timeout: float
    ) -> BaseModel | None:
        """带超时地调一次模型，不重试。超时或失败返回 None，并记下这次用了兜底。

        超时交给网关掐（这样被掐断的调用也记入 llm_calls）；对话里等不起重试，失败就直接兜底。
        """
        started = time.monotonic()
        request = request.model_copy(update={"timeout_seconds": timeout, "retry": False})
        try:
            resp = await complete(db, request)  # type: ignore[arg-type]
        except LLMError as exc:
            self.error = str(exc)[:300]
        else:
            self.llm_ms = int((time.monotonic() - started) * 1000)
            self.call_id = resp.call_id
            return resp.parsed
        self.llm_ms = int((time.monotonic() - started) * 1000)
        self.fallback = True
        logger.warning("控制层的模型调用没有成功，用兜底（%s）：%s", request.purpose, self.error)
        return None

    async def stream_judgement(
        self,
        db: AsyncSession | None,
        request: LLMRequest,
        timeout: float,
        on_head: Callable[[str, str], None],
    ) -> tuple[tuple[str, str] | None, TurnJudgement | None]:
        """流式地调一次逐句判断，不重试。返回（assessment 和 reply，整段判断）。

        assessment 和 reply 一写完就调 on_head（只调一次）。整段读完、网关按 TurnJudgement
        校验通过时第二项才有值；超时、失败、输出不合规时第二项是 None，原因记在 error 里。
        是否兜底由调用方决定。
        """
        started = time.monotonic()
        request = request.model_copy(update={"timeout_seconds": timeout, "retry": False})
        text = ""
        head: tuple[str, str] | None = None
        full: TurnJudgement | None = None
        try:
            async with stream(db, request) as s:  # type: ignore[arg-type]
                async for piece in s:
                    text += piece
                    if head is None and (head := judgement_head(text)) is not None:
                        on_head(*head)
            assert s.response is not None
            self.call_id = s.response.call_id
            assert isinstance(s.response.parsed, TurnJudgement)
            full = s.response.parsed
        except LLMError as exc:
            self.error = str(exc)[:300]
            logger.warning("逐句判断没有完整拿到（%s）：%s", request.purpose, self.error)
        self.llm_ms = int((time.monotonic() - started) * 1000)
        if full is not None and head is not None and (full.assessment, full.reply) != head:
            # 整段解析出的和边读边找到的不一样（不该发生）：以先交出去的为准
            full = full.model_copy(update={"assessment": head[0], "reply": head[1]})
        return head, full


def _decide(
    rt: Runtime,
    turn: _Turn,
    action: str,
    text: str,
    *,
    speaker: str = "interviewer",
    verdict: Verdict | None = None,
) -> Decision:
    """记下面试官（或教练）要说的话，生成控制层的输出。每个入口最后都走这里。"""
    state = rt.state
    now = utcnow()
    state.messages.append(ChatMessage(role=speaker, text=text, kind=action, at=now))  # type: ignore[arg-type]
    latency = int((time.monotonic() - turn.started) * 1000)
    state.decisions.append(
        DecisionLog(
            seq=len(state.decisions) + 1,
            trigger=turn.trigger,
            action=action,
            latency_ms=latency,
            llm_ms=turn.llm_ms,
            fallback=turn.fallback,
            error=turn.error,
            llm_call_id=turn.call_id,
            at=now,
        )
    )
    ended = state.status != "in_progress"
    seg = state.segment
    awaiting: Any = None
    if not ended:
        awaiting = "review" if state.phase == "reviewing" else "answer"
    return Decision(
        action=action,  # type: ignore[arg-type]
        text=text,
        sentences=split_sentences(text),
        question_id=None if ended or seg is None else seg.question_id,
        speaker=speaker,  # type: ignore[arg-type]
        fallback=turn.fallback,
        latency_ms=latency,
        verdict=verdict,
        session_status=state.status,
        awaiting=awaiting,
    )


def _lines(rt: Runtime) -> dict[str, str]:
    return LINES[rt.strategy.language]


def _is_simulation(rt: Runtime) -> bool:
    return rt.strategy.mode == InterviewMode.simulation


def _require_running(state: SessionState) -> None:
    if state.status == "ready":
        raise conflict("这场面试还没有开始")
    if state.status != "in_progress":
        raise conflict("这场面试已经结束")


# ---------- 推进：下一题、结束 ----------


def _open_item(rt: Runtime, index: int) -> str:
    """开始题单里的第 index 题，返回主问题的问法。"""
    item = rt.strategy.items[index]
    state = rt.state
    state.current = index
    state.phase = "answering"
    state.questions_asked += 1
    state.segments.append(
        Segment(
            question_id=item.id,
            index=len(state.segments) + 1,
            category=item.category,
            source=item.source,
            bank_id=item.bank_id,
            point_ids=item.point_ids,
            question=item.text,
            checkpoints=item.checkpoints,
            expected=item.expected,
            exchanges=[Exchange(kind="main", question=item.text, asked_at=utcnow())],
        )
    )
    return item.text


def _add_exchange(rt: Runtime, kind: str, question: str, reason: str) -> None:
    seg = rt.state.segment
    assert seg is not None
    seg.exchanges.append(
        Exchange(kind=kind, question=question, reason=reason, asked_at=utcnow())  # type: ignore[arg-type]
    )
    if kind == "follow_up":
        rt.state.questions_asked += 1


def verdict_floor(state: SessionState) -> Verdict:
    """结论至少要到哪一档。有两道以上的题是先说得与底稿不符或有风险、追问后才改口的，
    即使最后都说清了，也不给"通过"（模型给的结论同样受这条限制）。"""
    corrected = 0
    for seg in state.segments:
        answered = [e for e in seg.exchanges if e.answer is not None]
        if any(e.assessment in ("inconsistent", "risky") for e in answered[:-1]):
            corrected += 1
    return "further_review" if corrected >= 2 else "pass"


def _stricter(a: Verdict, b: Verdict) -> Verdict:
    return a if _SEVERITY[a] >= _SEVERITY[b] else b


def rule_verdict(state: SessionState) -> Verdict:
    """不靠模型、按已有的判断记录算出的模拟结论。最后一句的判断没成时用它。"""
    serious = minor = 0
    for seg in state.segments:
        answered = [e for e in seg.exchanges if e.answer is not None]
        if not answered:
            continue
        last = answered[-1]
        if last.assessment in ("inconsistent", "risky"):
            serious += 1
        elif last.assessment != "clear":  # 含糊、没作答、没应答、被打断，或没经过判断
            minor += 1
    if serious >= 2:
        return "fail"
    if serious == 1 or minor >= 2:
        return "further_review"
    return verdict_floor(state)


def _finish(rt: Runtime, *, by_model: bool) -> tuple[str, Verdict | None]:
    """正常结束。返回（结束语，模拟结论）。训练模式没有结论。"""
    state = rt.state
    state.status = "finished"
    state.finished_at = utcnow()
    lines = _lines(rt)
    if not _is_simulation(rt):
        return lines["training_done"], None
    if by_model and state.last_model_verdict is not None:
        verdict = _stricter(state.last_model_verdict, verdict_floor(state))
        state.verdict, state.verdict_by = verdict, "model"
    else:
        # 最后一句没有经过模型判断：按规则算，并参考模型上一次给的结论，取较重的
        verdict = rule_verdict(state)
        if state.last_model_verdict is not None:
            verdict = _stricter(verdict, state.last_model_verdict)
        state.verdict, state.verdict_by = verdict, "rule"
    label = VERDICT_LABELS[state.verdict][rt.strategy.language]
    return f"{lines['closing']}{_sep(rt)}{lines['verdict'].format(verdict=label)}", state.verdict


def _sep(rt: Runtime) -> str:
    return "" if rt.strategy.language == "zh" else " "


def _next_index(rt: Runtime) -> int | None:
    """下一道要问的题在题单里的下标；没有了返回 None。

    仿真模式有题量上限：追问占掉了位置、剩下的题问不完时，按 strategy.drop_rank 的顺序略过一些
    （同一档里先略过排在后面的），记在 state.skipped 里。排题时总是留出 FOLLOW_UP_RESERVE 个位置：
    后面的题答得与底稿不符时还有追问的余地。题单问完了位置还有剩，再把略过的题里最要紧的补问回来。
    """
    state = rt.state
    items = rt.strategy.items
    remaining = _remaining(rt)
    if not _is_simulation(rt):
        return remaining[0] if remaining else None
    levels = {p.id: p.level for p in rt.strategy.followup_points}
    budget = rt.strategy.max_questions - state.questions_asked
    planned = max(budget - get_interview_settings().FOLLOW_UP_RESERVE, 0)
    while remaining and len(remaining) > planned:
        drop = min(remaining, key=lambda i: drop_key(items[i], levels, i))
        remaining.remove(drop)
        state.skipped.append(items[drop].id)
    if remaining:
        return remaining[0]
    if budget > 0 and state.skipped:
        index = {item.id: i for i, item in enumerate(items)}
        back = max(state.skipped, key=lambda q: drop_key(items[index[q]], levels, index[q]))
        state.skipped.remove(back)
        return index[back]
    return None


def _remaining(rt: Runtime) -> list[int]:
    """题单里还没问、也没被略过的题的下标。"""
    state = rt.state
    asked = {seg.question_id for seg in state.segments}
    return [
        i
        for i, item in enumerate(rt.strategy.items)
        if item.id not in asked and item.id not in state.skipped
    ]


def _advance(
    rt: Runtime, turn: _Turn, *, by_model: bool, prefix: str = "", action: str = "next"
) -> Decision:
    """进入下一题；没有下一题了就结束。prefix 是接在前面说的话（打断时的"谢谢。"）。"""
    lead = f"{prefix}{_sep(rt)}" if prefix else ""
    following = _next_index(rt)
    if following is not None:
        return _decide(rt, turn, action, lead + _open_item(rt, following))
    text, verdict = _finish(rt, by_model=by_model)
    return _decide(rt, turn, "end", lead + text, verdict=verdict)


def _can_follow_up(rt: Runtime, *, serious: bool) -> bool:
    """还能不能在这道题上追问：这道题的追问次数没到上限；整场的题量还有位置，
    而且追问之后仍然够问满最少的主问题数（题单本身不到这个数时以题单为准）。
    serious：回答与底稿不符或有风险表述。这种回答的第一次追问只受整场题量上限限制
    （宁可少问一道主问题）。其余的追问只能挤掉不要紧的题：对应中、高等级追问点的题
    （drop_rank >= 3）不能被挤掉，也不能动用留出的位置（FOLLOW_UP_RESERVE）。"""
    settings = get_interview_settings()
    state = rt.state
    seg = state.segment
    assert seg is not None
    done = sum(1 for e in seg.exchanges if e.kind == "follow_up")
    mains = len(state.segments)
    remaining = _remaining(rt)
    levels = {p.id: p.level for p in rt.strategy.followup_points}
    keep = sum(1 for i in remaining if drop_rank(rt.strategy.items[i], levels) >= 3)
    owed = max(keep, min(len(remaining), max(0, settings.MIN_MAIN_QUESTIONS - mains)))
    owed += settings.FOLLOW_UP_RESERVE
    if serious and done == 0:
        owed = 0
    return (
        done < settings.MAX_FOLLOW_UPS_PER_QUESTION
        and state.questions_asked + 1 + owed <= rt.strategy.max_questions
    )


# ---------- 入口 ----------


async def begin(rt: Runtime) -> Decision:
    """开始面试：问第一题。"""
    state = rt.state
    if state.status != "ready":
        raise conflict("这场面试已经开始过了")
    if not rt.strategy.items:
        raise conflict("面试策略里没有题目，无法开始")
    turn = _Turn("start")
    state.status = "in_progress"
    state.started_at = utcnow()
    return _decide(rt, turn, "ask", _open_item(rt, 0))


async def on_utterance(
    db: AsyncSession | None,
    rt: Runtime,
    utterance: str,
    early: Early | None = None,
    ahead: Early | None = None,
) -> Decision:
    """申请人说完了一句话：决定面试官下一句说什么。

    early（只在仿真模式）：模型判断出来、面试官要说的话已经确定时，先用那句话调一次 early，
    不等模型写完；最后返回的 Decision 的 text 与之相同。要结束面试时不调（结束语要等结论）。

    ahead（只在仿真模式）：调模型之前，先用"答得清楚时要问的下一题"调一次 ahead。只是预告，
    不一定用得上（追问、换问法等都会说别的）；下一步是结束时不调。
    """
    _require_running(rt.state)
    utterance = utterance.strip()
    if _is_simulation(rt):
        return await _simulation_turn(db, rt, utterance, early, ahead)
    return await _training_turn(db, rt, utterance)


def _trial(rt: Runtime) -> Runtime:
    """状态的一份副本：在上面先走一遍，看面试官会说什么，不动真的状态。"""
    return Runtime(
        strategy=rt.strategy,
        state=rt.state.model_copy(deep=True),
        facts_text=rt.facts_text,
        sensitive=rt.sensitive,
        case_id=rt.case_id,
    )


def _hand_over(callback: Early, text: str) -> None:
    try:
        callback(text)
    except Exception as exc:
        logger.warning("把面试官的话提前交出去时出错：%s", exc)


async def _simulation_turn(
    db: AsyncSession | None,
    rt: Runtime,
    utterance: str,
    early: Early | None,
    ahead: Early | None = None,
) -> Decision:
    state = rt.state
    ex = state.open_exchange
    seg = state.segment
    if ex is None or seg is None:
        raise conflict("现在不在等申请人回答")
    turn = _Turn("answer")
    now = utcnow()
    asked_again = any(e.kind == "repeat" for e in seg.exchanges)

    if not utterance:
        # 没有应答（F5-13）：把问题重复一次，再没有就进入下一题。不调模型。
        ex.answer, ex.assessment, ex.answered_at = "", "silent", now
        if not asked_again:
            _add_exchange(rt, "repeat", ex.question, "申请人没有应答，把问题重复一次")
            return _decide(rt, turn, "ask", ex.question)
        return _advance(rt, turn, by_model=False)

    state.messages.append(ChatMessage(role="applicant", text=utterance, at=now))
    # 先拼请求（这句话还没写进状态，它单独放在 <applicant_utterance> 里），再记下回答
    request = build_judge_request(rt, utterance)
    ex.answer, ex.answered_at = utterance, now
    early_text: str | None = None

    def on_head(assessment: str, reply: str) -> None:
        # 面试官要说的话只取决于 assessment 和 reply：在一份副本上先走一遍，把要说的话先交出去。
        # 结束语里带着模拟结论（要等 verdict），所以要结束时不提前。
        nonlocal early_text
        if early is None:
            return
        preview = _apply_judgement(_trial(rt), _Turn("preview"), assessment, reply, "", None)
        if preview.action == "end":
            return
        early_text = preview.text
        _hand_over(early, preview.text)

    if ahead is not None:
        # 答得清楚（或兜底）时要问的下一题，判断回来之前就能知道
        following = _advance(_trial(rt), _Turn("preview"), by_model=False)
        if following.action != "end":
            _hand_over(ahead, following.text)

    head, judgement = await turn.stream_judgement(
        db, request, get_interview_settings().DECIDE_TIMEOUT_SECONDS, on_head
    )
    if judgement is not None:
        return _apply_judgement(
            rt, turn, judgement.assessment, judgement.reply, judgement.reason, judgement.verdict
        )
    if early_text is not None and head is not None:
        # 要说的话已经交出去了（可能已经在播）：不收回。按已经拿到的判断记下，模拟结论沿用之前的
        return _apply_judgement(rt, turn, head[0], head[1], "", None)
    # 兜底：这句回答没有判断，直接问预备好的下一题
    turn.fallback = True
    return _advance(rt, turn, by_model=False)


def _apply_judgement(
    rt: Runtime,
    turn: _Turn,
    assessment: str,
    reply_text: str,
    reason: str,
    verdict: Verdict | None,
) -> Decision:
    """按模型对这句回答的判断决定面试官下一句。verdict 为 None 表示这次没拿到模拟结论。"""
    state = rt.state
    seg = state.segment
    assert seg is not None
    ex = seg.exchanges[-1]  # 正在判断的这一问（回答已经记上了）
    asked_again = any(e.kind == "repeat" for e in seg.exchanges)
    ex.judged = True
    ex.assessment = assessment  # type: ignore[assignment]
    ex.assessment_note = reason.strip()
    if verdict is not None:
        state.last_model_verdict = verdict
    language = rt.strategy.language
    reply = _usable_reply(reply_text, language)
    lines = _lines(rt)

    if assessment == "not_understood":
        item = rt.strategy.items[state.current]
        if not any(e.kind == "rephrase" for e in seg.exchanges):
            text = reply or item.alt_text or item.text
            _add_exchange(rt, "rephrase", text, "申请人表示没听懂，换一种问法")
            return _decide(rt, turn, "rephrase", text)
    elif assessment == "no_answer":
        if not asked_again:
            text = reply or f"{lines['redirect']}{seg.question}"
            _add_exchange(rt, "repeat", text, ex.assessment_note or "申请人没有回答问题，再问一次")
            return _decide(rt, turn, "ask", text)
    elif assessment in ("vague", "inconsistent", "risky") and _can_follow_up(
        rt, serious=assessment != "vague"
    ):
        text = reply or lines["follow_up"]
        _add_exchange(rt, "follow_up", text, ex.assessment_note or "回答需要进一步说明")
        return _decide(rt, turn, "follow_up", text)
    return _advance(rt, turn, by_model=verdict is not None)


async def _training_turn(db: AsyncSession | None, rt: Runtime, utterance: str) -> Decision:
    state = rt.state
    seg = state.segment
    if seg is None:
        raise conflict("现在不在等申请人回答")
    if not utterance:
        raise AppError(422, "validation_error", "请先输入回答")
    turn = _Turn("answer")
    if state.phase == "reviewing":
        # 点评之后又说了一段：当作重答
        _add_exchange(rt, "retry", seg.question, "申请人重答")
        state.phase = "answering"
    ex = state.open_exchange
    if ex is None:
        raise conflict("现在不在等申请人回答")
    now = utcnow()
    state.messages.append(ChatMessage(role="applicant", text=utterance, at=now))
    request = build_coach_request(rt, utterance)
    output = await turn.call(db, request, get_interview_settings().COACH_TIMEOUT_SECONDS)

    if output is not None:
        assert isinstance(output, CoachOutput)
        text = output.text.strip()
        if output.reply_type == "hint" and text:
            ex.hints.append(text)
            return _decide(rt, turn, "hint", text, speaker="coach")
        if output.reply_type == "rephrase" and text:
            ex.answer, ex.answered_at, ex.assessment = utterance, now, "not_understood"
            _add_exchange(rt, "rephrase", text, "申请人表示没听懂，换一种问法")
            return _decide(rt, turn, "rephrase", text)
    ex.answer, ex.answered_at = utterance, now
    ex.judged = output is not None
    ex.feedback = (output.text.strip() if output is not None else "") or COACH_FAILED
    if ex.feedback == COACH_FAILED:
        turn.fallback = True
    state.phase = "reviewing"
    return _decide(rt, turn, "feedback", ex.feedback, speaker="coach")


def on_partial(rt: Runtime, partial_text: str, elapsed_seconds: float) -> Decision | None:
    """申请人还在说：要不要打断。返回 None 表示不打断。

    只在仿真模式打断。纯规则（说了多久、说了多少字），不调模型，所以可以放心地频繁调用。
    打断时把已经说出的部分记为这道题的回答，面试官说"谢谢。"并直接进入下一题。
    """
    state = rt.state
    if not _is_simulation(rt) or state.status != "in_progress":
        return None
    ex = state.open_exchange
    if ex is None:
        return None
    settings = get_interview_settings()
    limit = (
        settings.INTERRUPT_AFTER_CHARS_ZH
        if rt.strategy.language == "zh"
        else settings.INTERRUPT_AFTER_WORDS_EN
    )
    partial_text = partial_text.strip()
    too_long = (
        elapsed_seconds >= settings.INTERRUPT_AFTER_SECONDS or speech_length(partial_text) >= limit
    )
    if not too_long:
        return None
    turn = _Turn("partial")
    now = utcnow()
    state.messages.append(ChatMessage(role="applicant", text=partial_text, at=now))
    ex.answer, ex.answered_at = partial_text, now
    ex.interrupted, ex.assessment = True, "overlong"
    return _advance(rt, turn, by_model=False, prefix=_lines(rt)["thanks"], action="interrupt")


async def on_command(db: AsyncSession | None, rt: Runtime, name: str) -> Decision:
    """申请人点了按钮：hint 提示、retry 重答、next 下一题（这三个只在训练模式），end 提前结束。"""
    state = rt.state
    _require_running(state)
    turn = _Turn(f"command:{name}")
    lines = _lines(rt)
    if name == "end":
        state.finished_at = utcnow()
        if _is_simulation(rt):
            state.status = "aborted"
            return _decide(rt, turn, "end", lines["aborted"])
        state.status = "finished"
        return _decide(rt, turn, "end", lines["training_stopped"])

    if _is_simulation(rt):
        raise conflict("仿真模式下没有提示、重答和跳题")
    seg = state.segment
    assert seg is not None
    if name == "next":
        return _advance(rt, turn, by_model=False)
    if name == "retry":
        if state.phase == "reviewing":
            _add_exchange(rt, "retry", seg.question, "申请人重答")
            state.phase = "answering"
        return _decide(rt, turn, "ask", seg.question)
    if name == "hint":
        if state.phase == "reviewing":
            _add_exchange(rt, "retry", seg.question, "申请人重答")
            state.phase = "answering"
        ex = state.open_exchange
        assert ex is not None
        output = await turn.call(
            db, build_coach_request(rt, None), get_interview_settings().COACH_TIMEOUT_SECONDS
        )
        text = output.text.strip() if isinstance(output, CoachOutput) else ""
        if not text:
            turn.fallback = True
            return _decide(rt, turn, "hint", HINT_FAILED, speaker="coach")
        ex.hints.append(text)
        return _decide(rt, turn, "hint", text, speaker="coach")
    raise AppError(422, "validation_error", f"不认识的操作：{name}")
