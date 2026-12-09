"""初始条目的导入。可以重复执行：

    cd backend && uv run python -m app.knowledge.seed

数据在 seed_data/ 下的两个 TOML 文件里，每条有一个不变的 key。规则：

- key 没导入过：新建条目（政策条目一律未核实）。
- key 导入过、数据文件没变：跳过。
- key 导入过、数据文件改了：只有条目还是上次导入时的样子、且未核实时才跟着更新；
  用户改过、核实过或删掉的条目一律不动。
"""

import asyncio
import hashlib
import json
import tomllib
import uuid
from pathlib import Path

from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import session_scope
from app.core.domain_models import CompanyEntry, PolicyEntry
from app.knowledge import service
from app.knowledge.constants import CompanyEntryType, PolicyCategory
from app.knowledge.models import KnowledgeSeedRecord

SEED_DIR = Path(__file__).parent / "seed_data"

# 初始政策条目只能出自这些官方网站（PRD 6.8、附录 C）。
OFFICIAL_HOSTS = frozenset(
    {
        "travel.state.gov",  # 美国国务院领事事务局
        "china.usembassy-china.org.cn",  # 美国驻华使领馆
        "www.ustraveldocs.com",  # 官方签证信息与预约网站
        "ustraveldocs.com",
        "www.evus.gov",  # EVUS 官网
        "evus.gov",
        "www.cbp.gov",  # 美国海关与边境保护局（EVUS 的主管机构）
    }
)


class CompanySeed(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str
    type: CompanyEntryType
    title: str
    content_zh: str = ""
    content_en: str = ""

    def fields(self) -> dict[str, str]:
        return {
            "type": self.type.value,
            "title": self.title.strip(),
            "content_zh": self.content_zh.strip(),
            "content_en": self.content_en.strip(),
        }


class PolicySeed(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str
    category: PolicyCategory
    content: str
    source_url: str

    def fields(self) -> dict[str, str]:
        return {
            "category": self.category.value,
            "content": self.content.strip(),
            "source_url": self.source_url.strip(),
        }


class ImportResult(BaseModel):
    created: int = 0
    updated: int = 0
    skipped: int = 0


def load_seed() -> tuple[list[CompanySeed], list[PolicySeed]]:
    """读数据文件。格式不对（缺字段、类别写错、多了字段）会直接报错。"""
    company = tomllib.loads((SEED_DIR / "company_entries.toml").read_text(encoding="utf-8"))
    policy = tomllib.loads((SEED_DIR / "policy_entries.toml").read_text(encoding="utf-8"))
    return (
        [CompanySeed.model_validate(e) for e in company.get("entries", [])],
        [PolicySeed.model_validate(e) for e in policy.get("entries", [])],
    )


def _fingerprint(fields: dict[str, str]) -> str:
    raw = json.dumps(fields, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _current_fields(entry: CompanyEntry | PolicyEntry) -> dict[str, str]:
    if isinstance(entry, CompanyEntry):
        return {
            "type": entry.type,
            "title": entry.title,
            "content_zh": entry.content_zh,
            "content_en": entry.content_en,
        }
    return {"category": entry.category, "content": entry.content, "source_url": entry.source_url}


async def import_seed(
    db: AsyncSession,
    *,
    company: list[CompanySeed] | None = None,
    policy: list[PolicySeed] | None = None,
) -> ImportResult:
    """导入初始条目。不传 company / policy 时用数据文件里的。不提交事务。"""
    if company is None or policy is None:
        file_company, file_policy = load_seed()
        company = file_company if company is None else company
        policy = file_policy if policy is None else policy

    records = {r.key: r for r in await db.scalars(select(KnowledgeSeedRecord))}
    result = ImportResult()
    for seed in [*company, *policy]:
        is_policy = isinstance(seed, PolicySeed)
        fields = seed.fields()
        fingerprint = _fingerprint(fields)
        record = records.get(seed.key)

        if record is None:
            if is_policy:
                entry = await service.create_policy_entry(db, **fields)
            else:
                entry = await service.create_company_entry(db, **fields)
            db.add(
                KnowledgeSeedRecord(
                    key=seed.key,
                    kind="policy" if is_policy else "company",
                    entry_id=str(entry.id),
                    fingerprint=fingerprint,
                )
            )
            result.created += 1
            continue

        if record.fingerprint == fingerprint:
            result.skipped += 1
            continue

        # 数据文件改过。只有条目没被人动过才跟着更新。
        entry = await db.get(PolicyEntry if is_policy else CompanyEntry, uuid.UUID(record.entry_id))
        untouched = (
            entry is not None
            and _fingerprint(_current_fields(entry)) == record.fingerprint
            and getattr(entry, "verified_at", None) is None
        )
        if not untouched:
            result.skipped += 1
            continue
        if is_policy:
            await service.update_policy_entry(db, entry.id, **fields)
        else:
            await service.update_company_entry(db, entry.id, **fields)
        record.fingerprint = fingerprint
        result.updated += 1

    await db.flush()
    return result


async def _main() -> None:
    async with session_scope() as db:
        result = await import_seed(db)
    print(  # noqa: T201
        f"初始条目导入完成：新建 {result.created} 条，更新 {result.updated} 条，"
        f"跳过 {result.skipped} 条（已导入过，或已被修改、核实、删除）。"
    )


if __name__ == "__main__":
    asyncio.run(_main())
