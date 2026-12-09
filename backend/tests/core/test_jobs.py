import asyncio
from datetime import timedelta

import pytest

from app.core import jobs as jobs_module
from app.core.db import utcnow
from app.core.enums import JobStatus
from app.core.jobs import MAX_ATTEMPTS, STALE_AFTER, enqueue, job, run_once
from app.core.models import Job, Notification

calls: list[dict] = []


@job("test.ok")
async def _ok(db, payload):
    calls.append(payload)
    db.add(Notification(kind="test.ok", title=payload["email"]))


@job("test.boom")
async def _boom(db, payload):
    calls.append(payload)
    db.add(Notification(kind="test.boom", title="不该留下"))
    await db.flush()
    raise RuntimeError("boom")


@job("test.slow")
async def _slow(db, payload):
    calls.append(payload)
    await asyncio.sleep(0.2)


@pytest.fixture(autouse=True)
def _reset_calls():
    calls.clear()


def test_constants():
    assert MAX_ATTEMPTS == 3 and STALE_AFTER == timedelta(minutes=10)


def test_duplicate_job_name_is_an_error():
    with pytest.raises(ValueError):

        @job("test.ok")
        async def _again(db, payload): ...


async def test_enqueued_job_runs_and_is_done(db, make_case):
    case = await make_case()
    job_id = await enqueue(db, "test.ok", {"email": "from-job@example.com"}, case_id=case.id)
    assert await run_once() is True
    j = await db.get(Job, job_id)
    assert (j.status, j.attempts, j.last_error, j.case_id) == (JobStatus.done, 1, None, case.id)
    assert calls == [{"email": "from-job@example.com"}]
    # 处理函数里写的数据由执行器提交
    from sqlalchemy import select

    assert (
        await db.scalars(select(Notification).where(Notification.title == "from-job@example.com"))
    ).one()
    assert await run_once() is False


async def test_run_once_returns_false_when_idle():
    assert await run_once() is False


async def test_unknown_job_name_rejected(db):
    with pytest.raises(ValueError):
        await enqueue(db, "nope.nothing", {})


async def test_failing_job_retries_then_fails_with_error(db, freeze_time):
    job_id = await enqueue(db, "test.boom", {})  # handler 总是 raise RuntimeError("boom")
    for _ in range(3):
        freeze_time.tick(minutes=5)
        assert await run_once() is True
    j = await db.get(Job, job_id)
    assert j.status == JobStatus.failed and j.attempts == 3 and "boom" in j.last_error
    assert await run_once() is False
    assert len(calls) == 3


async def test_failed_attempt_rolls_back_handler_writes_and_backs_off(db, freeze_time):
    from sqlalchemy import select

    job_id = await enqueue(db, "test.boom", {})
    assert await run_once() is True
    j = await db.get(Job, job_id)
    assert (j.status, j.attempts) == (JobStatus.pending, 1) and "boom" in j.last_error
    assert j.run_after == freeze_time.now + timedelta(seconds=30)
    assert (await db.scalars(select(Notification))).first() is None
    assert await run_once() is False  # 还没到重试时间
    freeze_time.tick(seconds=30)
    assert await run_once() is True
    await db.refresh(j)
    assert j.run_after == freeze_time.now + timedelta(seconds=60)


async def test_stale_running_job_is_picked_up_again(db, freeze_time):
    # worker 在任务中途被杀：任务停在 running。超过 STALE_AFTER 后应被重新执行
    job_id = await enqueue(db, "test.ok", {"email": "stale@example.com"})
    j = await db.get(Job, job_id)
    j.status, j.attempts = JobStatus.running, 1
    j.started_at = utcnow() - timedelta(minutes=9)
    await db.flush()
    assert await run_once() is False  # 还没到 10 分钟，可能仍在执行
    j.started_at = utcnow() - timedelta(minutes=11)
    await db.flush()
    assert await run_once() is True
    await db.refresh(j)
    assert (j.status, j.attempts) == (JobStatus.done, 2)


async def test_job_killed_on_every_attempt_ends_failed_not_running(db, freeze_time):
    job_id = await enqueue(db, "test.ok", {"email": "x@example.com"})
    j = await db.get(Job, job_id)
    j.status, j.attempts = JobStatus.running, MAX_ATTEMPTS
    j.started_at = utcnow() - timedelta(minutes=11)
    await db.flush()
    assert await run_once() is True
    await db.refresh(j)
    assert j.status == JobStatus.failed and j.attempts == MAX_ATTEMPTS and j.last_error
    assert calls == []


async def test_job_not_run_before_run_after(db, freeze_time):
    await enqueue(
        db, "test.ok", {"email": "later@example.com"}, run_after=utcnow() + timedelta(hours=1)
    )
    assert await run_once() is False
    freeze_time.tick(hours=1)
    assert await run_once() is True


async def test_two_workers_do_not_run_same_job(db):
    # 并发调用两次 run_once，处理函数只应被调用一次
    await enqueue(db, "test.slow", {})
    results = await asyncio.gather(run_once(), run_once())
    assert sorted(results) == [False, True]
    assert len(calls) == 1


async def test_handler_removed_from_code_fails_cleanly(db, monkeypatch, freeze_time):
    job_id = await enqueue(db, "test.ok", {"email": "x@example.com"})
    monkeypatch.delitem(jobs_module._registry, "test.ok")
    for _ in range(3):
        freeze_time.tick(minutes=5)
        assert await run_once() is True
    j = await db.get(Job, job_id)
    assert j.status == JobStatus.failed and "test.ok" in j.last_error


# ---------- 评审后补充：超时与最终失败回调 ----------

failed_calls: list[tuple[dict, str]] = []


async def _record_failure(db, payload, error):
    failed_calls.append((payload, error))
    db.add(Notification(kind="test.failed", title="on-failed"))


@job("test.boom_with_hook", on_failed=_record_failure)
async def _boom_with_hook(db, payload):
    raise RuntimeError("boom")


@job("test.hang_with_hook", on_failed=_record_failure)
async def _hang_with_hook(db, payload):
    await asyncio.sleep(5)


async def test_handler_that_hangs_is_cut_off_and_retried(db, monkeypatch):
    monkeypatch.setattr(jobs_module, "HANDLER_TIMEOUT", timedelta(seconds=0.05))
    job_id = await enqueue(db, "test.slow", {})  # 处理函数要睡 0.2 秒
    assert await run_once() is True
    j = await db.get(Job, job_id)
    assert (j.status, j.attempts) == (JobStatus.pending, 1)
    assert "超时" in j.last_error


def test_handler_timeout_is_shorter_than_stale_window():
    assert jobs_module.HANDLER_TIMEOUT < STALE_AFTER


async def test_on_failed_runs_once_when_job_finally_fails(db, freeze_time):
    from sqlalchemy import select

    failed_calls.clear()
    await enqueue(db, "test.boom_with_hook", {"k": 1})
    for _ in range(MAX_ATTEMPTS - 1):
        assert await run_once() is True
        assert failed_calls == []  # 还会重试，不算最终失败
        freeze_time.tick(minutes=5)
    assert await run_once() is True
    assert len(failed_calls) == 1
    payload, error = failed_calls[0]
    assert payload == {"k": 1} and "boom" in error
    # 回调里写的数据会提交
    assert (await db.scalars(select(Notification).where(Notification.title == "on-failed"))).one()


async def test_on_failed_runs_for_job_stuck_in_running(db, freeze_time):
    failed_calls.clear()
    job_id = await enqueue(db, "test.hang_with_hook", {"k": 2})
    j = await db.get(Job, job_id)
    j.status, j.attempts, j.started_at = JobStatus.running, MAX_ATTEMPTS, utcnow()
    await db.flush()
    freeze_time.tick(minutes=11)
    assert await run_once() is True
    await db.refresh(j)
    assert j.status == JobStatus.failed
    assert [p for p, _ in failed_calls] == [{"k": 2}]


async def test_database_errors_do_not_carry_parameter_values(db):
    from sqlalchemy import text
    from sqlalchemy.exc import DBAPIError

    with pytest.raises(DBAPIError) as info:
        await db.execute(
            text("select cast(:m as text), 1 / cast(:v as integer)"), {"m": "E12345678", "v": "0"}
        )
    assert "E12345678" not in str(info.value)


@job("test.boom_db")
async def _boom_db(db, payload):
    from sqlalchemy import text

    # 数据库自己的报错信息会把值带出来：invalid input syntax for type integer: "E12345678"
    await db.execute(text("select cast(cast(:v as text) as integer)"), {"v": "E12345678"})


async def test_database_error_text_is_not_stored_or_logged(db, caplog):
    job_id = await enqueue(db, "test.boom_db", {})
    assert await run_once() is True
    j = await db.get(Job, job_id)
    assert j.status == JobStatus.pending and j.last_error
    assert "E12345678" not in j.last_error
    assert "E12345678" not in caplog.text
