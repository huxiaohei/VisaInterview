from datetime import timedelta

import pytest
from sqlalchemy import Text, select, text

from app.core.db import session_scope, utcnow
from app.core.domain_models import Case
from app.core.enums import CaseStatus, JobStatus
from app.core.models import Job
from tests.helpers import autogenerate_diff


async def test_case_roundtrip(db, make_case):
    case = await make_case(applicant_name="李四", applicant_department="市场部")
    db.expunge_all()
    got = await db.get(Case, case.id)
    assert (got.applicant_name, got.applicant_department, got.applicant_position) == (
        "李四", "市场部", ""
    )  # fmt: skip
    assert got.status == CaseStatus.created and got.created_at.tzinfo is not None


async def test_login_and_user_tables_are_gone(db):
    names = set(
        (
            await db.scalars(
                text("select table_name from information_schema.tables where table_schema='public'")
            )
        ).all()
    )
    assert not names & {"users", "sessions", "consents", "audit_logs"}
    assert {"cases", "files", "jobs", "notifications", "llm_calls"} <= names


def test_migrations_match_models():
    # alembic upgrade head 之后，autogenerate 应产生空差异
    assert autogenerate_diff() == []


async def test_enum_columns_are_stored_as_text(db, make_case):
    await make_case()
    raw = (await db.execute(select(Case.__table__.c.status.cast(Text)))).scalar_one()
    assert raw == "created"
    col_type = (
        await db.execute(
            text(
                "select data_type from information_schema.columns "
                "where table_name='cases' and column_name='status'"
            )
        )
    ).scalar_one()
    assert col_type == "text"


async def test_session_scope_commits_and_other_sessions_see_it():
    async with session_scope() as s:
        job = Job(name="t.t", payload={"a": 1})
        s.add(job)
    async with session_scope() as s:
        got = await s.get(Job, job.id)
        assert got.status == JobStatus.pending and got.attempts == 0 and got.payload == {"a": 1}


async def test_session_scope_rolls_back_on_error():
    with pytest.raises(RuntimeError):
        async with session_scope() as s:
            s.add(Job(name="t.rollback", payload={}))
            await s.flush()
            raise RuntimeError("x")
    async with session_scope() as s:
        assert (await s.scalars(select(Job).where(Job.name == "t.rollback"))).first() is None


async def test_freeze_time_controls_utcnow(freeze_time):
    before = utcnow()
    freeze_time.tick(minutes=5)
    assert utcnow() - before == timedelta(minutes=5)


async def test_tables_are_empty_at_test_start(db):
    # 上面的测试写过 cases 和 jobs；每个测试结束后应被清空
    assert (await db.scalars(select(Case))).first() is None
    assert (await db.scalars(select(Job))).first() is None
