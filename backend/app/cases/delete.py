"""删除个案：连同它在各模块里的全部数据和上传的原文件一起删掉。

按表结构自动找：凡是有 case_id 列的表按个案删；只挂在面试场次下面（没有 case_id）的表按场次删。
以后新增的表只要带 case_id 或挂在场次下，不用改这里。
模型调用记录（llm_calls）只有用量和费用，不含内容，留着做费用统计。
"""

import uuid

from sqlalchemy import delete, func, select, union
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import Base
from app.core.domain_models import Case, InterviewSession, Material
from app.core.enums import JobStatus
from app.core.errors import AppError
from app.core.models import File, Job
from app.core.storage import get_storage

# 不按个案删的表：个案本身最后删；文件要先拿到存储键再删；模型调用记录保留。
_SKIP = {"cases", "files", "llm_calls"}


async def delete_case(db: AsyncSession, case: Case) -> None:
    running = await db.scalar(
        select(func.count())
        .select_from(Job)
        .where(Job.case_id == case.id, Job.status == JobStatus.running)
    )
    if running:
        raise AppError(409, "conflict", "这个个案还有任务正在处理中，请等处理完再删除")

    # 先记下要删的文件：归属个案的，加上材料和录音引用的（老数据可能没填 case_id）
    file_ids = select(File.id).where(
        File.id.in_(
            union(
                select(File.id).where(File.case_id == case.id),
                select(Material.file_id).where(Material.case_id == case.id),
                select(InterviewSession.recording_file_id).where(
                    InterviewSession.case_id == case.id,
                    InterviewSession.recording_file_id.is_not(None),
                ),
            )
        )
    )
    files = (await db.execute(select(File.id, File.storage_key).where(File.id.in_(file_ids)))).all()

    session_ids = select(InterviewSession.id).where(InterviewSession.case_id == case.id)
    # 倒序遍历：引用别人的表先删，被引用的后删
    for table in reversed(Base.metadata.sorted_tables):
        if table.name in _SKIP:
            continue
        if "case_id" in table.c:
            await db.execute(delete(table).where(table.c.case_id == case.id))
            continue
        for fk in table.foreign_keys:
            if fk.column.table.name == InterviewSession.__tablename__:
                await db.execute(delete(table).where(fk.parent.in_(session_ids)))

    ids: list[uuid.UUID] = [f.id for f in files]
    if ids:
        await db.execute(delete(File).where(File.id.in_(ids)))
    await db.delete(case)
    await db.flush()

    # 数据库里的记录都删掉之后再删原文件
    storage = get_storage()
    for f in files:
        await storage.delete(f.storage_key)
