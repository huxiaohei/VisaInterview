"""示范模块的测试。后续模块的测试照这个写：走接口，用 run_once() 执行后台任务，
用 fake_provider 预置模型回复。"""

import shutil
from uuid import uuid4

from sqlalchemy import select

from app.core.enums import JobStatus
from app.core.jobs import run_once
from app.core.models import LLMCall
from app.llm.providers import ProviderResult
from app.modules import discover
from tests.helpers import PDF_BYTES, latest_job


async def _upload(c, name="a.pdf"):
    r = await c.post("/api/files", files={"file": (name, PDF_BYTES, "application/pdf")})
    assert r.status_code == 201
    return r.json()


async def test_full_chain(client, fake_provider, db):
    fake_provider.queue(
        ProviderResult(text='{"summary": "这是一份测试文件"}', input_tokens=5, output_tokens=5)
    )
    c = client
    f = await _upload(c)
    created = await c.post("/api/example/runs", json={"file_id": f["id"]})
    assert created.status_code == 201
    run = created.json()
    assert run["status"] == "pending"
    assert await run_once() is True
    got = (await c.get(f"/api/example/runs/{run['id']}")).json()
    assert got == {"id": run["id"], "status": "done", "summary": "这是一份测试文件"}
    notifications = (await c.get("/api/notifications")).json()
    assert notifications["unread_count"] == 1
    assert (notifications["items"][0]["kind"], notifications["items"][0]["link"]) == (
        "example.done", "/example"
    )  # fmt: skip

    # 模型收到了文件本身，调用记在 llm_calls 里
    sent = fake_provider.calls[0]
    assert sent["messages"][0].parts[0].data == PDF_BYTES
    assert sent["json_schema"]["properties"]["summary"]["type"] == "string"
    call = (await db.scalars(select(LLMCall))).one()
    assert (call.purpose, call.ok) == ("example.summarize", True)


async def test_llm_failure_marks_run_failed(client, fake_provider, db):
    fake_provider.queue(TimeoutError("slow"), TimeoutError("slow"))
    c = client
    run = (await c.post("/api/example/runs", json={"file_id": (await _upload(c))["id"]})).json()
    assert await run_once() is True
    got = (await c.get(f"/api/example/runs/{run['id']}")).json()
    assert (got["status"], got["summary"]) == ("failed", None)
    # 模型失败是业务结果，不是任务出错：任务本身算完成，不再重试
    assert (await latest_job(db, "example.summarize")).status == JobStatus.done
    assert (await c.get("/api/notifications")).json()["unread_count"] == 0


async def test_unknown_file_and_unknown_run_are_404(client):
    c = client
    r = await c.post("/api/example/runs", json={"file_id": str(uuid4())})
    assert r.status_code == 404 and r.json()["message"] == "文件不存在"
    r = await c.get(f"/api/example/runs/{uuid4()}")
    assert r.status_code == 404 and set(r.json()) == {"code", "message"}


async def test_no_job_is_left_when_request_fails(client, db):
    c = client
    await c.post("/api/example/runs", json={"file_id": str(uuid4())})
    assert await latest_job(db, "example.summarize") is None


def test_example_is_discovered():
    assert "example" in discover()


async def test_run_is_marked_failed_when_job_gives_up(client, db, freeze_time, tmp_storage):
    """任务本身出错（这里是存储里的文件丢了）并重试到头：业务记录不能永远停在 pending。"""
    from app.core.jobs import MAX_ATTEMPTS

    c = client
    run = (await c.post("/api/example/runs", json={"file_id": (await _upload(c))["id"]})).json()
    shutil.rmtree(tmp_storage)
    for _ in range(MAX_ATTEMPTS):
        assert await run_once() is True
        freeze_time.tick(minutes=5)
    assert (await latest_job(db, "example.summarize")).status == JobStatus.failed
    got = (await c.get(f"/api/example/runs/{run['id']}")).json()
    assert got["status"] == "failed"
