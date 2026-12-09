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
