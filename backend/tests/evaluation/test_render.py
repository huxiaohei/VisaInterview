"""成文：问答原文的插入、报告开头、结构化结论的整理。不调模型。"""

from datetime import UTC, datetime
from uuid import uuid4

from app.evaluation.render import (
    NO_COMMENT,
    RECITE_NOTE,
    compose_report,
    insert_transcripts,
    normalize_summary,
)
from app.evaluation.schemas import NO_COMPANY_NOTE, EvaluationOutput, EvaluationSummary
from app.interview.schemas import Exchange, Segment, Transcript
from tests.evaluation.helpers import dims


def a_transcript(**kw) -> Transcript:
    segments = [
        Segment(
            question_id="Q1",
            index=1,
            category="purpose",
            source="bank",
            question="What is the purpose of your trip?",
            exchanges=[
                Exchange(kind="main", question="What is the purpose of your trip?", answer="Biz."),
                Exchange(
                    kind="follow_up",
                    question="What exactly will you do?",
                    answer="Meet *Northgate* <b>team</b>\n# not a heading",
                    interrupted=True,
                ),
            ],
        ),
        Segment(
            question_id="Q2",
            index=2,
            category="itinerary",
            source="bank",
            question="How long will you stay?",
            exchanges=[
                Exchange(kind="main", question="How long will you stay?", answer=""),
                Exchange(kind="repeat", question="How long will you stay?", answer=None),
            ],
        ),
    ]
    fields = {
        "session_id": uuid4(),
        "case_id": uuid4(),
        "mode": "simulation",
        "language": "en",
        "status": "finished",
        "based_on_ds160": True,
        "fact_sheet_id": uuid4(),
        "fact_sheet_version": 3,
        "started_at": datetime(2026, 12, 8, 2, 0, 0, tzinfo=UTC),
        "finished_at": datetime(2026, 12, 8, 2, 4, 12, tzinfo=UTC),
        "segments": segments,
        **kw,
    }
    return Transcript(**fields)


def test_transcript_goes_under_each_question_heading():
    body = (
        "## 四、逐题点评\n\n#### 第1题：出行目的\n\n- **点评**：太笼统。\n\n"
        "### 第 2 题\n\n- **点评**：没有回答。\n\n### 第 9 题\n\n多出来的。\n\n"
        "## 五、下一步建议\n\n第 1 题要多练。"
    )
    text = insert_transcripts(body, a_transcript())
    assert text.startswith(f"## 四、逐题点评\n\n{RECITE_NOTE}\n\n### 第 1 题（出行目的）\n\n")
    q1, q2 = text.index("### 第 1 题"), text.index("### 第 2 题（行程）")
    first = text[q1:q2]
    assert "> **面试官**：What is the purpose of your trip?\n>\n> **你**：Biz." in first
    assert "> **面试官**（追问）：What exactly will you do?" in first
    # 回答里的 Markdown 符号不起作用，换行并成一行，不会冒出标题或标签
    assert r"Meet \*Northgate\* \<b\>team\</b\> \# not a heading（回答过长，被打断）" in first
    assert first.rstrip().endswith("- **点评**：太笼统。")
    second = text[q2:]
    assert "> **你**：（没有应答）" in second and "（再问一次）" in second
    assert "> **你**：（面试在这里结束，没有回答）" in second
    # 转写里没有的题号原样保留；正文里提到"第 1 题"的句子不受影响
    assert "### 第 9 题\n\n多出来的。" in text and text.endswith("第 1 题要多练。")


def test_questions_the_model_left_out_still_get_their_transcript():
    body = "## 四、逐题点评\n\n### 第 2 题\n\n- **点评**：没有回答。\n\n## 五、下一步建议\n\n多练。"
    text = insert_transcripts(body, a_transcript())
    q2, q1, tail = (text.index(s) for s in ("### 第 2 题", "### 第 1 题", "## 五、下一步建议"))
    assert q2 < q1 < tail and NO_COMMENT in text[q1:tail]

    # 模型完全没按结构写：问答和提醒都补在最后
    text = insert_transcripts("写得很乱的一段话。", a_transcript())
    assert text.startswith("写得很乱的一段话。\n\n### 第 1 题")
    assert text.count("> **你**：") == 4 and text.endswith(RECITE_NOTE)


def test_header_states_basis_and_session(freeze_time):
    freeze_time.now = datetime(2026, 12, 8, 2, 30, tzinfo=UTC)
    md = compose_report("陈明远", 2, a_transcript(), "## 一、总体结论：准备充分")
    assert md.startswith("# 模拟面签评估报告\n\n> **仅供参考**。本报告由 AI ")
    assert "- 个案：陈明远\n" in md
    assert "- 场次：仿真模式 · 英文 · 4 分 12 秒 · 2 题（连同追问共 4 问）\n" in md
    assert "- 依据：事实底稿第 3 版，基于 DS-160\n" in md
    assert "- 第 2 次生成，生成于 2026-12-08 10:30（北京时间）\n\n## 一、总体结论" in md
    md = compose_report("陈明远", 1, a_transcript(based_on_ds160=False, started_at=None), "x")
    assert "事实底稿第 3 版，**未基于 DS-160**（" in md and "仿真模式 · 英文 · 2 题" in md


def test_normalize_summary():
    raw = EvaluationSummary(
        conclusion="acceptable",
        # 模型给的顺序乱、少一维、公司口径自己评了分
        dimensions=[d for d in reversed(dims(company_line="good")) if d["key"] != "return_ties"],
        inconsistency_count=-1,
        risky_statement_count=2,
        practice_categories=["itinerary", "purpose", "itinerary"],
    )
    zh = normalize_summary(raw, language="zh", company_evaluated=False)
    assert [d.key for d in zh.dimensions] == [
        "fact_consistency",
        "purpose_clarity",
        "return_ties",
        "relevance_brevity",
        "risky_statements",
        "company_line",
    ]
    by_key = {d.key: d for d in zh.dimensions}
    assert (by_key["company_line"].rating, by_key["company_line"].note) == (
        "not_evaluated",
        NO_COMPANY_NOTE,
    )
    assert by_key["return_ties"].rating == "not_evaluated"  # 模型漏了的维度
    assert (zh.inconsistency_count, zh.risky_statement_count) == (0, 2)
    assert zh.practice_categories == ["itinerary", "purpose"]

    en = normalize_summary(raw, language="en", company_evaluated=True)
    assert [d.key for d in en.dimensions][-2:] == ["company_line", "language"]
    assert {d.key: d.rating for d in en.dimensions}["company_line"] == "good"


def test_summary_fields_all_required():
    """结构化结论里的字段都得是必填：有默认值的字段，真实模型会当成可选而省掉
    （实测时"说明"和"建议练习的类别"因此一直是空的）。"""
    schema = EvaluationOutput.model_json_schema()
    defs = schema["$defs"]
    assert set(defs["EvaluationSummary"]["required"]) == set(
        defs["EvaluationSummary"]["properties"]
    )
    assert set(defs["DimensionRating"]["required"]) == set(defs["DimensionRating"]["properties"])
