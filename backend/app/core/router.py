"""核心接口：/api/files /api/notifications。不需要登录。"""

import uuid
from datetime import datetime
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Form, Response, UploadFile
from pydantic import BaseModel, ConfigDict
from sqlalchemy import func, select

from app.core.db import DbSession, utcnow
from app.core.errors import not_found
from app.core.files import read_file, save_upload
from app.core.models import Notification
from app.core.schemas import Page

router = APIRouter()

# ---------- 文件 ----------

files = APIRouter(prefix="/files", tags=["files"])

_INLINE_TYPES = {"application/pdf", "image/jpeg", "image/png"}


class FileOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    filename: str
    content_type: str
    size: int


@files.post("", status_code=201)
async def upload_file(
    file: UploadFile,
    db: DbSession,
    case_id: Annotated[uuid.UUID | None, Form()] = None,
) -> FileOut:
    saved = await save_upload(db, file, case_id=case_id)
    return FileOut.model_validate(saved)


@files.get("/{file_id}/content", response_class=Response)
async def download_file(file_id: uuid.UUID, db: DbSession) -> Response:
    file, data = await read_file(db, file_id)
    disposition = "inline" if file.content_type in _INLINE_TYPES else "attachment"
    return Response(
        content=data,
        media_type=file.content_type,
        headers={
            "Content-Disposition": f"{disposition}; filename*=UTF-8''{quote(file.filename)}",
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


# ---------- 通知 ----------

notifications = APIRouter(prefix="/notifications", tags=["notifications"])


class NotificationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    kind: str
    title: str
    body: str
    link: str | None
    case_id: uuid.UUID | None
    read_at: datetime | None
    created_at: datetime


class NotificationPage(Page[NotificationOut]):
    unread_count: int


@notifications.get("")
async def list_notifications(
    db: DbSession, unread: bool = False, limit: int = 50
) -> NotificationPage:
    is_unread = Notification.read_at.is_(None)
    where = (is_unread,) if unread else ()
    count = select(func.count()).select_from(Notification)
    rows = await db.scalars(
        select(Notification)
        .where(*where)
        .order_by(Notification.created_at.desc())
        .limit(max(1, min(limit, 200)))
    )
    return NotificationPage(
        items=[NotificationOut.model_validate(n) for n in rows],
        total=await db.scalar(count.where(*where)) or 0,
        unread_count=await db.scalar(count.where(is_unread)) or 0,
    )


@notifications.post("/{notification_id}/read", status_code=204)
async def mark_notification_read(notification_id: uuid.UUID, db: DbSession) -> None:
    n = await db.get(Notification, notification_id)
    if n is None:
        raise not_found("通知不存在")
    if n.read_at is None:
        n.read_at = utcnow()


router.include_router(notifications)
router.include_router(files)
