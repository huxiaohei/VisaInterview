"""基于 DS-160 的事实底稿：DS-160 核对（app.ds160）在申请人确认属实后调这里写入。

service.py 里已有的函数没有改动。这里新增三个：

- create_ds160_fact_sheet   写一版基于 DS-160 的底稿
- get_latest_fact_sheet_of  取某一种依据（基于材料 / 基于 DS-160）的最新一版
- get_fact_sheet            按 ID 取某一版
"""

import uuid
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import utcnow
from app.core.domain_models import Case, FactSheet
from app.core.enums import FactBasis
from app.core.errors import not_found
from app.facts.schemas import SCHEMA_VERSION, Fact, FactSheetData, FactSource, FactValue
from app.facts.service import _kind, to_data
from app.materials.catalog import FIELDS

DS160_TYPE = "ds160"  # 出处是 DS-160 的事实，FactSource.material_type 记这个
DS160_LABEL = "DS-160"
DS160_GROUP = "DS-160 其他栏目"  # 字段清单之外的栏目（父母姓名、安全问题等）归到这一组


@dataclass
class Ds160Entry:
    """DS-160 上的一栏。"""

    key: str  # 字段清单里的 key；清单之外的栏目是自拟的名字
    label: str  # 表上的栏目名（英文）
    value: str  # 表上填的内容，原样
    label_zh: str = ""  # 栏目的中文名；清单之外的栏目用它做事实的名称
    section: str = ""  # 表上所在的部分


async def get_fact_sheet(db: AsyncSession, sheet_id: uuid.UUID) -> FactSheetData | None:
    """按 ID 取某一版事实底稿；不存在返回 None。"""
    sheet = await db.get(FactSheet, sheet_id)
    return to_data(sheet) if sheet is not None else None


async def get_latest_fact_sheet_of(
    db: AsyncSession, case_id: uuid.UUID, basis: FactBasis
) -> FactSheetData | None:
    """该个案某一种依据的最新一版事实底稿；没有返回 None。

    DS-160 核对要拿表上的内容和"基于原始材料"的底稿比：确认过一次之后，get_latest_fact_sheet
    返回的已经是基于 DS-160 的版本，不能再拿它当对照。
    """
    stmt = (
        select(FactSheet)
        .where(FactSheet.case_id == case_id, FactSheet.basis == basis)
        .order_by(FactSheet.version.desc())
        .limit(1)
    )
    sheet = (await db.scalars(stmt)).first()
    return to_data(sheet) if sheet is not None else None


def _blank_on_form(value: str) -> bool:
    """表上这一栏算不算没填。勾了 "Does Not Apply" 的也算。"""
    return value.strip().casefold() in ("", "does not apply", "none", "n/a", "na")


async def create_ds160_fact_sheet(
    db: AsyncSession,
    case_id: uuid.UUID,
    *,
    entries: list[Ds160Entry],
    source_id: uuid.UUID,
    source_version: int,
    filename: str,
) -> FactSheetData:
    """申请人确认 DS-160 属实后，写一版基于 DS-160 的事实底稿（version 取现有最大值 +1）。

    - 表上填了的栏目：以表上的为准，一个字段一个值，出处记 DS-160（material_type="ds160"，
      material_id 是那次核对的 ID，field_label 是表上的栏目名，evidence 是表上所在的部分）。
    - 表上没有、或者没填的字段（职位的中文名、行程细节、文件是否盖章等）：沿用基于原始材料的
      最新一版底稿里的事实，原样保留（包括材料之间取值不同的标注）。
    - materials 沿用那一版记下的材料清单。

    之后 get_latest_fact_sheet 返回的就是这一版。不改个案状态，由调用方决定。
    """
    if await db.get(Case, case_id) is None:
        raise not_found("个案不存在")

    facts: dict[str, Fact] = {}
    for entry in entries:
        value = entry.value.strip()
        if _blank_on_form(value) or not entry.key.strip():
            continue
        key, n = entry.key.strip(), 2
        while key in facts:  # 同名的栏目各占一条，不互相覆盖
            key, n = f"{entry.key.strip()}_{n}", n + 1
        if key in FIELDS:
            label, group = FIELDS[key]
        else:
            label, group = entry.label_zh.strip() or entry.label, DS160_GROUP
        source = FactSource(
            material_id=source_id,
            material_type=DS160_TYPE,
            material_label=DS160_LABEL,
            material_version=source_version,
            filename=filename,
            field_key=key,
            field_label=entry.label,
            value=value,
            evidence=entry.section,
        )
        facts[key] = Fact(
            key=key,
            label=label,
            group=group,
            values=[FactValue(value=value, sources=[source])],
            conflict=False,
            kind=_kind(key),
        )

    # 表上没有的字段沿用材料的事实：取基于材料的最新一版。
    # 之前如果已经有过基于 DS-160 的版本，它里面出自旧 DS-160 的事实不带过来。
    base = await get_latest_fact_sheet_of(db, case_id, FactBasis.materials)
    for fact in base.facts if base is not None else []:
        facts.setdefault(fact.key, fact)

    order = {key: i for i, key in enumerate(FIELDS)}
    ordered = sorted(facts.values(), key=lambda f: order.get(f.key, len(order)))
    last = await db.scalar(select(func.max(FactSheet.version)).where(FactSheet.case_id == case_id))
    now = utcnow()
    sheet = FactSheet(
        case_id=case_id,
        version=(last or 0) + 1,
        basis=FactBasis.ds160,
        facts={
            "schema_version": SCHEMA_VERSION,
            "facts": [f.model_dump(mode="json") for f in ordered],
            "materials": [m.model_dump(mode="json") for m in (base.materials if base else [])],
        },
        confirmed_at=now,  # 申请人点了"已阅读并确认属实"才会写这一版
        created_at=now,
    )
    db.add(sheet)
    await db.flush()
    return to_data(sheet)
