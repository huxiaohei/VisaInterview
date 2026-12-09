"""材料预检：发起 → 后台生成 → 查看、下载、重新预检；追问点；政策条目只用已核实的。"""

import json
from uuid import uuid4

from sqlalchemy import select

from app.core.enums import CaseStatus, JobStatus
from app.core.jobs import MAX_ATTEMPTS, run_once
from app.core.models import LLMCall
from app.knowledge.constants import PolicyCategory
from app.knowledge.service import create_policy_entry, verify_policy_entry
from app.llm.providers import ProviderResult
from app.precheck import prompt as prompt_module
from app.precheck.service import get_followup_points
from tests.helpers import PNG_BYTES, latest_job
from tests.materials.helpers import add_material, field, model_reply

REFUSAL = {
    "title": "有美签拒签史",
    "level": "medium",
    "category": "risk_profile",
    "advice_kind": "prepare_explanation",
    "summary": "2024 年 6 月申请 B1/B2 被拒（214(b)）。",
}
NO_TRAVEL = {
    "title": "无出境记录",
    "level": "low",
    "category": "risk_profile",
    "advice_kind": "prepare_explanation",
    "summary": "信息采集表的出境记录写“无”。",
}
STAY_DAYS = {
    "title": "停留天数不一致",
    "level": "high",
    "category": "consistency",
    "advice_kind": "fix_material",
    "summary": "邀请函写 7 天，行程单写 22 天。",
}
BODY = "## 概览\n\n共 3 项问题。\n\n## 高风险\n\n### 1. 停留天数不一致\n"


def reply(issues: list[dict], markdown: str = BODY) -> ProviderResult:
    text = json.dumps({"report_markdown": markdown, "issues": issues}, ensure_ascii=False)
    return ProviderResult(text=text, input_tokens=10, output_tokens=10)


async def add_confirmed(client, case, fake_provider, mtype, fields, name, full_text="") -> dict:
    fake_provider.queue(model_reply(mtype, fields, full_text=full_text))
    m = await add_material(client, case.id, name=name, data=PNG_BYTES, content_type="image/png")
    assert await run_once() is True
    r = await client.post(f"/api/materials/{m['id']}/confirm")
    assert r.status_code == 200, r.text
    return r.json()


async def case_with_fact_sheet(client, make_case, fake_provider, **case_fields):
    """一个有两份已确认材料和事实底稿的个案。"""
    case = await make_case(applicant_name="林晓雯", **case_fields)
    await add_confirmed(
        client, case, fake_provider, "passport",
        [field("name_en", "LIN XIAOWEN"), field("passport_no", "EK7203561"),
         field("passport_expiry_date", "2027-08-20")],
        "01-护照信息页.png",
    )  # fmt: skip
    await add_confirmed(
        client, case, fake_provider, "invitation_letter",
        [field("name_en", "LIN XIAOWAN", evidence="Ms. LIN XIAOWAN"),
         field("passport_no", "EK7203561"),
         field("stay_days", "7", evidence="for a period of 7 days")],
        "06-邀请函.png",
        full_text="We invite Ms. LIN XIAOWAN (passport EK7203561) for a period of 7 days.",
    )  # fmt: skip
    r = await client.post("/api/facts", json={"case_id": str(case.id)})
    assert r.status_code == 201, r.text
    fake_provider.calls.clear()
    return case


async def start(client, case, **extra):
    return await client.post("/api/precheck/reports", json={"case_id": str(case.id), **extra})


def sent_text(fake_provider) -> tuple[str, str]:
    """模型收到的系统提示词和用户消息。"""
    call = fake_provider.calls[-1]
    return call["system"], call["messages"][0].parts[0].text


async def test_start_needs_a_fact_sheet(client, make_case, db):
    case = await make_case()
    r = await start(client, case)
    assert (r.status_code, r.json()["code"]) == (409, "conflict")
    assert "事实底稿" in r.json()["message"]
    assert await latest_job(db, "precheck.run") is None
    r = await client.post("/api/precheck/reports", json={"case_id": str(uuid4())})
    assert (r.status_code, r.json()["message"]) == (404, "个案不存在")


async def test_full_flow(client, make_case, fake_provider, db):
    case = await case_with_fact_sheet(
        client, make_case, fake_provider, status=CaseStatus.collecting
    )
    r = await start(client, case, note="签证照片下周补")
    assert r.status_code == 201, r.text
    created = r.json()
    assert (created["status"], created["version"], created["markdown"]) == ("pending", 1, "")

    fake_provider.queue(reply([NO_TRAVEL, STAY_DAYS, REFUSAL]))
    assert await run_once() is True
    got = (await client.get(f"/api/precheck/reports/{created['id']}")).json()
    assert (got["status"], got["error"], got["stale"]) == ("done", None, False)
    assert got["fact_sheet_version"] == 1 and got["finished_at"]
    # 报告开头的标题和"仅供参考"由代码加，不依赖模型
    assert got["markdown"].startswith("# 材料预检报告\n\n> **仅供参考**。")
    assert "- 申请人：林晓雯" in got["markdown"] and got["markdown"].endswith("停留天数不一致")
    # 结构化的问题清单按高、中、低排
    assert [i["level"] for i in got["issues"]] == ["high", "medium", "low"]
    assert got["issues"][0] == STAY_DAYS
    assert got["issue_counts"] == {"high": 1, "medium": 1, "low": 1}

    # 个案状态推进，铃铛里有通知
    await db.refresh(case)
    assert case.status == CaseStatus.prechecked
    note = (await client.get("/api/notifications")).json()["items"][0]
    assert (note["kind"], note["link"]) == ("precheck.done", f"/cases/{case.id}/precheck")
    assert "高风险 1 项" in note["body"]

    # 模型拿到的：规则清单、事实底稿（含取值不同的标注和出处）、材料原文、补充说明
    system, user = sent_text(fake_provider)
    assert "赴美工作" in system and "<rules>" in system and "仅供参考" not in user
    assert "姓名拼音或英文名（name_en）【取值不同" in user
    assert "“LIN XIAOWAN” ← 邀请函《06-邀请函.png》的“姓名拼音或英文名”" in user
    assert "原文：“for a period of 7 days”" in user
    assert '<material type="邀请函" filename="06-邀请函.png">' in user
    assert "We invite Ms. LIN XIAOWAN" in user
    assert "签证照片下周补" in user
    assert "- 签证照片" in user  # 应有材料清单
    assert fake_provider.calls[-1]["json_schema"]["required"] == ["report_markdown", "issues"]
    call = (await db.scalars(select(LLMCall).where(LLMCall.purpose == "precheck.run"))).one()
    assert (call.case_id, call.ok) == (case.id, True)


async def test_unverified_policy_entries_never_reach_the_model(
    client, make_case, fake_provider, db
):
    case = await case_with_fact_sheet(client, make_case, fake_provider)
    verified = await create_policy_entry(
        db,
        category=PolicyCategory.materials,
        content="已核实的条目：照片须为 51mm x 51mm。",
        source_url="https://example.gov/verified",
    )
    await verify_policy_entry(db, verified.id)
    await create_policy_entry(
        db,
        category=PolicyCategory.materials,
        content="未核实的条目：护照有效期须超过停留期六个月。",
        source_url="https://example.gov/unverified",
    )

    await start(client, case)
    assert await run_once() is True
    system, user = sent_text(fake_provider)
    cited = "已核实的条目：照片须为 51mm x 51mm。（来源：https://example.gov/verified，核实于 "
    assert cited in user
    assert "未核实的条目" not in system + user
    assert "example.gov/unverified" not in system + user
    report = (await client.get(f"/api/precheck/reports?case_id={case.id}")).json()["items"][0]
    assert report["status"] == "done"


async def test_model_is_told_when_there_is_no_verified_policy(client, make_case, fake_provider, db):
    case = await case_with_fact_sheet(client, make_case, fake_provider)
    await create_policy_entry(
        db,
        category=PolicyCategory.b1_activities,
        content="未核实：B-1 不允许在美就业。",
        source_url="https://example.gov/b1",
    )
    await start(client, case)
    assert await run_once() is True
    system, user = sent_text(fake_provider)
    assert prompt_module.NO_POLICY in user
    assert "未核实：B-1" not in system + user and "example.gov" not in system + user
    # 底线写在系统提示词里
    assert "请向签证专员确认" in system


async def test_identity_numbers_are_redacted_and_restored(client, make_case, fake_provider):
    case = await case_with_fact_sheet(client, make_case, fake_provider)
    r = await start(client, case)
    fake_provider.queue(reply([], markdown="护照号 [[passport_no]] 在两份材料中一致。"))
    assert await run_once() is True
    system, user = sent_text(fake_provider)
    assert "EK7203561" not in system + user
    assert "(passport [[passport_no]])" in user  # 材料原文里的也换掉了
    got = (await client.get(f"/api/precheck/reports/{r.json()['id']}")).json()
    assert "护照号 EK7203561 在两份材料中一致。" in got["markdown"]


async def test_model_failure_marks_report_failed(client, make_case, fake_provider, db):
    case = await case_with_fact_sheet(
        client, make_case, fake_provider, status=CaseStatus.collecting
    )
    r = await start(client, case)
    fake_provider.queue(TimeoutError("slow"), TimeoutError("slow"))
    assert await run_once() is True
    got = (await client.get(f"/api/precheck/reports/{r.json()['id']}")).json()
    assert (got["status"], got["markdown"]) == ("failed", "")
    assert "重新预检" in got["error"]
    # 模型失败是业务结果：任务本身算完成，不再重试；个案状态不动
    assert (await latest_job(db, "precheck.run")).status == JobStatus.done
    await db.refresh(case)
    assert case.status == CaseStatus.collecting
    note = (await client.get("/api/notifications")).json()["items"][0]
    assert note["kind"] == "precheck.failed"
    # 失败后可以再来一次
    assert (await start(client, case)).json()["version"] == 2


async def test_report_is_marked_failed_when_job_gives_up(
    client, make_case, fake_provider, db, freeze_time, monkeypatch
):
    case = await case_with_fact_sheet(client, make_case, fake_provider)
    r = await start(client, case)

    async def boom(*args, **kwargs):
        raise RuntimeError("读资料时出错")

    monkeypatch.setattr("app.precheck.jobs.gather_input", boom)
    for _ in range(MAX_ATTEMPTS):
        assert await run_once() is True
        freeze_time.tick(minutes=5)
    assert (await latest_job(db, "precheck.run")).status == JobStatus.failed
    got = (await client.get(f"/api/precheck/reports/{r.json()['id']}")).json()
    assert got["status"] == "failed" and got["error"]


async def test_recheck_keeps_old_reports(client, make_case, fake_provider, db):
    case = await case_with_fact_sheet(client, make_case, fake_provider)
    first = (await start(client, case)).json()
    # 进行中不能再发起
    r = await start(client, case)
    assert (r.status_code, r.json()["message"]) == (409, "已经有一次预检在进行中，请等它完成")
    fake_provider.queue(reply([STAY_DAYS], markdown="第一次的报告"))
    assert await run_once() is True

    second = (await start(client, case)).json()
    assert second["version"] == 2
    fake_provider.queue(reply([], markdown="第二次的报告"))
    assert await run_once() is True
    # 第二次任务再被执行一遍也不会重复处理
    calls = len(fake_provider.calls)
    from app.precheck.jobs import run

    await run(db, {"report_id": second["id"]})
    assert len(fake_provider.calls) == calls

    listed = (await client.get(f"/api/precheck/reports?case_id={case.id}")).json()
    assert listed["total"] == 2
    assert [(i["version"], i["status"]) for i in listed["items"]] == [(2, "done"), (1, "done")]
    assert listed["items"][1]["issue_counts"]["high"] == 1
    old = (await client.get(f"/api/precheck/reports/{first['id']}")).json()
    assert "第一次的报告" in old["markdown"] and "第 1 次预检" in old["markdown"]


async def test_report_is_stale_after_a_newer_fact_sheet(client, make_case, fake_provider):
    case = await case_with_fact_sheet(client, make_case, fake_provider)
    r = await start(client, case)
    assert await run_once() is True
    assert (await client.post("/api/facts", json={"case_id": str(case.id)})).status_code == 201
    got = (await client.get(f"/api/precheck/reports/{r.json()['id']}")).json()
    assert (got["fact_sheet_version"], got["stale"]) == (1, True)


async def test_status_is_not_moved_backwards(client, make_case, fake_provider, db):
    case = await case_with_fact_sheet(
        client, make_case, fake_provider, status=CaseStatus.ds160_confirmed
    )
    await start(client, case)
    assert await run_once() is True
    await db.refresh(case)
    assert case.status == CaseStatus.ds160_confirmed


async def test_pdf_download(client, make_case, fake_provider):
    case = await case_with_fact_sheet(client, make_case, fake_provider)
    report = (await start(client, case)).json()
    r = await client.get(f"/api/precheck/reports/{report['id']}/pdf")
    assert (r.status_code, r.json()["code"]) == (409, "conflict")

    table = "| 序号 | 问题 | 等级 |\n|---|---|---|\n| 1 | 停留天数不一致 | 高 |\n"
    fake_provider.queue(reply([STAY_DAYS], markdown="## 概览\n\n" + table))
    assert await run_once() is True
    r = await client.get(f"/api/precheck/reports/{report['id']}/pdf")
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/pdf"
    assert r.headers["content-disposition"].startswith("attachment; filename*=UTF-8''")
    assert r.content.startswith(b"%PDF-")


async def test_followup_points_come_from_the_latest_finished_report(
    client, make_case, fake_provider, db
):
    case = await case_with_fact_sheet(client, make_case, fake_provider)
    assert await get_followup_points(db, case.id) == []

    first = (await start(client, case)).json()
    fake_provider.queue(reply([NO_TRAVEL, STAY_DAYS, REFUSAL]))
    assert await run_once() is True
    points = await get_followup_points(db, case.id)
    # 只要"准备解释"类的，等级高的在前
    assert [(p.title, p.level, p.category) for p in points] == [
        ("有美签拒签史", "medium", "risk_profile"),
        ("无出境记录", "low", "risk_profile"),
    ]
    assert points[0].summary == REFUSAL["summary"]
    assert (str(points[0].report_id), points[0].report_version) == (first["id"], 1)

    # 后来一次预检失败了：仍以最近一份完成的为准
    await start(client, case)
    fake_provider.queue(TimeoutError("slow"), TimeoutError("slow"))
    assert await run_once() is True
    assert len(await get_followup_points(db, case.id)) == 2

    # 再预检成功：以新报告为准
    await start(client, case)
    fake_provider.queue(reply([REFUSAL]))
    assert await run_once() is True
    points = await get_followup_points(db, case.id)
    assert [(p.title, p.report_version) for p in points] == [("有美签拒签史", 3)]


async def test_unknown_ids_are_404(client):
    r = await client.get(f"/api/precheck/reports/{uuid4()}")
    assert (r.status_code, r.json()["message"]) == (404, "预检报告不存在")
    assert (await client.get(f"/api/precheck/reports/{uuid4()}/pdf")).status_code == 404
    assert (await client.get(f"/api/precheck/reports?case_id={uuid4()}")).status_code == 404


def test_rules_file_starts_from_prd_appendix_a():
    """规则清单是模块目录里的 Markdown 文件，改它就是改规则。"""
    for rule in ("缺少必需材料", "信息采集表有必填项为空", "有直系亲属在美"):
        assert rule in prompt_module.RULES
