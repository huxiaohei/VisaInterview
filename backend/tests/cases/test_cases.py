"""个案接口：新建、列表、查看、修改，以及状态和下一步提示。"""

from uuid import uuid4

from app.core.db import utcnow
from app.core.domain_models import Material
from app.core.models import File

NEW_CASE = {
    "applicant_name": "陈明远",
    "applicant_department": "海外市场部",
    "applicant_position": "市场经理",
    "purposes": ["exhibition_or_conference", "partner_visit"],
    "planned_start": "2027-03-08",
    "planned_end": "2027-03-14",
    "is_first_time": True,
}


async def _file(db, case_id):
    f = File(
        storage_key=str(uuid4()),
        filename="a.pdf",
        content_type="application/pdf",
        size=1,
        sha256="0" * 64,
        case_id=case_id,
    )
    db.add(f)
    await db.flush()
    return f


async def test_create_and_get_case(client):
    r = await client.post("/api/cases", json=NEW_CASE)
    assert r.status_code == 201, r.text
    case = r.json()
    assert case["applicant_name"] == "陈明远"
    assert case["purposes"] == ["exhibition_or_conference", "partner_visit"]
    assert case["interview_city"] is None and case["interview_date"] is None
    assert (case["status"], case["status_label"]) == ("created", "已创建")
    assert "上传" in case["next_step"]

    got = await client.get(f"/api/cases/{case['id']}")
    assert got.status_code == 200 and got.json() == case


async def test_create_case_validation(client):
    r = await client.post("/api/cases", json={**NEW_CASE, "applicant_name": "  "})
    assert r.status_code == 422
    r = await client.post("/api/cases", json={**NEW_CASE, "purposes": []})
    assert r.status_code == 422
    r = await client.post("/api/cases", json={**NEW_CASE, "purposes": ["holiday"]})
    assert r.status_code == 422
    r = await client.post("/api/cases", json={**NEW_CASE, "planned_end": "2027-03-01"})
    assert r.status_code == 422 and "结束" in r.json()["message"]


async def test_list_cases_newest_first(client, freeze_time):
    await client.post("/api/cases", json=NEW_CASE)
    freeze_time.tick(minutes=1)
    await client.post("/api/cases", json={**NEW_CASE, "applicant_name": "林晓雯"})
    page = (await client.get("/api/cases")).json()
    assert page["total"] == 2
    assert [c["applicant_name"] for c in page["items"]] == ["林晓雯", "陈明远"]


async def test_update_case_fills_interview_info_later(client):
    case = (await client.post("/api/cases", json=NEW_CASE)).json()
    r = await client.patch(
        f"/api/cases/{case['id']}",
        json={"interview_city": "广州", "interview_date": "2027-01-20", "is_first_time": False},
    )
    assert r.status_code == 200, r.text
    got = r.json()
    assert (got["interview_city"], got["interview_date"], got["is_first_time"]) == (
        "广州",
        "2027-01-20",
        False,
    )
    assert got["applicant_name"] == "陈明远"  # 没传的不动
    r = await client.patch(f"/api/cases/{case['id']}", json={"applicant_name": ""})
    assert r.status_code == 422


async def test_unknown_case_is_404(client):
    r = await client.get(f"/api/cases/{uuid4()}")
    assert r.status_code == 404 and r.json()["message"] == "个案不存在"
    r = await client.patch(f"/api/cases/{uuid4()}", json={"interview_city": "上海"})
    assert r.status_code == 404


async def test_next_step_follows_materials(client, db, make_case):
    from app.core.enums import CaseStatus

    case = await make_case(status=CaseStatus.collecting)
    f = await _file(db, case.id)
    old = Material(case_id=case.id, type="passport", file_id=f.id, extracted={"status": "ready"})
    db.add(old)
    await db.flush()
    # 旧版本没确认不算数：只看每份材料的最新版本
    new = Material(
        case_id=case.id,
        type="passport",
        file_id=f.id,
        version=2,
        supersedes_id=old.id,
        extracted={"status": "ready"},
    )
    other = Material(
        case_id=case.id, type="itinerary", file_id=f.id, extracted={"status": "processing"}
    )
    db.add_all([new, other])
    await db.flush()

    got = (await client.get(f"/api/cases/{case.id}")).json()
    assert got["status_label"] == "材料收集中"
    assert got["material_count"] == 2 and got["unconfirmed_count"] == 2
    assert "确认" in got["next_step"] and "2 份" in got["next_step"]

    new.confirmed_at = other.confirmed_at = utcnow()
    await db.flush()
    got = (await client.get(f"/api/cases/{case.id}")).json()
    assert got["unconfirmed_count"] == 0 and "生成事实底稿" in got["next_step"]


# ---------- 删除个案 ----------


async def _seed_everything(db, case):
    """给个案挂上各模块的数据：材料（含文件）、事实表、预检、面试（含录音和评估）、通知、任务。"""

    from app.core.domain_models import (
        CheckReport,
        EvaluationReport,
        FactSheet,
        InterviewSession,
        RiskItem,
    )
    from app.core.enums import FactBasis, InterviewMode, ReportKind
    from app.core.models import Job, Notification
    from app.core.storage import get_storage
    from app.interview.models import InterviewState
    from tests.helpers import PDF_BYTES

    key = await get_storage().put(PDF_BYTES)
    f = File(
        storage_key=key,
        filename="护照.pdf",
        content_type="application/pdf",
        size=len(PDF_BYTES),
        sha256="0" * 64,
        case_id=case.id,
    )
    db.add(f)
    await db.flush()
    m1 = Material(case_id=case.id, type="passport", file_id=f.id)
    db.add(m1)
    await db.flush()
    db.add(Material(case_id=case.id, type="passport", file_id=f.id, version=2, supersedes_id=m1.id))
    db.add(FactSheet(case_id=case.id, basis=FactBasis.materials))
    report = CheckReport(case_id=case.id, kind=ReportKind.precheck)
    db.add(report)
    await db.flush()
    db.add(
        RiskItem(
            report_id=report.id,
            case_id=case.id,
            level="high",
            category="材料",
            title="缺少邀请函",
            advice_kind="fix_material",
        )
    )
    session = InterviewSession(case_id=case.id, mode=InterviewMode.training, language="zh")
    db.add(session)
    await db.flush()
    db.add(InterviewState(session_id=session.id))
    db.add(EvaluationReport(session_id=session.id, case_id=case.id, conclusion="ok"))
    db.add(Notification(kind="materials.extracted", title="识别完成", case_id=case.id))
    db.add(Job(name="materials.extract", payload={}, case_id=case.id))
    await db.flush()
    return key


async def test_delete_case_removes_everything(client, db, make_case):
    from sqlalchemy import func, select

    from app.core.db import Base
    from app.core.models import Job, LLMCall, Notification
    from app.core.storage import get_storage

    case = await make_case()
    other = await make_case(applicant_name="李四")
    key = await _seed_everything(db, case)
    await _seed_everything(db, other)
    db.add(
        LLMCall(
            case_id=case.id,
            purpose="x",
            provider="fake",
            model="m",
            constraints_version="1",
            ok=True,
        )
    )
    await db.flush()

    r = await client.delete(f"/api/cases/{case.id}")
    assert r.status_code == 204, r.text

    assert (await client.get(f"/api/cases/{case.id}")).status_code == 404
    # 凡是带 case_id 的业务表都不再有这个个案的数据
    for table in Base.metadata.sorted_tables:
        if "case_id" not in table.c or table.name == "llm_calls":
            continue
        n = await db.scalar(
            select(func.count()).select_from(table).where(table.c.case_id == case.id)
        )
        assert n == 0, table.name
    # 原文件也从存储里删了
    import pytest

    with pytest.raises(FileNotFoundError):
        await get_storage().get(key)
    # 模型调用记录留着做费用统计
    assert await db.scalar(select(func.count()).select_from(LLMCall)) == 1
    # 别的个案不受影响
    assert (await client.get(f"/api/cases/{other.id}")).status_code == 200
    assert (
        await db.scalar(
            select(func.count()).select_from(Notification).where(Notification.case_id == other.id)
        )
        == 1
    )
    assert (
        await db.scalar(select(func.count()).select_from(Job).where(Job.case_id == other.id)) == 1
    )


async def test_delete_case_while_job_running_is_conflict(client, db, make_case):
    from app.core.enums import JobStatus
    from app.core.models import Job

    case = await make_case()
    db.add(
        Job(
            name="materials.extract",
            payload={},
            case_id=case.id,
            status=JobStatus.running,
            started_at=utcnow(),
        )
    )
    await db.flush()

    r = await client.delete(f"/api/cases/{case.id}")
    assert r.status_code == 409
    assert "处理中" in r.json()["message"]
    assert (await client.get(f"/api/cases/{case.id}")).status_code == 200


async def test_delete_unknown_case_is_404(client):
    r = await client.delete(f"/api/cases/{uuid4()}")
    assert r.status_code == 404
