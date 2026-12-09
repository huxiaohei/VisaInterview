"""面试策略的生成：题单怎么来、追问点有没有覆盖、公司口径和 DS-160 的处理、模型没成时的兜底。"""

from app.core.domain_models import CompanyEntry
from app.core.enums import AdviceKind, FactBasis, InterviewMode, RiskLevel
from app.interview import service
from app.interview.prompts import NO_COMPANY
from app.interview.schemas import PREPARING, READY, PlanItem
from app.interview.strategy import drop_rank
from app.precheck.models import DONE, PrecheckReport
from tests.helpers import count_jobs
from tests.interview.helpers import (
    PASSPORT_NO,
    add_fact_sheet,
    new_session,
    planned,
    reply,
    user_text,
)


async def add_precheck(db, case) -> PrecheckReport:
    issues = [
        {
            "title": "缺少签证照片",
            "level": RiskLevel.high,
            "category": "completeness",
            "advice_kind": AdviceKind.fix_material,
            "summary": "没有签证照片。",
        },
        {
            "title": "入职时间较短",
            "level": RiskLevel.medium,
            "category": "risk_profile",
            "advice_kind": AdviceKind.prepare_explanation,
            "summary": "2026-08-17 入职。",
        },
        {
            "title": "有美签拒签史",
            "level": RiskLevel.high,
            "category": "risk_profile",
            "advice_kind": AdviceKind.prepare_explanation,
            "summary": "2024 年 6 月被拒。",
        },
    ]
    report = PrecheckReport(case_id=case.id, version=1, status=DONE, issues=issues)
    db.add(report)
    await db.flush()
    return report


async def test_create_session_needs_case_and_fact_sheet(db, make_case, client):
    body = {
        "case_id": "00000000-0000-0000-0000-000000000001",
        "mode": "simulation",
        "language": "zh",
    }
    r = await client.post("/api/interview/sessions", json=body)
    assert r.status_code == 404
    case = await make_case()
    r = await client.post("/api/interview/sessions", json={**body, "case_id": str(case.id)})
    assert r.status_code == 409 and "事实底稿" in r.json()["message"]
    r = await client.post(
        "/api/interview/sessions",
        json={**body, "case_id": str(case.id), "language": "fr"},
    )
    assert r.status_code == 422


async def test_strategy_from_model_covers_points_and_uses_bank_wording(
    db, make_case, fake_provider
):
    case = await make_case(is_first_time=False, purposes=["partner_visit"])
    await add_fact_sheet(db, case)
    report = await add_precheck(db, case)
    fake_provider.queue(
        reply(
            {
                "questions": [
                    planned(
                        "followup_point",
                        category="travel_history",
                        text="你上次申请美国签证是什么时候，结果怎样？",
                        alt_text="你以前被美国拒签过吗？",
                        checkpoints="是否如实说明 2024 年的拒签",
                        expected="2024 年 6 月申请美国 B1/B2 被拒",
                        point_ids=["P1", "P9"],
                    ),
                    # 题库题：模型写的问法不算数，用题库原文
                    planned("bank", "purpose-01", "purpose", text="模型自己改写的问法"),
                    planned("bank", "no-such-id", "work"),  # 题库里没有的编号：丢掉
                    planned("company", category="work", text="请按公司口径介绍一下公司。"),
                    planned("fact_sheet", category="itinerary", text="你一共在美国待几天？"),
                ]
            }
        )
    )
    session = await new_session(db, case, started=False)
    assert session.status == READY
    strategy = service.session_strategy(session)
    assert strategy.generated_by == "model" and strategy.llm_call_id is not None
    assert strategy.precheck_report_id == report.id
    # 追问点只取"准备解释"的，按等级排：P1 拒签史、P2 入职时间短
    assert [p.title for p in strategy.followup_points] == ["有美签拒签史", "入职时间较短"]
    assert strategy.uncovered_point_ids == ["P2"]
    by_source = {i.source: i for i in strategy.items}
    assert by_source["followup_point"].point_ids == ["P1"]  # 不存在的 P9 去掉了
    assert "company" not in by_source  # 没有公司口径就不出公司口径题
    purpose = next(i for i in strategy.items if i.bank_id == "purpose-01")
    assert purpose.text == "你这次去美国做什么？" and purpose.alt_text and purpose.checkpoints
    # 题数补到 6–7 道；必问题所在的类别都有题；顺序按类别
    assert 6 <= len(strategy.items) <= 8
    assert {"purpose", "itinerary", "expense", "work", "travel_history", "return_ties"} <= {
        i.category for i in strategy.items
    }
    assert [i.id for i in strategy.items] == [f"Q{n}" for n in range(1, len(strategy.items) + 1)]
    assert strategy.items[0].category == "purpose"
    # 没有基于 DS-160 的底稿：记下"未基于 DS-160"；资料库没有公司资料：跳过公司口径
    assert strategy.based_on_ds160 is False and strategy.fact_basis == FactBasis.materials
    assert strategy.company_reference == "skipped_empty"

    call = fake_provider.calls[0]
    text = user_text(call)
    assert "P1（等级：high）有美签拒签史" in text and "停留天数【材料间取值不同】" in text
    assert "“15”（信息采集表）" in text and "是否盖章" not in text
    assert NO_COMPANY in text and "【必问】你这次去美国做什么？" in text
    assert "travel-04" in text and "purpose-04" not in text  # 适用条件：非首签、拜访合作方
    assert "不得出现" in call["system"] and "6 到 8 道" in call["system"]
    # 证件号交给网关脱敏，不出现在发给模型的文字里
    assert PASSPORT_NO not in text and "[[passport_no]]" in text


async def test_placeholder_company_entries_are_not_used(db, make_case, fake_provider):
    case = await make_case()
    await add_fact_sheet(db, case)
    db.add(
        CompanyEntry(
            type="company_intro",
            title="【待填写】公司标准介绍",
            content_zh="【待填写】一句话版",
            content_en="[TO BE FILLED] One-sentence version",
        )
    )
    await db.flush()
    fake_provider.queue(
        reply({"questions": [planned("company", category="work", text="按口径介绍公司")]})
    )
    session = await new_session(db, case, started=False)
    strategy = service.session_strategy(session)
    assert strategy.company_reference == "skipped_placeholder" and strategy.company == []
    assert all(i.source != "company" for i in strategy.items)
    assert NO_COMPANY in user_text(fake_provider.calls[0])


async def test_real_company_entries_and_ds160_basis(db, make_case, fake_provider):
    case = await make_case()
    await add_fact_sheet(db, case, basis=FactBasis.ds160)
    db.add(
        CompanyEntry(
            type="business_statement",
            title="公司是做什么的",
            content_zh="我们是一家手机游戏研发和发行公司。",
            content_en="We develop and publish mobile games.",
        )
    )
    await db.flush()
    fake_provider.queue(
        reply(
            {"questions": [planned("company", category="work", text="What does your company do?")]}
        )
    )
    session = await new_session(db, case, language="en", started=False)
    strategy = service.session_strategy(session)
    assert strategy.based_on_ds160 is True
    assert strategy.company_reference == "used"
    assert strategy.company[0].content == "We develop and publish mobile games."
    assert any(i.source == "company" for i in strategy.items)
    # 其余的题是题库的英文问法
    assert any(i.text == "Who is paying for this trip?" for i in strategy.items)
    assert "We develop and publish mobile games." in user_text(fake_provider.calls[0])


async def test_plan_that_covers_no_followup_point_is_asked_again(db, make_case, fake_provider):
    """实测模型偶尔会交回一份很短、一个追问点都没覆盖的题单：有追问点时再要一次。"""
    case = await make_case()
    await add_fact_sheet(db, case)
    await add_precheck(db, case)
    good = planned(
        "followup_point", category="travel_history", text="你被拒签过吗？", point_ids=["P1"]
    )
    fake_provider.queue(reply({"questions": []}), reply({"questions": [good]}))
    session = await new_session(db, case, started=False)
    strategy = service.session_strategy(session)
    assert len(fake_provider.calls) == 2
    assert strategy.generated_by == "model" and strategy.uncovered_point_ids == ["P2"]

    # 第二次还是一个都没覆盖：就用它（补齐必问题），没覆盖的追问点记在策略上
    fake_provider.calls.clear()
    fake_provider.queue(reply({"questions": []}), reply({"questions": []}))
    session = await new_session(db, case, started=False)
    strategy = service.session_strategy(session)
    assert len(fake_provider.calls) == 2 and strategy.generated_by == "model"
    assert strategy.uncovered_point_ids == ["P1", "P2"] and len(strategy.items) >= 6


def test_drop_rank_keeps_core_questions_tied_to_points_longest():
    levels = {"P1": RiskLevel.medium, "P2": RiskLevel.low, "P3": RiskLevel.high}

    def item(core=False, points=()):
        return PlanItem(
            id="Q", source="bank", category="work", text="q", core=core, point_ids=list(points)
        )

    ranks = [
        drop_rank(item(), levels),  # 可选、没有追问点：最先略过
        drop_rank(item(points=["P2"]), levels),  # 只对应低等级追问点
        drop_rank(item(core=True), levels),  # 通用的必问题
        drop_rank(item(points=["P1"]), levels),  # 对应中等级追问点的针对性题
        drop_rank(item(core=True, points=["P1", "P2"]), levels),  # 必问题又对应追问点
        drop_rank(item(points=["P3"]), levels),  # 对应高等级追问点：最后才略过
    ]
    assert ranks == sorted(ranks) and len(set(ranks)) == len(ranks)


async def test_model_failure_falls_back_to_bank_only_plan(db, make_case, fake_provider):
    case = await make_case()
    await add_fact_sheet(db, case)
    await add_precheck(db, case)
    fake_provider.queue(TimeoutError("slow"), TimeoutError("slow"))
    session = await new_session(db, case, started=False)
    assert session.status == READY  # 面试照样能开始
    strategy = service.session_strategy(session)
    assert strategy.generated_by == "fallback"
    assert 6 <= len(strategy.items) <= 8 and all(i.source == "bank" for i in strategy.items)
    assert strategy.uncovered_point_ids == ["P1", "P2"]


async def test_training_plan_respects_chosen_categories(db, make_case, fake_provider):
    case = await make_case()
    await add_fact_sheet(db, case)
    fake_provider.queue(
        reply(
            {
                "questions": [
                    planned("bank", "expense-01", "expense"),
                    planned("bank", "work-01", "work"),  # 没选的类别：题库筛选时就不在里面
                    planned("fact_sheet", category="itinerary", text="你一共待几天？"),
                    planned("followup_point", category="expense", text="费用怎么分担？"),
                ]
            }
        )
    )
    session = await new_session(
        db, case, mode=InterviewMode.training, categories=["expense"], started=False
    )
    strategy = service.session_strategy(session)
    assert strategy.categories == ["expense"]
    assert [i.category for i in strategy.items] == ["expense", "expense"]
    assert "申请人选的类别是：费用" in fake_provider.calls[0]["system"]
    assert "work-01" not in user_text(fake_provider.calls[0])


async def test_training_fallback_and_unknown_category(db, make_case, fake_provider, client):
    case = await make_case()
    await add_fact_sheet(db, case)
    r = await client.post(
        "/api/interview/sessions",
        json={"case_id": str(case.id), "mode": "training", "language": "zh", "categories": ["x"]},
    )
    assert r.status_code == 422
    fake_provider.queue(reply({"questions": []}))
    session = await new_session(
        db, case, mode=InterviewMode.training, categories=["work", "case_followup"], started=False
    )
    strategy = service.session_strategy(session)
    assert strategy.items and {i.category for i in strategy.items} == {"work"}


async def test_prepare_job_is_idempotent_and_marks_failure(db, make_case, fake_provider):
    from app.interview.jobs import JOB_FAILED, mark_failed, prepare

    case = await make_case()
    await add_fact_sheet(db, case)
    session = await service.create_session(db, case.id, InterviewMode.simulation, "zh")
    assert session.status == PREPARING and await count_jobs(db, "interview.prepare") == 1
    payload = {"session_id": str(session.id)}
    await prepare(db, payload)
    await prepare(db, payload)  # 重复执行不再调模型
    assert len(fake_provider.calls) == 1 and session.status == READY
    await mark_failed(db, payload, "x")  # 已经准备好的不会被标成失败
    assert session.status == READY

    other = await service.create_session(db, case.id, InterviewMode.simulation, "zh")
    await mark_failed(db, {"session_id": str(other.id)}, "boom")
    row = await service.get_state_row(db, other.id)
    assert other.status == "failed" and row.error == JOB_FAILED
