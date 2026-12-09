"""面签评估报告：发起 → 后台生成 → 查看、下载、重新生成；最近一次结论；提示词里放了什么。"""

from uuid import uuid4

from sqlalchemy import select

from app.core.db import utcnow
from app.core.domain_models import CompanyEntry, FactSheet
from app.core.enums import FactBasis, JobStatus
from app.core.jobs import MAX_ATTEMPTS, run_once
from app.core.models import LLMCall
from app.evaluation import service
from app.evaluation.models import Evaluation
from app.evaluation.schemas import NO_COMPANY_NOTE
from app.interview import service as interview
from app.knowledge.constants import PolicyCategory
from app.knowledge.service import create_policy_entry, verify_policy_entry
from tests.evaluation.helpers import (
    CLEAR_ANSWER,
    VAGUE_ANSWER,
    WRONG_ANSWER,
    finished_simulation,
    model_report,
    sent,
    training_session,
)
from tests.helpers import count_jobs, latest_job
from tests.interview.helpers import FACTS, PASSPORT_NO, add_fact_sheet, new_session


async def start(client, session, **extra):
    return await client.post(
        "/api/evaluation/reports", json={"session_id": str(session.id), **extra}
    )


async def test_only_finished_simulations_get_a_report(client, db, make_case, fake_provider):
    r = await client.post("/api/evaluation/reports", json={"session_id": str(uuid4())})
    assert (r.status_code, r.json()["message"]) == (404, "这场模拟面签不存在")

    training = await training_session(db, make_case, fake_provider)
    r = await start(client, training)
    assert (r.status_code, r.json()["code"]) == (409, "conflict")
    assert "训练模式" in r.json()["message"]
    assert await service.on_interview_finished(db, training.id) is None

    case = await make_case(applicant_name="赵一宁")
    await add_fact_sheet(db, case)
    running = await new_session(db, case)
    r = await start(client, running)
    assert r.status_code == 409 and "还没有结束" in r.json()["message"]
    await interview.command(db, running.id, "end")  # 提前结束：没有结论，不出报告
    r = await start(client, running)
    assert r.status_code == 409 and "提前结束" in r.json()["message"]
    assert await count_jobs(db, "evaluation.run") == 0


async def test_full_flow(client, db, make_case, fake_provider):
    session = await finished_simulation(db, make_case, fake_provider)
    r = await start(client, session)
    assert r.status_code == 200, r.text
    created = r.json()
    assert (created["status"], created["version"], created["markdown"]) == ("pending", 1, "")
    assert created["summary"] is None
    # 再发起一次（页面重复打开）：还是这一份，不会排两个任务
    assert (await start(client, session)).json()["id"] == created["id"]
    assert await count_jobs(db, "evaluation.run") == 1

    fake_provider.queue(model_report())
    assert await run_once() is True
    got = (await client.get(f"/api/evaluation/reports/{created['id']}")).json()
    assert (got["status"], got["error"]) == ("done", None)
    assert got["finished_at"] and got["language"] == "zh" and got["based_on_ds160"] is False

    md = got["markdown"]
    # 开头由代码写：标题、“仅供参考”、个案和场次、是否基于 DS-160
    assert md.startswith("# 模拟面签评估报告\n\n> **仅供参考**。")
    assert "- 个案：赵一宁" in md and "仿真模式 · 中文" in md
    assert "未基于 DS-160" in md
    # 问答原文由代码插到对应的题下面，一字不差
    q1 = md.index("### 第 1 题")
    q2 = md.index("### 第 2 题")
    assert q1 < md.index(VAGUE_ANSWER) < md.index(CLEAR_ANSWER) < q2 < md.index(WRONG_ANSWER)
    assert "你这次去美国做什么？" in md[q1:q2] and "具体去做什么？" in md[q1:q2]
    assert md.index(WRONG_ANSWER) < md.index("停留时间与材料不符")
    # 模型没写到的题也有问答记录
    assert "### 第 3 题" in md
    assert "理解要点，用自己的话说，不要背诵" in md
    assert md.rstrip().endswith("建议用训练模式练习“行程”类的题。")

    # 结构化结论：中文场次没有“语言表达”；资料库没有公司口径，这一维不评
    summary = got["summary"]
    assert summary["conclusion"] == "needs_coaching"
    assert summary["conclusion_label"] == "需要重点辅导"
    assert (summary["inconsistency_count"], summary["risky_statement_count"]) == (1, 0)
    by_key = {d["key"]: d for d in summary["dimensions"]}
    assert "language" not in by_key and len(by_key) == 6
    assert by_key["fact_consistency"]["rating"] == "poor"
    assert by_key["fact_consistency"]["label"] == "事实一致性"
    assert by_key["company_line"] == {
        "key": "company_line",
        "label": "公司口径",
        "rating": "not_evaluated",
        "rating_label": "未评估",
        "note": NO_COMPANY_NOTE,
    }
    assert summary["practice_categories"] == [{"key": "itinerary", "label": "行程"}]

    note = (await client.get("/api/notifications")).json()["items"][0]
    link = f"/cases/{session.case_id}/interview/{session.id}/report"
    assert (note["kind"], note["link"]) == ("evaluation.done", link)
    assert "需要重点辅导" in note["body"]

    # 模型拿到的：转写（问题、回答、当时的判断）、事实底稿、没有公司口径和政策条目的说明
    system, user = sent(fake_provider)
    assert "更好的说法" in system and "不是让人背的标准答案" in system and "仅供参考" not in user
    assert "<transcript>" in user and "你这次去美国做什么？" in user
    assert f"申请人：{VAGUE_ANSWER}" in user and "当时的判断：含糊（只说了商务考察）" in user
    assert "原因：申请人说待两个月，底稿的停留天数是 15 天或 5 天" in user
    assert "停留天数【材料间取值不同】" in user and "是否盖章" not in user
    assert "未基于 DS-160" in user
    assert "资料库暂无公司口径" in user and "没有已核实的条目" in user
    assert PASSPORT_NO not in user and "[[passport_no]]" in user  # 证件号脱敏
    assert PASSPORT_NO in md  # 报告里是原话
    call = fake_provider.calls[-1]
    assert call["json_schema"]["required"] == ["report_markdown", "summary"]
    llm = (await db.scalars(select(LLMCall).where(LLMCall.purpose == "evaluation.run"))).one()
    assert llm.case_id == session.case_id
    row = await db.get(Evaluation, created["id"])
    assert row.llm_call_id == llm.id and row.trace["fact_sheet_version"] == 1

    # 再跑一次任务（重复执行）：不重复处理
    assert await run_once() is False
    assert len(fake_provider.calls) == 1


async def test_regenerate_keeps_old_reports(client, db, make_case, fake_provider):
    session = await finished_simulation(db, make_case, fake_provider)
    first = (await start(client, session)).json()
    r = await start(client, session, regenerate=True)
    assert r.status_code == 409 and "正在生成" in r.json()["message"]
    fake_provider.queue(model_report())
    await run_once()

    second = (await start(client, session, regenerate=True)).json()
    assert (second["version"], second["status"]) == (2, "pending") and second["id"] != first["id"]
    fake_provider.queue(model_report(conclusion="acceptable", inconsistency_count=0))
    await run_once()

    r = await client.get(f"/api/evaluation/reports?case_id={session.case_id}")
    items = r.json()["items"]
    assert [i["version"] for i in items] == [2, 1] and r.json()["total"] == 2
    assert [i["conclusion"] for i in items] == ["acceptable", "needs_coaching"]
    assert items[0]["session_id"] == str(session.id)
    r = await client.get(f"/api/evaluation/reports?case_id={session.case_id}&session_id={uuid4()}")
    assert r.json() == {"items": [], "total": 0}
    old = (await client.get(f"/api/evaluation/reports/{first['id']}")).json()
    assert old["status"] == "done" and old["summary"]["conclusion"] == "needs_coaching"
    assert (await client.get(f"/api/evaluation/reports/{uuid4()}")).status_code == 404
    assert (await client.get(f"/api/evaluation/reports?case_id={uuid4()}")).status_code == 404


async def test_model_failure_marks_report_failed(client, db, make_case, fake_provider):
    session = await finished_simulation(db, make_case, fake_provider)
    created = (await start(client, session)).json()
    fake_provider.queue(TimeoutError("slow"), TimeoutError("slow"))
    await run_once()
    got = (await client.get(f"/api/evaluation/reports/{created['id']}")).json()
    assert got["status"] == "failed" and "重新生成" in got["error"]
    note = (await client.get("/api/notifications")).json()["items"][0]
    assert note["kind"] == "evaluation.failed"
    r = await client.get(f"/api/evaluation/reports/{created['id']}/pdf")
    assert r.status_code == 409
    # 失败的不算“已有报告”：再打开页面会重新生成
    again = (await start(client, session)).json()
    assert again["id"] != created["id"] and again["version"] == 2


async def test_report_is_marked_failed_when_job_gives_up(
    client, db, make_case, fake_provider, monkeypatch, freeze_time
):
    session = await finished_simulation(db, make_case, fake_provider)
    again = (await start(client, session)).json()

    # 任务本身反复出错（不是模型失败）：重试到头后标为失败
    async def boom(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr("app.evaluation.jobs.gather_input", boom)
    for _ in range(MAX_ATTEMPTS):
        assert await run_once() is True
        freeze_time.tick(minutes=5)
    job = await latest_job(db, "evaluation.run")
    assert job.status == JobStatus.failed
    got = (await client.get(f"/api/evaluation/reports/{again['id']}")).json()
    assert got["status"] == "failed" and got["error"]


async def test_latest_conclusion_for_case_page(client, db, make_case, fake_provider):
    case = await make_case(applicant_name="赵一宁")
    r = await client.get(f"/api/evaluation/latest?case_id={case.id}")
    assert r.json() == {"session_id": None, "evaluation": None}
    assert await service.get_latest_evaluation(db, case.id) is None
    assert (await client.get(f"/api/evaluation/latest?case_id={uuid4()}")).status_code == 404

    await add_fact_sheet(db, case)
    session = await finished_simulation(db, make_case, fake_provider, case=case)
    r = await client.get(f"/api/evaluation/latest?case_id={case.id}")
    assert r.json() == {"session_id": str(session.id), "evaluation": None}

    report = await service.on_interview_finished(db, session.id)  # 面试结束时的入口
    assert report is not None and report.status == "pending"
    fake_provider.queue(model_report())
    await run_once()
    await db.refresh(report)
    latest = await service.get_latest_evaluation(db, case.id)
    assert latest is not None
    assert (latest.evaluation_id, latest.session_id) == (report.id, session.id)
    assert (latest.conclusion, latest.conclusion_label) == ("needs_coaching", "需要重点辅导")
    assert (latest.inconsistency_count, latest.risky_statement_count) == (1, 0)
    assert latest.language == "zh" and latest.based_on_ds160 is False
    body = (await client.get(f"/api/evaluation/latest?case_id={case.id}")).json()
    assert body["evaluation"]["conclusion_label"] == "需要重点辅导"
    assert body["evaluation"]["evaluation_id"] == str(report.id)


async def test_pdf_download(client, db, make_case, fake_provider):
    session = await finished_simulation(db, make_case, fake_provider)
    created = (await start(client, session)).json()
    fake_provider.queue(model_report())
    await run_once()
    r = await client.get(f"/api/evaluation/reports/{created['id']}/pdf")
    assert r.status_code == 200 and r.headers["content-type"] == "application/pdf"
    assert r.content.startswith(b"%PDF") and "attachment" in r.headers["content-disposition"]


async def test_prompt_uses_session_fact_sheet_verified_policies_and_company_line(
    client, db, make_case, fake_provider
):
    case = await make_case(applicant_name="赵一宁")
    await add_fact_sheet(db, case, basis=FactBasis.ds160)
    db.add(
        CompanyEntry(
            type="business_statement",
            title="公司是做什么的",
            content_zh="星屿互动是一家游戏发行公司。",
            content_en="We develop and publish mobile games.",
        )
    )
    verified = await create_policy_entry(
        db,
        category=PolicyCategory.b1_activities,
        content="B-1 签证持有人可以参加商务会议。",
        source_url="https://example.org/policy/b1-scope",
    )
    await verify_policy_entry(db, verified.id)
    await create_policy_entry(
        db,
        category=PolicyCategory.b1_activities,
        content="这一条还没有核实。",
        source_url="https://example.org/policy/unverified",
    )
    session = await finished_simulation(db, make_case, fake_provider, language="en", case=case)
    # 面试之后底稿又出了新版：评估仍然对着面试当时那一版
    newer = [f for f in FACTS if f["key"] != "position"]
    db.add(
        FactSheet(
            case_id=case.id,
            version=2,
            basis=FactBasis.materials,
            facts={"schema_version": 1, "facts": newer, "materials": []},
            confirmed_at=utcnow(),
        )
    )
    await db.flush()

    created = (await start(client, session)).json()
    fake_provider.queue(model_report())
    await run_once()
    system, user = sent(fake_provider)
    assert "第 1 版，基于DS-160" in user and "职位：商务拓展专员" in user
    assert "这场面试基于 DS-160" in user
    assert "We develop and publish mobile games." in user and "资料库暂无公司口径" not in user
    assert "https://example.org/policy/b1-scope" in user
    assert "这一条还没有核实" not in user
    assert "面试语言：英文" in user

    got = (await client.get(f"/api/evaluation/reports/{created['id']}")).json()
    assert "基于 DS-160" in got["markdown"] and "未基于 DS-160" not in got["markdown"]
    assert "仿真模式 · 英文" in got["markdown"]
    by_key = {d["key"]: d for d in got["summary"]["dimensions"]}
    assert by_key["company_line"]["rating"] == "good"  # 有口径时用模型的评级
    assert by_key["language"]["label"] == "语言表达"  # 英文场次才有
    assert got["based_on_ds160"] is True and got["language"] == "en"


async def test_report_is_queued_when_simulation_finishes(db, make_case, fake_provider):
    """仿真正常结束时自动排上评估报告的任务，不用等申请人打开报告页。"""
    session = await finished_simulation(db, make_case, fake_provider)
    assert await count_jobs(db, "evaluation.run") == 1
    reports = await service.list_evaluations(db, case_id=session.case_id, session_id=session.id)
    assert [r.status for r in reports] == ["pending"]
