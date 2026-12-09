"""测试夹具。

隔离方式：每个测试结束后清空所有表，不用"包在一个事务里再回滚"。后台任务和模型网关各自
开独立的数据库会话并提交，包在外层事务里它们看不到数据。

`db` 夹具的连接是自动提交的：`flush()` 之后别的会话（run_once、接口）马上能看到。
"""

import os
from datetime import UTC, datetime, timedelta

os.environ["DATABASE_URL"] = os.environ.get(
    "TEST_DATABASE_URL",
    "postgresql+asyncpg://visainterview:visainterview@localhost:54321/visainterview_test",
)
os.environ["LLM_PROVIDER"] = "fake"
os.environ["LLM_BASE_URL"] = ""
os.environ["LLM_KEY"] = ""

import asyncpg  # noqa: E402
import httpx  # noqa: E402
import pytest  # noqa: E402
from sqlalchemy import text  # noqa: E402
from sqlalchemy.ext.asyncio import AsyncSession  # noqa: E402

from app.core import db as db_module  # noqa: E402
from app.core.config import get_settings  # noqa: E402
from app.core.domain_models import Case  # noqa: E402
from app.core.enums import TripPurpose  # noqa: E402
from app.main import create_app  # noqa: E402
from app.modules import discover  # noqa: E402
from tests.helpers import run_alembic  # noqa: E402

discover()


@pytest.fixture(scope="session", autouse=True)
async def _migrated_db():
    """清空测试库后执行 alembic upgrade head（不用 create_all，迁移本身也被测到）。"""
    url = get_settings().DATABASE_URL
    assert url.rsplit("/", 1)[-1].endswith("_test"), f"拒绝在非测试库上跑测试：{url}"
    conn = await asyncpg.connect(url.replace("+asyncpg", ""))
    try:
        await conn.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public;")
    finally:
        await conn.close()
    result = run_alembic("upgrade", "head")
    assert result.returncode == 0, result.stdout + result.stderr
    yield
    await db_module.get_engine().dispose()


@pytest.fixture(autouse=True)
async def _clean_tables(_migrated_db):
    yield
    tables = ", ".join(f'"{t.name}"' for t in db_module.Base.metadata.sorted_tables)
    async with db_module.get_engine().begin() as conn:
        await conn.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))


@pytest.fixture
async def db():
    async with db_module.get_engine().connect() as conn:
        conn = await conn.execution_options(isolation_level="AUTOCOMMIT")
        async with AsyncSession(bind=conn, expire_on_commit=False) as session:
            yield session


@pytest.fixture
def settings():
    """当前配置对象；测试里可以直接改字段，结束后自动还原。"""
    s = get_settings()
    snapshot = s.model_dump()
    yield s
    for key, value in snapshot.items():
        setattr(s, key, value)


class FrozenTime:
    def __init__(self) -> None:
        self.now = datetime.now(UTC).replace(microsecond=0)

    def tick(self, **kwargs) -> datetime:
        self.now += timedelta(**kwargs)
        return self.now


@pytest.fixture
def freeze_time(monkeypatch):
    """把 utcnow() 固定住；freeze_time.tick(minutes=5) 往前拨。"""
    frozen = FrozenTime()
    monkeypatch.setattr(db_module, "_clock", lambda: frozen.now)
    return frozen


@pytest.fixture
async def client():
    transport = httpx.ASGITransport(app=create_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


@pytest.fixture
def make_case(db):
    async def _make_case(**kw) -> Case:
        fields = {
            "applicant_name": "张三",
            "purposes": [TripPurpose.exhibition_or_conference],
            "is_first_time": True,
            **kw,
        }
        case = Case(**fields)
        db.add(case)
        await db.flush()
        return case

    return _make_case


@pytest.fixture(autouse=True)
def tmp_storage(tmp_path, settings):
    """每个测试用独立的临时存储目录（自动生效）。需要检查目录内容时把它写进参数。"""
    root = (tmp_path / "storage").resolve()
    settings.STORAGE_DIR = str(root)
    return root


@pytest.fixture
def fake_provider():
    """换上一个全新的 FakeProvider。用 .queue(...) 预置回复或异常，用 .calls 断言收到的参数。"""
    from app.llm import providers

    provider = providers.FakeProvider()
    providers.set_provider(provider)
    yield provider
    providers.set_provider(None)
