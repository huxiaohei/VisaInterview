"""仿真模式的逐句判断改成流式：assessment 和 reply 一出来就把要说的话交出去（early），
verdict 和 reason 到齐后再落库。解析不了、不合规、超时都走原来的兜底。"""

import asyncio

import pytest
from sqlalchemy import select

from app.core.models import LLMCall
from app.interview import service
from app.interview.config import get_interview_settings
from app.interview.controller import judgement_head
from app.llm.providers import FakeStream, ProviderResult
from tests.interview.helpers import (
    PASSPORT_NO,
    add_fact_sheet,
    judgement,
    judgement_stream,
    new_session,
)


@pytest.fixture
async def session(db, make_case, fake_provider):
    case = await make_case(applicant_name="赵一宁")
    await add_fact_sheet(db, case)
    s = await new_session(db, case)
    fake_provider.calls.clear()
    return s


@pytest.fixture
def isettings(monkeypatch):
    def change(**kw):
        for key, value in kw.items():
            monkeypatch.setattr(get_interview_settings(), key, value)

    return change


async def _state(db, session):
    return service.session_state(await service.get_state_row(db, session.id))


# ---------- 解析 ----------


def test_judgement_head_needs_both_fields_complete():
    assert judgement_head('{"assessment": "vague", "reply": "具体') is None
    assert judgement_head('{"assessment": "vag') is None
    assert judgement_head('{"assessment": "vague", "reply": "具体做什么？", "ver') == (
        "vague",
        "具体做什么？",
    )
    # 转义字符照常解开；代码块包着也认
    assert judgement_head('```json\n{"assessment":"risky","reply":"你说\\"工作\\"？"') == (
        "risky",
        '你说"工作"？',
    )


def test_judgement_head_rejects_unknown_assessment():
    assert judgement_head('{"assessment": "great", "reply": "好"') is None


# ---------- 请求 ----------


async def test_judge_request_streams_without_structured_output(db, session, fake_provider):
    await service.decide(db, session.id, "去开会。")
    (call,) = fake_provider.calls
    assert call["stream"] is True and call["json_schema"] is None  # 不用结构化输出
    system = call["system"]
    # 提示词里规定了输出格式和字段顺序
    order = [system.index(f'"{k}"') for k in ("assessment", "reply", "verdict", "reason")]
    assert order == sorted(order)


async def test_judge_request_keeps_documents_redacted(db, session, fake_provider):
    fake_provider.queue(judgement_stream("vague", "请再说一下你的护照号 [[passport_no]]？"))
    d = await service.decide(db, session.id, f"我护照号是 {PASSPORT_NO}。")
    assert PASSPORT_NO not in repr(fake_provider.calls[0])
    assert d.text == f"请再说一下你的护照号 {PASSPORT_NO}？"


# ---------- 先说出口 ----------


async def test_follow_up_is_given_early_before_verdict_arrives(db, session, fake_provider):
    fake_provider.queue(
        judgement_stream("vague", "具体做什么？", "太笼统", "further_review", pause=0.3)
    )
    early: list[tuple[str, float]] = []
    loop = asyncio.get_running_loop()
    t0 = loop.time()
    d = await service.decide(
        db, session.id, "去出差。", early=lambda text: early.append((text, loop.time() - t0))
    )
    end = loop.time() - t0
    assert [t for t, _ in early] == ["具体做什么？"] and d.text == "具体做什么？"
    assert early[0][1] < end - 0.25  # 没等 verdict 和 reason
    assert d.action == "follow_up" and d.fallback is False
    state = await _state(db, session)
    ex = state.segments[0].exchanges[0]
    assert ex.assessment == "vague" and ex.assessment_note == "太笼统" and ex.judged
    assert state.segments[0].exchanges[1].reason == "太笼统"
    assert state.last_model_verdict == "further_review"
    assert state.decisions[-1].llm_call_id is not None


async def test_clear_answer_gives_next_question_early(db, session, fake_provider):
    strategy = service.session_strategy(session)
    fake_provider.queue(judgement_stream("clear", "", "", "pass"))
    early: list[str] = []
    d = await service.decide(db, session.id, "去和合作方开会。", early=early.append)
    assert early == [strategy.items[1].text] == [d.text] and d.action == "next"


async def test_no_early_text_when_the_session_ends(db, make_case, fake_provider):
    """结束语里带结论，要等 verdict：不提前。"""
    case = await make_case()
    await add_fact_sheet(db, case)
    s = await new_session(db, case)
    early: list[str] = []
    d = None
    for _ in range(12):
        fake_provider.queue(judgement_stream("clear", "", "", "pass"))
        d = await service.decide(db, s.id, "是的。", early=early.append)
        if d.action == "end":
            break
        assert early[-1] == d.text
    assert d is not None and d.action == "end" and d.verdict == "pass"
    assert d.text not in early


async def test_early_callback_error_does_not_break_the_decision(db, session, fake_provider):
    fake_provider.queue(judgement_stream("vague", "具体做什么？", "", "further_review"))

    def boom(text):
        raise RuntimeError("语音通道出错")

    d = await service.decide(db, session.id, "去出差。", early=boom)
    assert d.text == "具体做什么？" and d.fallback is False


# ---------- 出错：兜底 ----------


async def test_unparsable_output_falls_back(db, session, fake_provider):
    strategy = service.session_strategy(session)
    fake_provider.queue(ProviderResult(text="我觉得他答得不错。", input_tokens=1, output_tokens=1))
    early: list[str] = []
    d = await service.decide(db, session.id, "去开会。", early=early.append)
    assert d.fallback is True and d.action == "next" and d.text == strategy.items[1].text
    assert early == []
    state = await _state(db, session)
    assert state.segments[0].exchanges[0].judged is False
    assert "输出" in state.decisions[-1].error


async def test_unknown_assessment_falls_back(db, session, fake_provider):
    fake_provider.queue(judgement_stream("great", "好", "", "pass"))
    early: list[str] = []
    d = await service.decide(db, session.id, "去开会。", early=early.append)
    assert d.fallback is True and early == []


async def test_timeout_before_reply_falls_back_without_early(db, session, fake_provider, isettings):
    isettings(DECIDE_TIMEOUT_SECONDS=0.2)
    fake_provider.queue(FakeStream(['{"assessment": "vague", "re', 1.0, 'ply": "x"}']))
    early: list[str] = []
    d = await service.decide(db, session.id, "去开会。", early=early.append)
    assert d.fallback is True and d.action == "next" and early == []
    rows = (await db.scalars(select(LLMCall).where(LLMCall.purpose == "interview.decide"))).all()
    assert len(rows) == 1 and not rows[0].ok and "0.2" in rows[0].error


async def test_failure_after_early_text_keeps_what_was_said(db, session, fake_provider, isettings):
    """已经交出去要说的话不收回：按已拿到的判断落库，结论沿用之前的，记下错误。"""
    isettings(DECIDE_TIMEOUT_SECONDS=0.3)
    fake_provider.queue(judgement_stream("vague", "具体做什么？", "", "", pause=1.0))
    early: list[str] = []
    d = await service.decide(db, session.id, "去出差。", early=early.append)
    assert early == ["具体做什么？"] == [d.text]
    assert d.action == "follow_up" and d.fallback is False
    state = await _state(db, session)
    ex = state.segments[0].exchanges[0]
    assert ex.assessment == "vague" and ex.judged and ex.assessment_note == ""
    assert state.last_model_verdict is None
    assert "0.3" in state.decisions[-1].error


async def test_bad_tail_after_early_text_keeps_what_was_said(db, session, fake_provider):
    fake_provider.queue(
        judgement_stream("vague", "具体做什么？", tail='"verdict": "maybe", "reason": ""}')
    )
    early: list[str] = []
    d = await service.decide(db, session.id, "去出差。", early=early.append)
    assert early == [d.text] and d.action == "follow_up"
    state = await _state(db, session)
    assert state.last_model_verdict is None and state.decisions[-1].error


async def test_whole_output_at_once_still_works(db, session, fake_provider):
    """模型一次给出整段（或测试里预置整段）也照常工作。"""
    fake_provider.queue(judgement("risky", "你去那边做什么工作？", "说成去工作", "fail"))
    d = await service.decide(db, session.id, "我去那边上班。")
    assert d.action == "follow_up" and d.text == "你去那边做什么工作？"
    assert (await _state(db, session)).last_model_verdict == "fail"


# ---------- 预备好的下一题（判断还没回来就先交出去，语音通道可以提前合成） ----------


async def test_next_question_is_given_ahead_before_the_model_answers(db, session, fake_provider):
    strategy = service.session_strategy(session)
    fake_provider.queue(judgement_stream("vague", "具体做什么？", "", "further_review", pause=0.3))
    events: list[tuple[str, str]] = []
    d = await service.decide(
        db,
        session.id,
        "去出差。",
        early=lambda t: events.append(("early", t)),
        ahead=lambda t: events.append(("ahead", t)),
    )
    # 先交出预备好的下一题，再交出模型定的话；这次是追问，下一题没用上
    assert events == [("ahead", strategy.items[1].text), ("early", "具体做什么？")]
    assert d.action == "follow_up"
    # 只是预告：状态里没有因此多出一题、也没有略过题
    state = await _state(db, session)
    assert len(state.segments) == 1 and state.skipped == []


async def test_ahead_matches_the_next_question_on_clear_and_on_fallback(db, session, fake_provider):
    fake_provider.queue(judgement_stream("clear", "", "", "pass"))
    ahead: list[str] = []
    d = await service.decide(db, session.id, "去开会。", ahead=ahead.append)
    assert ahead == [d.text] and d.action == "next"
    fake_provider.queue(ProviderResult(text="看不懂", input_tokens=1, output_tokens=1))
    d = await service.decide(db, session.id, "合作方。", ahead=ahead.append)
    assert d.fallback is True and ahead[-1] == d.text


async def test_nothing_ahead_when_the_next_step_is_the_end(db, make_case, fake_provider):
    case = await make_case()
    await add_fact_sheet(db, case)
    s = await new_session(db, case)
    ahead: list[str] = []
    for _ in range(12):
        fake_provider.queue(judgement_stream("clear", "", "", "pass"))
        before = len(ahead)
        d = await service.decide(db, s.id, "是的。", ahead=ahead.append)
        if d.action == "end":
            assert len(ahead) == before  # 结束语不预告
            break
        assert ahead[-1] == d.text


async def test_ahead_callback_error_does_not_break_the_decision(db, session, fake_provider):
    def boom(text):
        raise RuntimeError("语音通道出错")

    fake_provider.queue(judgement_stream("clear", "", "", "pass"))
    d = await service.decide(db, session.id, "去开会。", ahead=boom)
    assert d.action == "next" and d.fallback is False
