"""数据库基础：Base、mixin、会话、当前时间。"""

import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from enum import StrEnum
from typing import Annotated

from fastapi import Depends
from sqlalchemy import DateTime, MetaData, Text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.types import TypeDecorator

from app.core.config import get_settings


def _real_now() -> datetime:
    return datetime.now(UTC)


_clock: Callable[[], datetime] = _real_now


def utcnow() -> datetime:
    """全系统取当前时间的唯一入口（带时区，UTC）。测试用 freeze_time 夹具替换。"""
    return _clock()


class Base(DeclarativeBase):
    metadata = MetaData(
        naming_convention={
            "ix": "ix_%(table_name)s_%(column_0_N_name)s",
            "uq": "uq_%(table_name)s_%(column_0_N_name)s",
            "ck": "ck_%(table_name)s_%(constraint_name)s",
            "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
            "pk": "pk_%(table_name)s",
        }
    )


class IdMixin:
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: utcnow())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: utcnow(), onupdate=lambda: utcnow()
    )


class EnumText(TypeDecorator):
    """把 StrEnum 存成文本列。用法：mapped_column(EnumText(Role))。"""

    impl = Text
    cache_ok = True

    def __init__(self, enum_cls: type[StrEnum]):
        super().__init__()
        self.enum_cls = enum_cls

    def process_bind_param(self, value, dialect):
        return None if value is None else self.enum_cls(value).value

    def process_result_value(self, value, dialect):
        return None if value is None else self.enum_cls(value)


_engine: AsyncEngine | None = None
_sessionmaker: async_sessionmaker[AsyncSession] | None = None


def get_engine() -> AsyncEngine:
    global _engine
    if _engine is None:
        # hide_parameters：数据库报错信息里不带参数值。报错会进日志和 jobs.last_error，
        # 而参数里可能有证件号等个人信息。
        _engine = create_async_engine(
            get_settings().DATABASE_URL, pool_pre_ping=True, hide_parameters=True
        )
    return _engine


def get_sessionmaker() -> async_sessionmaker[AsyncSession]:
    global _sessionmaker
    if _sessionmaker is None:
        _sessionmaker = async_sessionmaker(get_engine(), expire_on_commit=False)
    return _sessionmaker


@asynccontextmanager
async def session_scope() -> AsyncIterator[AsyncSession]:
    """独立的会话：正常退出时提交，出异常时回滚。worker、脚本、需要独立事务的地方用。"""
    async with get_sessionmaker()() as session:
        try:
            yield session
            await session.commit()
        except BaseException:
            await session.rollback()
            raise


async def get_db() -> AsyncIterator[AsyncSession]:
    """FastAPI 依赖：一个请求一个会话，接口函数正常返回时提交，抛异常时回滚。"""
    async with session_scope() as session:
        yield session


# 接口函数里写 `db: DbSession`。scope="function" 让提交发生在响应发出之前，
# 否则浏览器拿到响应后立刻发的下一个请求可能读不到刚写的数据。
DbSession = Annotated[AsyncSession, Depends(get_db, scope="function")]
