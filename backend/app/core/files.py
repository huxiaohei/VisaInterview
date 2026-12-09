"""文件的唯一入口：save_upload / save_bytes / read_file / delete_file。各模块不要直接碰存储层。"""

import hashlib
import re
import uuid
from pathlib import PurePosixPath

from fastapi import UploadFile
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.domain_models import Case
from app.core.errors import AppError, not_found
from app.core.models import File
from app.core.storage import get_storage

# 扩展名 → MIME。存进库里的 content_type 由扩展名决定，不信任浏览器报的类型。
ALLOWED_CONTENT_TYPES: dict[str, str] = {
    ".pdf": "application/pdf",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".doc": "application/msword",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xls": "application/vnd.ms-excel",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}

_OLE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_ZIP = b"PK\x03\x04"
_MAGIC: dict[str, bytes] = {
    ".pdf": b"%PDF-",
    ".jpg": b"\xff\xd8\xff",
    ".jpeg": b"\xff\xd8\xff",
    ".png": b"\x89PNG\r\n\x1a\n",
    ".doc": _OLE,
    ".xls": _OLE,
    ".docx": _ZIP,
    ".xlsx": _ZIP,
}

_CHUNK = 1024 * 1024

# save_bytes 收的类型（系统自己生成的文件，如模拟面签的录音）→ 文件头。
# 和用户上传的 ALLOWED_CONTENT_TYPES 分开：页面上的上传入口仍然不收这些类型。
GENERATED_CONTENT_TYPES: dict[str, bytes] = {
    "audio/wav": b"RIFF",
}


def _file_not_found() -> AppError:
    return not_found("文件不存在")


def safe_filename(raw: str | None) -> str:
    """只保留文件名本身（去掉任何目录部分和控制字符）。仅用于显示和下载时的文件名。"""
    name = PurePosixPath((raw or "").replace("\\", "/")).name
    name = re.sub(r"[\x00-\x1f\x7f]", "", name).strip()
    return name[-200:] or "未命名"


async def save_upload(
    db: AsyncSession, upload: UploadFile, *, case_id: uuid.UUID | None = None
) -> File:
    """检查类型和大小后保存上传的文件。case_id 不为空时文件归属该个案。"""
    settings = get_settings()
    if case_id is not None and await db.get(Case, case_id) is None:
        raise not_found("个案不存在")

    filename = safe_filename(upload.filename)
    ext = PurePosixPath(filename).suffix.lower()
    if ext not in ALLOWED_CONTENT_TYPES:
        raise AppError(
            415, "unsupported_file_type", "不支持的文件类型，仅支持 PDF、JPG、PNG、Word、Excel"
        )

    limit = settings.MAX_UPLOAD_MB * 1024 * 1024
    chunks: list[bytes] = []
    size = 0
    while chunk := await upload.read(_CHUNK):
        size += len(chunk)
        if size > limit:
            raise AppError(413, "file_too_large", f"文件大小超过 {settings.MAX_UPLOAD_MB}MB 限制")
        chunks.append(chunk)
    data = b"".join(chunks)
    if not data:
        raise AppError(400, "empty_file", "文件为空")
    if not data.startswith(_MAGIC[ext]):
        raise AppError(415, "unsupported_file_type", "文件内容与扩展名不符，请确认文件没有损坏")

    key = await get_storage().put(data)
    file = File(
        storage_key=key,
        filename=filename,
        content_type=ALLOWED_CONTENT_TYPES[ext],
        size=size,
        sha256=hashlib.sha256(data).hexdigest(),
        case_id=case_id,
    )
    db.add(file)
    await db.flush()
    return file


async def save_bytes(
    db: AsyncSession,
    data: bytes,
    *,
    filename: str,
    content_type: str,
    case_id: uuid.UUID | None = None,
) -> File:
    """保存系统自己生成的一段内容（不是用户上传的）。

    类型只收 GENERATED_CONTENT_TYPES 里的，大小上限和上传一样（MAX_UPLOAD_MB）。
    文件名只用于显示和下载，不参与存储路径。case_id 不为空时文件归属该个案。
    """
    settings = get_settings()
    magic = GENERATED_CONTENT_TYPES.get(content_type)
    if magic is None:
        raise AppError(415, "unsupported_file_type", "不支持的文件类型")
    if not data:
        raise AppError(400, "empty_file", "文件为空")
    if len(data) > settings.MAX_UPLOAD_MB * 1024 * 1024:
        raise AppError(413, "file_too_large", f"文件大小超过 {settings.MAX_UPLOAD_MB}MB 限制")
    if not data.startswith(magic):
        raise AppError(415, "unsupported_file_type", "文件内容与类型不符")
    if case_id is not None and await db.get(Case, case_id) is None:
        raise not_found("个案不存在")

    key = await get_storage().put(data)
    file = File(
        storage_key=key,
        filename=safe_filename(filename),
        content_type=content_type,
        size=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        case_id=case_id,
    )
    db.add(file)
    await db.flush()
    return file


async def read_file(db: AsyncSession, file_id: uuid.UUID) -> tuple[File, bytes]:
    """读文件的记录和内容。不存在返回 404。"""
    file = await db.get(File, file_id)
    if file is None:
        raise _file_not_found()
    data = await get_storage().get(file.storage_key)
    return file, data


async def delete_file(db: AsyncSession, file: File) -> None:
    """删除存储内容和记录。"""
    await get_storage().delete(file.storage_key)
    await db.delete(file)
    await db.flush()
