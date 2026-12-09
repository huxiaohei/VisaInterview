"""材料的读写辅助。其他模块读材料用这里的 get_current_materials。

materials.extracted 的结构（本模块定义，都在这一个 JSON 里，没有给表加列）：

    {
      "status": "processing" | "ready" | "failed",
      "error": 失败原因（给用户看的中文）或 null,
      "type_source": "model"（模型判断）| "manual"（人改的）| "inherited"（替换时沿用旧版本的）,
      "type_confidence": "high" | "low" | null,
      "summary": 一句话说明这是什么文件,
      "text": 文件的全文（Word、Excel 是取出来的文字，扫描件是模型的转写）,
      "llm_call_id": 对应 llm_calls 的 id 或 null,
      "fields": [
        {"key": 字段名, "label": 中文名, "value": 当前值（人可改）, "model_value": 模型抽出的原值,
         "confidence": "high" | "low" | "none"（模型没识别到）, "evidence": 原文片段,
         "confirmed": 是否已确认}
      ]
    }
"""

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.core.domain_models import Material
from app.materials.catalog import TYPES, field_label

PROCESSING = "processing"
READY = "ready"
FAILED = "failed"


def current_materials_stmt(case_id: uuid.UUID):
    """该个案每份材料的最新版本（没有被别的版本替换掉的），按上传时间排。"""
    newer = aliased(Material)
    return (
        select(Material)
        .where(
            Material.case_id == case_id,
            ~select(newer.id).where(newer.supersedes_id == Material.id).exists(),
        )
        .order_by(Material.created_at, Material.id)
    )


async def get_current_materials(db: AsyncSession, case_id: uuid.UUID) -> list[Material]:
    """该个案每份材料的最新版本。字段和原文在 material.extracted 里（结构见本文件开头）。"""
    return list((await db.scalars(current_materials_stmt(case_id))).all())


async def is_current(db: AsyncSession, material: Material) -> bool:
    newer = await db.scalar(select(Material.id).where(Material.supersedes_id == material.id))
    return newer is None


async def version_chain(db: AsyncSession, material: Material) -> list[Material]:
    """这份材料的全部版本，新的在前。传哪个版本进来都可以。"""
    head = material
    while True:
        newer = await db.scalar(select(Material).where(Material.supersedes_id == head.id))
        if newer is None:
            break
        head = newer
    chain = [head]
    while chain[-1].supersedes_id is not None:
        older = await db.get(Material, chain[-1].supersedes_id)
        if older is None:
            break
        chain.append(older)
    return chain


def empty_field(key: str, label: str | None = None) -> dict[str, Any]:
    return {
        "key": key,
        "label": label or field_label(key),
        "value": "",
        "model_value": "",
        "confidence": "none",
        "evidence": "",
        "confirmed": False,
    }


def template_fields(type_key: str) -> list[dict[str, Any]]:
    """该类型应有的字段，全部留空。识别失败时给人手填用。"""
    t = TYPES.get(type_key)
    return [empty_field(k) for k in t.fields] if t else []


def new_extracted(type_source: str) -> dict[str, Any]:
    return {
        "status": PROCESSING,
        "error": None,
        "type_source": type_source,
        "type_confidence": None,
        "summary": "",
        "text": "",
        "llm_call_id": None,
        "fields": [],
    }


def patch_extracted(material: Material, **changes: Any) -> None:
    """改 extracted 里的几项。必须整体重新赋值，否则 SQLAlchemy 发现不了 JSON 内部的变化。"""
    material.extracted = {**material.extracted, **changes}
