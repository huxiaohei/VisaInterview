from sqlalchemy import select

from app.core.models import Notification
from app.core.notify import notify
from tests.helpers import count_jobs


async def test_notify_creates_in_app_notification(db, make_case):
    case = await make_case()
    n = await notify(
        db, kind="precheck.done", title="预检完成", body="请查看报告",
        link=f"/cases/{case.id}", case_id=case.id,
    )  # fmt: skip
    row = (await db.scalars(select(Notification))).one()
    assert row.id == n.id and row.read_at is None
    assert (row.kind, row.title, row.body, row.link, row.case_id) == (
        "precheck.done", "预检完成", "请查看报告", f"/cases/{case.id}", case.id,
    )  # fmt: skip


async def test_notify_does_not_queue_any_job(db):
    await notify(db, kind="t", title="标题")
    assert await count_jobs(db, "core.send_email") == 0


async def test_list_notifications(client, db):
    await notify(db, kind="t", title="一条")
    body = (await client.get("/api/notifications")).json()
    assert set(body) == {"items", "total", "unread_count"}
    assert [n["title"] for n in body["items"]] == ["一条"]
    assert (body["total"], body["unread_count"]) == (1, 1)
    assert set(body["items"][0]) == {
        "id", "kind", "title", "body", "link", "case_id", "read_at", "created_at"
    }  # fmt: skip


async def test_mark_read_updates_unread_count(client, db, freeze_time):
    first = await notify(db, kind="t", title="第一条")
    freeze_time.tick(seconds=1)
    await notify(db, kind="t", title="第二条")
    c = client
    assert (await c.post(f"/api/notifications/{first.id}/read")).status_code == 204
    body = (await c.get("/api/notifications")).json()
    assert (body["total"], body["unread_count"]) == (2, 1)
    assert [n["title"] for n in body["items"]] == ["第二条", "第一条"]  # 新的在前
    unread = (await c.get("/api/notifications", params={"unread": "true"})).json()
    assert [n["title"] for n in unread["items"]] == ["第二条"]
    assert (unread["total"], unread["unread_count"]) == (1, 1)
    # 重复标记不报错
    assert (await c.post(f"/api/notifications/{first.id}/read")).status_code == 204


async def test_marking_unknown_notification_is_404(client):
    from uuid import uuid4

    r = await client.post(f"/api/notifications/{uuid4()}/read")
    assert r.status_code == 404 and r.json()["message"] == "通知不存在"
