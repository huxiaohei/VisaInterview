"""资料库的读写。

给其他模块用的只有两个查询函数：get_company_entries、get_policy_entries。
其余函数是本模块的接口和导入脚本用的。

这里的函数都不提交事务（见 CLAUDE.md 第 7 条），由调用方的会话提交。
"""

import uuid
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import utcnow
from app.core.domain_models import CompanyEntry, PolicyEntry
from app.core.enums import EntryStatus
from app.core.errors import AppError, not_found
from app.knowledge.constants import CompanyEntryType, PolicyCategory

_COMPANY_ORDER = {t.value: i for i, t in enumerate(CompanyEntryType)}
_POLICY_ORDER = {c.value: i for i, c in enumerate(PolicyCategory)}


def _invalid(message: str) -> AppError:
    return AppError(422, "validation_error", message)


# ---------- 给其他模块用的查询 ----------


async def get_company_entries(
    db: AsyncSession, *, type: CompanyEntryType | None = None
) -> list[CompanyEntry]:
    """取公司资料。不给 type 时返回全部，按类型的固定顺序排，同类型按录入先后。"""
    stmt = select(CompanyEntry).order_by(CompanyEntry.created_at, CompanyEntry.id)
    if type is not None:
        stmt = stmt.where(CompanyEntry.type == CompanyEntryType(type).value)
    entries = list(await db.scalars(stmt))
    entries.sort(key=lambda e: _COMPANY_ORDER.get(e.type, len(_COMPANY_ORDER)))
    return entries


async def get_policy_entries(
    db: AsyncSession,
    *,
    category: PolicyCategory | None = None,
    include_unverified: bool = False,
) -> list[PolicyEntry]:
    """取政策条目。默认只返回已核实的（verified_at 不为空）。

    交给模型当依据的条目必须用默认值；include_unverified=True 只给维护页面这类
    需要看到全部条目的地方用。按类别的固定顺序排，同类别按录入先后。
    """
    stmt = select(PolicyEntry).order_by(PolicyEntry.created_at, PolicyEntry.id)
    if category is not None:
        stmt = stmt.where(PolicyEntry.category == PolicyCategory(category).value)
    if not include_unverified:
        stmt = stmt.where(PolicyEntry.verified_at.is_not(None))
    entries = list(await db.scalars(stmt))
    entries.sort(key=lambda e: _POLICY_ORDER.get(e.category, len(_POLICY_ORDER)))
    return entries


# ---------- 校验 ----------


def clean_source_url(value: str) -> str:
    """来源链接必须是带域名的 http/https 网址；不合法时报错，合法时返回去掉首尾空白的值。"""
    url = value.strip()
    if not url:
        raise _invalid("来源链接必须填写：政策条目要能追溯到官方原文")
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
    except ValueError:
        host, parts = "", None
    ok = (
        parts is not None
        and parts.scheme in ("http", "https")
        and "." in host.strip(".")
        and not any(ch.isspace() for ch in url)
    )
    if not ok:
        raise _invalid("来源链接不是合法网址，应以 http:// 或 https:// 开头并带域名")
    return url


def _required(value: str, name: str) -> str:
    text = value.strip()
    if not text:
        raise _invalid(f"{name}不能为空")
    return text


# ---------- 公司资料 ----------


async def create_company_entry(
    db: AsyncSession,
    *,
    type: CompanyEntryType,
    title: str,
    content_zh: str = "",
    content_en: str = "",
) -> CompanyEntry:
    entry = CompanyEntry(
        type=CompanyEntryType(type).value,
        title=_required(title, "标题"),
        content_zh=content_zh.strip(),
        content_en=content_en.strip(),
    )
    db.add(entry)
    await db.flush()
    return entry


async def update_company_entry(
    db: AsyncSession,
    entry_id: uuid.UUID,
    *,
    type: CompanyEntryType,
    title: str,
    content_zh: str = "",
    content_en: str = "",
) -> CompanyEntry:
    entry = await _get_company_entry(db, entry_id)
    entry.type = CompanyEntryType(type).value
    entry.title = _required(title, "标题")
    entry.content_zh = content_zh.strip()
    entry.content_en = content_en.strip()
    await db.flush()
    return entry


async def delete_company_entry(db: AsyncSession, entry_id: uuid.UUID) -> None:
    await db.delete(await _get_company_entry(db, entry_id))
    await db.flush()


async def _get_company_entry(db: AsyncSession, entry_id: uuid.UUID) -> CompanyEntry:
    entry = await db.get(CompanyEntry, entry_id)
    if entry is None:
        raise not_found("公司资料条目不存在")
    return entry


# ---------- 政策条目 ----------


async def create_policy_entry(
    db: AsyncSession, *, category: PolicyCategory, content: str, source_url: str
) -> PolicyEntry:
    """新建的政策条目一律是未核实的。"""
    entry = PolicyEntry(
        category=PolicyCategory(category).value,
        content=_required(content, "内容"),
        source_url=clean_source_url(source_url),
        verified_at=None,
        # 这一版没有审核流程，保存即生效；能不能当依据只看 verified_at。
        status=EntryStatus.active,
    )
    db.add(entry)
    await db.flush()
    return entry


async def update_policy_entry(
    db: AsyncSession,
    entry_id: uuid.UUID,
    *,
    category: PolicyCategory,
    content: str,
    source_url: str,
) -> PolicyEntry:
    """内容或来源链接变了，条目自动变回未核实；只改类别不影响核实状态。"""
    entry = await _get_policy_entry(db, entry_id)
    new_content = _required(content, "内容")
    new_url = clean_source_url(source_url)
    if new_content != entry.content or new_url != entry.source_url:
        entry.verified_at = None
    entry.category = PolicyCategory(category).value
    entry.content = new_content
    entry.source_url = new_url
    await db.flush()
    return entry


async def verify_policy_entry(db: AsyncSession, entry_id: uuid.UUID) -> PolicyEntry:
    """标为已核实：核实日期记为现在。"""
    entry = await _get_policy_entry(db, entry_id)
    entry.verified_at = utcnow()
    await db.flush()
    return entry


async def delete_policy_entry(db: AsyncSession, entry_id: uuid.UUID) -> None:
    await db.delete(await _get_policy_entry(db, entry_id))
    await db.flush()


async def _get_policy_entry(db: AsyncSession, entry_id: uuid.UUID) -> PolicyEntry:
    entry = await db.get(PolicyEntry, entry_id)
    if entry is None:
        raise not_found("政策条目不存在")
    return entry
