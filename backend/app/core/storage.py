"""文件存储层。开发用本地磁盘；生产的对象存储（E2）实现同一个 Storage 协议即可。"""

import asyncio
import re
import uuid
from pathlib import Path
from typing import Protocol

from app.core.config import BACKEND_DIR, get_settings


class Storage(Protocol):
    async def put(self, data: bytes) -> str:
        """保存内容，返回存储键。键由存储层生成，与原文件名无关。"""
        ...

    async def get(self, key: str) -> bytes: ...

    async def delete(self, key: str) -> None: ...


_KEY_RE = re.compile(r"^[0-9a-f]{32}$")


class LocalStorage:
    def __init__(self, root: Path):
        self.root = Path(root).resolve()

    def _path(self, key: str) -> Path:
        if not _KEY_RE.match(key):
            raise ValueError(f"非法的存储键：{key!r}")
        return self.root / key[:2] / key

    async def put(self, data: bytes) -> str:
        key = uuid.uuid4().hex
        path = self._path(key)

        def _write() -> None:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)

        await asyncio.to_thread(_write)
        return key

    async def get(self, key: str) -> bytes:
        return await asyncio.to_thread(self._path(key).read_bytes)

    async def delete(self, key: str) -> None:
        await asyncio.to_thread(self._path(key).unlink, True)


def get_storage() -> Storage:
    root = Path(get_settings().STORAGE_DIR)
    if not root.is_absolute():
        root = BACKEND_DIR / root
    return LocalStorage(root)
