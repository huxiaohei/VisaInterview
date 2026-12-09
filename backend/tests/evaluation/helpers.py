"""评估报告测试共用的小工具。人物和公司都是编造的。"""

import json

from app.core.domain_models import InterviewSession
from app.core.enums import InterviewMode
from app.interview import service as interview
from app.llm.providers import ProviderResult
from tests.interview.helpers import PASSPORT_NO, add_fact_sheet, judgement, new_session

VAGUE_ANSWER = "商务考察。"
CLEAR_ANSWER = "去圣马特奥拜访合作方，开五天会。"
WRONG_ANSWER = f"大概两个月吧，护照号 {PASSPORT_NO}"
PLAIN_ANSWER = "按材料上写的如实回答。"

# 模型写的报告正文：只有标题和点评，问答原文由系统插到“### 第 N 题”下面
BODY = """## 一、总体结论：需要重点辅导

有 1 处与事实底稿不符。

## 二、各维度评价

| 维度 | 评价 | 说明 |
|---|---|---|
| 事实一致性 | 需改进 | 有 1 处不一致 |

## 三、需要重点注意

1. **[不一致]** 第 2 题：你说的是“大概两个月”，材料上写的是 15 天。

## 四、逐题点评

### 第 1 题

- **点评**：第一次只说了“商务考察”，太笼统。
- **更好的说法**：去拜访合作方，洽谈联合发行合作。

### 第 2 题

- **点评**：停留时间与材料不符。
- **更好的说法**：按材料上的停留天数回答。

## 五、下一步建议

建议用训练模式练习“行程”类的题。"""


def dims(**ratings) -> list[dict]:
    keys = [
        "fact_consistency",
        "purpose_clarity",
        "return_ties",
        "relevance_brevity",
        "risky_statements",
        "company_line",
        "language",
    ]
    return [{"key": k, "rating": ratings.get(k, "good"), "note": f"{k} 的说明"} for k in keys]


def model_report(body: str = BODY, **summary) -> ProviderResult:
    """假模型交回的评估：报告正文和结构化结论。"""
    data = {
        "report_markdown": body,
        "summary": {
            "conclusion": "needs_coaching",
            "dimensions": dims(fact_consistency="poor"),
            "inconsistency_count": 1,
            "risky_statement_count": 0,
            "practice_categories": ["itinerary"],
            **summary,
        },
    }
    return ProviderResult(
        text=json.dumps(data, ensure_ascii=False), input_tokens=10, output_tokens=10
    )


async def finished_simulation(
    db, make_case, fake_provider, *, language="zh", case=None, **case_fields
) -> InterviewSession:
    """跑完一场仿真：第 1 题先含糊后说清，第 2 题先与底稿不符后更正，其余如实。"""
    if case is None:
        case = await make_case(applicant_name="赵一宁", **case_fields)
        await add_fact_sheet(db, case)
    session = await new_session(db, case, language=language)
    fake_provider.queue(
        judgement("vague", "具体去做什么？", "只说了商务考察", verdict="further_review")
    )
    await interview.decide(db, session.id, VAGUE_ANSWER)
    await interview.decide(db, session.id, CLEAR_ANSWER)
    fake_provider.queue(
        judgement(
            "inconsistent",
            "你的回程是哪一天？",
            "申请人说待两个月，底稿的停留天数是 15 天或 5 天",
            verdict="further_review",
        )
    )
    await interview.decide(db, session.id, WRONG_ANSWER)
    for _ in range(30):
        decision = await interview.decide(db, session.id, PLAIN_ANSWER)
        if decision.action == "end":
            break
    await db.refresh(session)
    assert session.status == "finished"
    fake_provider.calls.clear()
    return session


async def training_session(db, make_case, fake_provider) -> InterviewSession:
    case = await make_case(applicant_name="赵一宁")
    await add_fact_sheet(db, case)
    return await new_session(db, case, mode=InterviewMode.training)


def sent(fake_provider) -> tuple[str, str]:
    """模型收到的系统提示词和用户消息。"""
    call = fake_provider.calls[-1]
    return call["system"], call["messages"][0].parts[0].text
