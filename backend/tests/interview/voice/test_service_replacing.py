"""service.check_interrupt_replacing_last：续说期间（前半句已经决定过）问要不要打断。"""

import pytest

from app.core.enums import InterviewMode
from app.interview import service
from app.interview.config import get_interview_settings
from tests.interview.helpers import add_fact_sheet, judgement, new_session

LONG = "我们公司成立于二零一五年，最早是做端游的，后来转做手游，现在有三百多人"


@pytest.fixture
async def session(db, make_case, fake_provider):
    case = await make_case(applicant_name="赵一宁")
    await add_fact_sheet(db, case)
    s = await new_session(db, case, mode=InterviewMode.simulation)
    fake_provider.calls.clear()
    return s


@pytest.fixture
def isettings(monkeypatch):
    def change(**kw):
        for key, value in kw.items():
            monkeypatch.setattr(get_interview_settings(), key, value)

    return change


async def test_interrupt_replaces_the_decision_on_the_first_half(
    db, session, fake_provider, isettings
):
    isettings(INTERRUPT_AFTER_CHARS_ZH=20, INTERRUPT_AFTER_SECONDS=30.0)
    fake_provider.queue(judgement("vague", "具体做什么？", "太笼统"))
    first = await service.decide(db, session.id, "我们公司成立于二零一五年，")
    assert first.action == "follow_up"
    # 没到上限：什么都不改，前半句的决定还在
    assert await service.check_interrupt_replacing_last(db, session.id, "我们公司", 3.0) is None
    seg = (await service.get_transcript(db, session.id)).segments[0]
    assert [e.question for e in seg.exchanges][1] == "具体做什么？"

    d = await service.check_interrupt_replacing_last(db, session.id, LONG, 8.0)
    assert d is not None and d.action == "interrupt" and d.question_id == "Q2"
    seg = (await service.get_transcript(db, session.id)).segments[0]
    # 前半句的决定（追问）作废，整段话记成被打断的回答
    assert [(e.kind, e.answer, e.interrupted) for e in seg.exchanges] == [("main", LONG, True)]
    assert len(fake_provider.calls) == 1  # 打断本身不调模型
    # 作废过了，不能再作废一次
    with pytest.raises(Exception, match="没有可以作废的上一轮"):
        await service.decide(db, session.id, LONG + "后来", replace_last=True)


async def test_nothing_to_replace(db, session):
    assert await service.check_interrupt_replacing_last(db, session.id, LONG, 40.0) is None
