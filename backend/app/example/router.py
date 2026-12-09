"""接口。前缀是模块名，由 create_app 挂到 /api 下，所以完整路径是 /api/example/...。"""

import uuid

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict

from app.core.db import DbSession
from app.core.errors import AppError, not_found
from app.core.files import read_file
from app.core.jobs import enqueue
from app.example.jobs import SUMMARIZE_JOB
from app.example.models import ExampleRun

router = APIRouter(prefix="/example", tags=["example"])

SUPPORTED_TYPES = {"application/pdf", "image/jpeg", "image/png"}


class RunCreate(BaseModel):
    file_id: uuid.UUID


class RunCreated(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    status: str


class RunOut(RunCreated):
    summary: str | None


@router.post("/runs", status_code=201)
async def create_run(body: RunCreate, db: DbSession) -> RunCreated:
    # 文件一律经 read_file 取：不存在时它返回 404。
    file, _ = await read_file(db, body.file_id)
    if file.content_type not in SUPPORTED_TYPES:
        raise AppError(415, "unsupported_file_type", "示范功能只支持 PDF 和图片")
    run = ExampleRun(file_id=file.id)
    db.add(run)
    await db.flush()
    # 入队和建记录在同一个事务里：接口正常返回时一起提交，出错时一起回滚。
    await enqueue(db, SUMMARIZE_JOB, {"run_id": str(run.id)})
    return RunCreated.model_validate(run)


@router.get("/runs/{run_id}")
async def get_run(run_id: uuid.UUID, db: DbSession) -> RunOut:
    run = await db.get(ExampleRun, run_id)
    if run is None:
        raise not_found("记录不存在")
    return RunOut.model_validate(run)
