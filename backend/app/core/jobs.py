"""基于 PostgreSQL 的后台任务。后台任务的唯一入口：job / enqueue。

    @job("example.summarize")
    async def summarize(db: AsyncSession, payload: dict) -> None: ...

    await enqueue(db, "example.summarize", {"run_id": str(run.id)})

- 处理函数拿到的 db 是独立会话，函数正常返回后由执行器提交，抛异常则回滚并重试。
- 最多执行 MAX_ATTEMPTS 次，之后标为 failed 并保留 last_error。
- 单次执行超过 HANDLER_TIMEOUT 会被打断并算作一次失败。
- worker 中途被杀的任务会停在 running；超过 STALE_AFTER 后被重新取走。
  所以处理函数要能安全地重复执行。
- 任务最终失败时业务记录怎么办，由 on_failed 回调决定：

    async def mark_failed(db: AsyncSession, payload: dict, error: str) -> None: ...

    @job("example.summarize", on_failed=mark_failed)
"""

import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta

from sqlalchemy import and_, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import session_scope, utcnow
from app.core.enums import JobStatus
from app.core.errors import describe_exception, log_exception
from app.core.models import Job

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 3
RETRY_DELAY = timedelta(seconds=30)  # 第 n 次失败后等 30 秒 × n
STALE_AFTER = timedelta(minutes=10)
# 单次执行的时限。必须比 STALE_AFTER 短，否则还在跑的任务会被别的 worker 当成中断的再跑一遍。
HANDLER_TIMEOUT = timedelta(minutes=9)

Handler = Callable[[AsyncSession, dict], Awaitable[None]]
FailureHook = Callable[[AsyncSession, dict, str], Awaitable[None]]
_registry: dict[str, Handler] = {}
_failure_hooks: dict[str, FailureHook] = {}


def job(name: str, *, on_failed: FailureHook | None = None) -> Callable[[Handler], Handler]:
    """登记后台任务处理函数。名字约定为 "<模块>.<动作>"，重名时报错。

    on_failed(db, payload, error)：任务最终失败（重试用完）时调用一次，用来把业务记录标为失败、
    通知用户等。它在独立事务里执行，正常返回后提交。
    """

    def decorator(fn: Handler) -> Handler:
        if name in _registry:
            raise ValueError(f"后台任务重名：{name}")
        _registry[name] = fn
        if on_failed is not None:
            _failure_hooks[name] = on_failed
        return fn

    return decorator


async def enqueue(
    db: AsyncSession,
    name: str,
    payload: dict,
    *,
    case_id: uuid.UUID | None = None,
    run_after: datetime | None = None,
) -> uuid.UUID:
    """入队。随调用方的事务提交：调用方回滚，任务也不会存在。"""
    if name not in _registry:
        raise ValueError(f"未登记的后台任务：{name}")
    row = Job(name=name, payload=payload, case_id=case_id, run_after=run_after or utcnow())
    db.add(row)
    await db.flush()
    return row.id


async def _claim() -> tuple[uuid.UUID, str, dict, int] | None:
    """取一条到期任务并标为 running。返回 None 表示没有可执行的任务。"""
    async with session_scope() as db:
        now = utcnow()
        due = or_(
            and_(Job.status == JobStatus.pending, Job.run_after <= now),
            and_(Job.status == JobStatus.running, Job.started_at < now - STALE_AFTER),
        )
        stmt = (
            select(Job)
            .where(due)
            .order_by(Job.run_after, Job.created_at)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        row = (await db.scalars(stmt)).first()
        if row is None:
            return None
        if row.attempts >= MAX_ATTEMPTS:
            # 只可能是停在 running 的任务：每次执行都没跑完（worker 被杀或卡死）。
            row.status = JobStatus.failed
            row.last_error = f"任务执行了 {row.attempts} 次都没有完成（worker 中断或超时）"
            return row.id, row.name, dict(row.payload), 0
        row.status = JobStatus.running
        row.started_at = now
        row.attempts += 1
        return row.id, row.name, dict(row.payload), row.attempts


async def _finish(job_id: uuid.UUID, attempt: int, error: str | None) -> bool:
    """写回执行结果。返回 True 表示任务就此最终失败。"""
    values: dict = {"last_error": error}
    if error is None:
        values["status"] = JobStatus.done
    elif attempt >= MAX_ATTEMPTS:
        values["status"] = JobStatus.failed
    else:
        values["status"] = JobStatus.pending
        values["run_after"] = utcnow() + RETRY_DELAY * attempt
    async with session_scope() as db:
        # 条件里带 attempts：如果任务已被判定超时并由别的 worker 重新取走，这里不覆盖它。
        result = await db.execute(
            update(Job)
            .where(Job.id == job_id, Job.status == JobStatus.running, Job.attempts == attempt)
            .values(**values, updated_at=utcnow())
        )
    return values["status"] == JobStatus.failed and result.rowcount == 1


async def _run_failure_hook(name: str, job_id: uuid.UUID, payload: dict, error: str) -> None:
    hook = _failure_hooks.get(name)
    if hook is None:
        return
    try:
        async with session_scope() as db:
            await hook(db, payload, error)
    except Exception:
        # 回调自己出错不能影响 worker；任务已经是 failed，这里只留日志。
        logger.exception("后台任务 %s（%s）的 on_failed 回调出错", name, job_id)


async def run_once() -> bool:
    """取一条到期任务执行。没有任务返回 False。"""
    claimed = await _claim()
    if claimed is None:
        return False
    job_id, name, payload, attempt = claimed
    if attempt == 0:
        # 已在 _claim 里标为 failed
        await _run_failure_hook(name, job_id, payload, "任务多次执行都没有完成")
        return True

    error: str | None = None
    handler = _registry.get(name)
    try:
        if handler is None:
            raise LookupError(f"未登记的后台任务：{name}")
        async with session_scope() as db:
            await asyncio.wait_for(handler(db, payload), HANDLER_TIMEOUT.total_seconds())
    except TimeoutError:
        logger.error("后台任务 %s（%s）第 %d 次执行超时", name, job_id, attempt)
        error = f"执行超时（超过 {int(HANDLER_TIMEOUT.total_seconds())} 秒）"
    except Exception as exc:
        log_exception(logger, f"后台任务 {name}（{job_id}）第 {attempt} 次执行失败", exc)
        error = describe_exception(exc)[:4000]
    if await _finish(job_id, attempt, error):
        await _run_failure_hook(name, job_id, payload, error or "")
    return True
