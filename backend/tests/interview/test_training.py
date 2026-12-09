"""训练模式的控制层：逐题点评、提示、重答、下一题。用假模型。"""

import pytest

from app.core.enums import InterviewMode
from app.core.errors import AppError
from app.interview import service
from app.interview.controller import COACH_FAILED, HINT_FAILED
from app.interview.prompts import HINT_REQUEST
from tests.interview.helpers import add_fact_sheet, coach, new_session, user_text


@pytest.fixture
async def session(db, make_case, fake_provider):
    """一场已经开始的中文训练，只选了"费用"和"工作"两类。"""
    case = await make_case()
    await add_fact_sheet(db, case)
    s = await new_session(db, case, mode=InterviewMode.training, categories=["expense", "work"])
    fake_provider.calls.clear()
    return s


async def test_feedback_retry_hint_next(db, session, fake_provider):
    strategy = service.session_strategy(session)
    assert {i.category for i in strategy.items} == {"expense", "work"}
    first = strategy.items[0].text

    fake_provider.queue(coach("feedback", "你说的是“朋友出”，底稿上是公司承担。请以真实情况为准。"))
    d = await service.decide(db, session.id, "朋友出钱。")
    assert d.action == "feedback" and d.speaker == "coach" and d.awaiting == "review"
    assert d.text.startswith("你说的是“朋友出”") and d.question_id == "Q1"
    call = fake_provider.calls[0]
    assert "<applicant_utterance>\n朋友出钱。\n</applicant_utterance>" in user_text(call)
    assert "<earlier_questions>" not in user_text(call)
    assert "不给可以照着背的标准答案" in call["system"] and "不得出现" in call["system"]

    # 点"重答"：面试官把这道题再问一次
    d = await service.command(db, session.id, "retry")
    assert d.action == "ask" and d.text == first and d.awaiting == "answer"
    # 点"提示"
    fake_provider.queue(coach("hint", "这道题问谁付钱。回答里要有：费用承担方。"))
    d = await service.command(db, session.id, "hint")
    assert d.action == "hint" and d.speaker == "coach" and d.awaiting == "answer"
    assert HINT_REQUEST in user_text(fake_provider.calls[-1])
    fake_provider.queue(coach("feedback", "这次答到了点上。"))
    d = await service.decide(db, session.id, "公司承担全部费用。")
    assert d.action == "feedback"
    # 点评之后不点按钮、直接再说一遍，也算重答
    fake_provider.queue(coach("feedback", "更简洁了。"))
    d = await service.decide(db, session.id, "公司出。")
    assert d.action == "feedback" and d.awaiting == "review"

    d = await service.command(db, session.id, "next")
    assert d.action == "next" and d.question_id == "Q2" and d.text == strategy.items[1].text

    seg = (await service.get_transcript(db, session.id)).segments[0]
    assert [(e.kind, e.answer) for e in seg.exchanges] == [
        ("main", "朋友出钱。"),
        ("retry", "公司承担全部费用。"),
        ("retry", "公司出。"),
    ]
    assert seg.exchanges[0].feedback.startswith("你说的是“朋友出”")
    assert seg.exchanges[1].hints == ["这道题问谁付钱。回答里要有：费用承担方。"]
    assert seg.exchanges[2].feedback == "更简洁了。"


async def test_spoken_hint_request_and_not_understood(db, session, fake_provider):
    fake_provider.queue(coach("hint", "提示内容"))
    d = await service.decide(db, session.id, "能给个提示吗？")
    assert d.action == "hint" and d.awaiting == "answer"
    fake_provider.queue(coach("rephrase", "机票和住宿的钱是谁出？"))
    d = await service.decide(db, session.id, "没听懂。")
    assert d.action == "rephrase" and d.speaker == "interviewer" and d.awaiting == "answer"
    seg = (await service.get_transcript(db, session.id)).segments[0]
    assert [(e.kind, e.answer) for e in seg.exchanges] == [("main", "没听懂。"), ("rephrase", None)]
    assert seg.exchanges[0].hints == ["提示内容"]


async def test_coach_failure_does_not_block(db, session, fake_provider):
    fake_provider.queue(RuntimeError("boom"), RuntimeError("boom"))
    d = await service.decide(db, session.id, "公司出。")
    assert d.action == "feedback" and d.fallback is True and d.text == COACH_FAILED
    assert d.awaiting == "review"
    fake_provider.queue(RuntimeError("boom"), RuntimeError("boom"))
    d = await service.command(db, session.id, "hint")
    assert d.action == "hint" and d.fallback is True and d.text == HINT_FAILED
    with pytest.raises(AppError, match="请先输入回答"):
        await service.decide(db, session.id, "  ")


async def test_training_ends_without_verdict(db, session, fake_provider):
    n = len(service.session_strategy(session).items)
    for _ in range(n - 1):
        d = await service.command(db, session.id, "next")  # 可以不答直接跳
        assert d.action == "next"
    d = await service.command(db, session.id, "next")
    assert d.action == "end" and d.verdict is None and d.session_status == "finished"
    assert d.text == "这次选的题都练完了，练习结束。" and d.awaiting is None
    transcript = await service.get_transcript(db, session.id)
    assert transcript.verdict is None and len(transcript.segments) == n
    assert transcript.segments[0].exchanges[0].answer is None
    # 训练模式不打断
    assert await service.check_interrupt(db, session.id, "长" * 500, 99.0) is None


async def test_training_can_be_stopped_early(db, session):
    d = await service.command(db, session.id, "end")
    assert d.action == "end" and d.session_status == "finished" and d.text == "练习已结束。"
