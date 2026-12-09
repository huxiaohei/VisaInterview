"""事实底稿的生成和读取。生成不调模型：按字段名把各材料已确认的值归到一起。"""

import unicodedata
import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import utcnow
from app.core.domain_models import Case, FactSheet, Material
from app.core.enums import FactBasis
from app.core.errors import AppError, not_found
from app.core.models import File
from app.facts.schemas import (
    SCHEMA_VERSION,
    Fact,
    FactSheetData,
    FactSource,
    FactValue,
    SourceMaterial,
)
from app.materials.catalog import DESCRIPTIVE_KEYS, FIELDS, PER_DOCUMENT_KEYS, type_label
from app.materials.service import PROCESSING, get_current_materials


def _norm(value: str) -> str:
    """判断两个值是否相同时用：不计全半角、大小写、空白和逗号（CHEN, MINGYUAN / 32,000）。
    除此之外的差别都算取值不同。"""
    text = unicodedata.normalize("NFKC", value).casefold()
    return "".join(text.replace(",", "").split())


def _kind(key: str) -> str:
    if key in PER_DOCUMENT_KEYS:
        return "per_document"
    # 清单之外的字段是模型自拟的，都按描述性对待
    return "exact" if key in FIELDS and key not in DESCRIPTIVE_KEYS else "descriptive"


def build_facts(materials: list[Material], filenames: dict[uuid.UUID, str]) -> list[Fact]:
    """把各材料的字段按字段名汇总。同一字段取值不同的全部保留。"""
    grouped: dict[str, dict[str, FactValue]] = {}
    labels: dict[str, str] = {}
    for m in materials:
        for f in m.extracted.get("fields", []):
            value = (f.get("value") or "").strip()
            if not value:
                continue
            key = f["key"]
            labels.setdefault(key, f.get("label") or key)
            source = FactSource(
                material_id=m.id,
                material_type=m.type,
                material_label=type_label(m.type),
                material_version=m.version,
                filename=filenames.get(m.file_id, ""),
                field_key=key,
                field_label=f.get("label") or key,
                value=value,
                evidence=f.get("evidence") or "",
            )
            values = grouped.setdefault(key, {})
            values.setdefault(_norm(value), FactValue(value=value, sources=[])).sources.append(
                source
            )

    # 先按字段清单的顺序，清单之外的排后面
    order = [k for k in FIELDS if k in grouped] + [k for k in grouped if k not in FIELDS]
    facts = []
    for key in order:
        values = list(grouped[key].values())
        label, group = FIELDS.get(key, (labels[key], "其他"))
        facts.append(
            Fact(
                key=key,
                label=label,
                group=group,
                values=values,
                conflict=len(values) > 1 and key not in PER_DOCUMENT_KEYS,
                kind=_kind(key),
            )
        )
    return facts


def to_data(sheet: FactSheet) -> FactSheetData:
    return FactSheetData(
        id=sheet.id,
        case_id=sheet.case_id,
        version=sheet.version,
        basis=sheet.basis,
        created_at=sheet.created_at,
        confirmed_at=sheet.confirmed_at,
        facts=sheet.facts.get("facts", []),
        materials=sheet.facts.get("materials", []),
    )


async def _latest_row(db: AsyncSession, case_id: uuid.UUID) -> FactSheet | None:
    stmt = (
        select(FactSheet)
        .where(FactSheet.case_id == case_id)
        .order_by(FactSheet.version.desc())
        .limit(1)
    )
    return (await db.scalars(stmt)).first()


async def get_latest_fact_sheet(db: AsyncSession, case_id: uuid.UUID) -> FactSheetData | None:
    """该个案最新一版事实底稿；还没生成过返回 None。其他模块读底稿的入口。"""
    sheet = await _latest_row(db, case_id)
    return to_data(sheet) if sheet is not None else None


async def is_stale(db: AsyncSession, data: FactSheetData) -> bool:
    """底稿生成之后材料有没有变过（增、删、换、改）。只对基于材料的底稿有意义。"""
    if data.basis != FactBasis.materials:
        return False
    materials = await get_current_materials(db, data.case_id)
    if {m.id for m in materials} != {m.material_id for m in data.materials}:
        return True
    return any(m.updated_at > data.created_at for m in materials)


async def generate_fact_sheet(db: AsyncSession, case_id: uuid.UUID) -> FactSheetData:
    """根据当前已确认的材料生成新一版底稿。材料没有全部确认时报 409。"""
    if await db.get(Case, case_id) is None:
        raise not_found("个案不存在")
    materials = await get_current_materials(db, case_id)
    if not materials:
        raise AppError(409, "conflict", "还没有上传材料，无法生成事实底稿")
    if any(m.extracted.get("status") == PROCESSING for m in materials):
        raise AppError(409, "conflict", "还有材料在识别中，请等识别完成并确认后再生成")
    files = (
        await db.scalars(select(File).where(File.id.in_([m.file_id for m in materials])))
    ).all()
    filenames = {f.id: f.filename for f in files}
    pending = [m for m in materials if m.confirmed_at is None]
    if pending:
        names = "、".join(f"《{filenames.get(m.file_id, '')}》" for m in pending[:5])
        more = " 等" if len(pending) > 5 else ""
        raise AppError(
            409, "conflict", f"还有 {len(pending)} 份材料没有确认：{names}{more}。请先逐份确认"
        )

    last = await db.scalar(select(func.max(FactSheet.version)).where(FactSheet.case_id == case_id))
    facts = build_facts(materials, filenames)
    sources = [
        SourceMaterial(
            material_id=m.id,
            type=m.type,
            type_label=type_label(m.type),
            version=m.version,
            filename=filenames.get(m.file_id, ""),
        )
        for m in materials
    ]
    now = utcnow()
    sheet = FactSheet(
        case_id=case_id,
        version=(last or 0) + 1,
        basis=FactBasis.materials,
        facts={
            "schema_version": SCHEMA_VERSION,
            "facts": [f.model_dump(mode="json") for f in facts],
            "materials": [s.model_dump(mode="json") for s in sources],
        },
        # 输入都是人逐项确认过的，所以生成即视为已确认
        confirmed_at=now,
        created_at=now,
    )
    db.add(sheet)
    await db.flush()
    return to_data(sheet)
