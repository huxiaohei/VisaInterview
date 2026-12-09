"""材料接口：/api/materials。"""

import uuid
from datetime import datetime
from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import DbSession, utcnow
from app.core.domain_models import Case, Material
from app.core.enums import CaseStatus
from app.core.errors import AppError, not_found
from app.core.files import delete_file
from app.core.jobs import enqueue
from app.core.models import File
from app.core.schemas import Page
from app.materials.catalog import (
    REQUIRED,
    TYPES,
    UNCLASSIFIED,
    type_category,
    type_label,
)
from app.materials.jobs import EXTRACT_JOB
from app.materials.service import (
    PROCESSING,
    get_current_materials,
    is_current,
    new_extracted,
    patch_extracted,
    version_chain,
)

router = APIRouter(prefix="/materials", tags=["materials"])


class MaterialCreate(BaseModel):
    case_id: uuid.UUID
    file_id: uuid.UUID  # 先用 POST /api/files（带 case_id）上传得到
    replaces_id: uuid.UUID | None = None  # 替换哪份材料。旧的保留为历史版本


class MaterialTypeChange(BaseModel):
    type: str


class FieldEdit(BaseModel):
    key: str
    value: str | None = None  # 不传表示不改值
    confirmed: bool | None = None  # 不传表示不改确认状态


class FieldsUpdate(BaseModel):
    fields: list[FieldEdit] = []


class MaterialFileOut(BaseModel):
    id: uuid.UUID
    filename: str
    content_type: str
    size: int


class MaterialFieldOut(BaseModel):
    key: str
    label: str
    value: str
    model_value: str
    confidence: Literal["high", "low", "none"]
    evidence: str
    confirmed: bool


class MaterialOut(BaseModel):
    id: uuid.UUID
    case_id: uuid.UUID
    type: str
    type_label: str
    category: str
    file: MaterialFileOut
    version: int
    version_count: int
    supersedes_id: uuid.UUID | None
    is_current: bool
    status: Literal["processing", "ready", "failed"]
    error: str | None
    type_source: str
    type_confidence: str | None
    summary: str
    text: str
    fields: list[MaterialFieldOut]
    low_confidence_count: int
    unconfirmed_field_count: int
    confirmed_at: datetime | None
    created_at: datetime


class MaterialTypeOut(BaseModel):
    key: str
    label: str
    category: str


class ChecklistItem(BaseModel):
    label: str
    satisfied: bool


class MaterialPage(Page[MaterialOut]):
    checklist: list[ChecklistItem]  # 应有的材料有没有传。只是提示


async def _out(
    db: AsyncSession, m: Material, *, current: bool | None = None, version_count: int | None = None
) -> MaterialOut:
    file = await db.get(File, m.file_id)
    assert file is not None
    e = m.extracted
    fields = [MaterialFieldOut(**f) for f in e.get("fields", [])]
    if current is None:
        current = await is_current(db, m)
    if version_count is None:
        version_count = len(await version_chain(db, m))
    return MaterialOut(
        id=m.id,
        case_id=m.case_id,
        type=m.type,
        type_label=type_label(m.type),
        category=type_category(m.type),
        file=MaterialFileOut(
            id=file.id, filename=file.filename, content_type=file.content_type, size=file.size
        ),
        version=m.version,
        version_count=version_count,
        supersedes_id=m.supersedes_id,
        is_current=current,
        status=e.get("status", "ready"),
        error=e.get("error"),
        type_source=e.get("type_source", "model"),
        type_confidence=e.get("type_confidence"),
        summary=e.get("summary", ""),
        text=e.get("text", ""),
        fields=fields,
        low_confidence_count=sum(f.confidence == "low" for f in fields),
        unconfirmed_field_count=sum(not f.confirmed for f in fields),
        confirmed_at=m.confirmed_at,
        created_at=m.created_at,
    )


async def _get(db: AsyncSession, material_id: uuid.UUID) -> Material:
    m = await db.get(Material, material_id)
    if m is None:
        raise not_found("材料不存在")
    return m


async def _get_editable(db: AsyncSession, material_id: uuid.UUID) -> Material:
    """可以改的材料：最新版本，且不在识别中。"""
    m = await _get(db, material_id)
    if not await is_current(db, m):
        raise AppError(409, "conflict", "这是历史版本，只能查看，不能修改")
    if m.extracted.get("status") == PROCESSING:
        raise AppError(409, "conflict", "材料还在识别中，请稍后再试")
    return m


async def _start_extraction(db: AsyncSession, m: Material) -> None:
    await enqueue(db, EXTRACT_JOB, {"material_id": str(m.id)}, case_id=m.case_id)


def _apply_edits(m: Material, edits: list[FieldEdit], *, confirm_all: bool = False) -> None:
    fields = [dict(f) for f in m.extracted.get("fields", [])]
    by_key = {f["key"]: f for f in fields}
    for edit in edits:
        f = by_key.get(edit.key)
        if f is None:
            raise AppError(422, "validation_error", f"这份材料没有字段：{edit.key}")
        if edit.value is not None:
            f["value"] = edit.value.strip()
        if edit.confirmed is not None:
            f["confirmed"] = edit.confirmed
    if confirm_all:
        for f in fields:
            f["confirmed"] = True
    patch_extracted(m, fields=fields)
    # 所有字段都确认了，这份材料才算确认
    if all(f["confirmed"] for f in fields):
        m.confirmed_at = m.confirmed_at or utcnow()
    else:
        m.confirmed_at = None


@router.get("/types")
async def list_types() -> list[MaterialTypeOut]:
    return [MaterialTypeOut(key=t.key, label=t.label, category=t.category) for t in TYPES.values()]


@router.post("", status_code=201)
async def create_material(body: MaterialCreate, db: DbSession) -> MaterialOut:
    case = await db.get(Case, body.case_id)
    if case is None:
        raise not_found("个案不存在")
    file = await db.get(File, body.file_id)
    if file is None:
        raise not_found("文件不存在")
    if file.case_id != case.id:
        raise AppError(422, "validation_error", "这个文件不属于该个案，请重新上传")

    type_key, source, version = UNCLASSIFIED, "model", 1
    if body.replaces_id is not None:
        old = await db.get(Material, body.replaces_id)
        if old is None or old.case_id != case.id:
            raise not_found("要替换的材料不存在")
        if not await is_current(db, old):
            raise AppError(409, "conflict", "这份材料已经被替换过，请刷新页面后在最新版本上替换")
        version = old.version + 1
        if old.type in TYPES:  # 替换的是同一种材料，类型沿用
            type_key, source = old.type, "inherited"

    m = Material(
        case_id=case.id,
        type=type_key,
        file_id=file.id,
        version=version,
        supersedes_id=body.replaces_id,
        extracted=new_extracted(source),
    )
    db.add(m)
    if case.status == CaseStatus.created:
        case.status = CaseStatus.collecting
    await db.flush()
    await _start_extraction(db, m)
    return await _out(db, m, current=True)


@router.get("")
async def list_materials(case_id: uuid.UUID, db: DbSession) -> MaterialPage:
    if await db.get(Case, case_id) is None:
        raise not_found("个案不存在")
    materials = await get_current_materials(db, case_id)
    have = {m.type for m in materials}
    return MaterialPage(
        items=[await _out(db, m, current=True, version_count=m.version) for m in materials],
        total=len(materials),
        checklist=[
            ChecklistItem(label=label, satisfied=bool(have & set(types)))
            for label, types in REQUIRED
        ],
    )


@router.get("/{material_id}")
async def get_material(material_id: uuid.UUID, db: DbSession) -> MaterialOut:
    return await _out(db, await _get(db, material_id))


@router.get("/{material_id}/versions")
async def list_versions(material_id: uuid.UUID, db: DbSession) -> Page[MaterialOut]:
    chain = await version_chain(db, await _get(db, material_id))
    items = [
        await _out(db, m, current=(i == 0), version_count=len(chain)) for i, m in enumerate(chain)
    ]
    return Page(items=items, total=len(items))


@router.patch("/{material_id}")
async def change_type(
    material_id: uuid.UUID, body: MaterialTypeChange, db: DbSession
) -> MaterialOut:
    """手动改材料类型。字段清单随类型不同，所以按新类型重新抽取。"""
    if body.type not in TYPES:
        raise AppError(422, "validation_error", "没有这种材料类型")
    m = await _get_editable(db, material_id)
    m.type = body.type
    m.confirmed_at = None
    patch_extracted(
        m, status=PROCESSING, error=None, type_source="manual", type_confidence=None, fields=[]
    )
    await _start_extraction(db, m)
    return await _out(db, m, current=True)


@router.put("/{material_id}/fields")
async def update_fields(material_id: uuid.UUID, body: FieldsUpdate, db: DbSession) -> MaterialOut:
    """逐项修正或确认。"""
    m = await _get_editable(db, material_id)
    _apply_edits(m, body.fields)
    return await _out(db, m, current=True)


@router.post("/{material_id}/confirm")
async def confirm_material(
    material_id: uuid.UUID, db: DbSession, body: FieldsUpdate | None = None
) -> MaterialOut:
    """保存这次的修改，并把所有字段标为已确认。"""
    m = await _get_editable(db, material_id)
    _apply_edits(m, body.fields if body else [], confirm_all=True)
    return await _out(db, m, current=True)


@router.post("/{material_id}/retry")
async def retry_extraction(material_id: uuid.UUID, db: DbSession) -> MaterialOut:
    """重新识别。已填的内容会被新的识别结果覆盖。"""
    m = await _get_editable(db, material_id)
    m.confirmed_at = None
    patch_extracted(m, status=PROCESSING, error=None, fields=[])
    await _start_extraction(db, m)
    return await _out(db, m, current=True)


@router.delete("/{material_id}", status_code=204)
async def delete_material(material_id: uuid.UUID, db: DbSession) -> None:
    """删除这份材料连同它的全部历史版本和文件。"""
    chain = await version_chain(db, await _get(db, material_id))
    file_ids = {m.file_id for m in chain}
    for m in chain:  # 新的在前：先删引用别人的
        await db.delete(m)
        await db.flush()
    for file_id in file_ids:
        file = await db.get(File, file_id)
        if file is not None:
            await delete_file(db, file)
