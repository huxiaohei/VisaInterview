"""测试里用到的常量和小工具。夹具在 conftest.py。"""

import subprocess
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]


def run_alembic(*args: str) -> subprocess.CompletedProcess:
    """在子进程里跑 alembic（它自己要开事件循环，不能在测试的循环里跑）。"""
    return subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=BACKEND_DIR,
        capture_output=True,
        text=True,
    )


def autogenerate_diff() -> list[str]:
    """迁移升到最新后，模型与数据库之间的差异。没有差异返回空列表。"""
    result = run_alembic("check")
    if result.returncode == 0:
        return []
    return (result.stdout + result.stderr).strip().splitlines()


NEW_USER = {
    "email": "new.user@example.com",
    "name": "新用户",
    "department": "市场部",
    "position": "经理",
    "role": "applicant",
    "password": "pw-12345678",
}

# 一个最小但格式正确的 PDF（上传时会校验文件头）。
PDF_BYTES = (
    b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
    b"2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n"
    b"3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 200 200]>>endobj\n"
    b"trailer<</Root 1 0 R>>\n%%EOF\n"
)
PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32


async def count_jobs(db, name: str) -> int:
    from sqlalchemy import func, select

    from app.core.models import Job

    return await db.scalar(select(func.count()).select_from(Job).where(Job.name == name)) or 0


async def latest_job(db, name: str):
    from sqlalchemy import select

    from app.core.models import Job

    stmt = select(Job).where(Job.name == name).order_by(Job.created_at.desc()).limit(1)
    job = (await db.scalars(stmt)).first()
    if job is not None:
        await db.refresh(job)
    return job
