"""资料库接口：/api/knowledge/company-entries、/api/knowledge/policy-entries。"""

import uuid
from datetime import datetime

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict

from app.core.db import DbSession
from app.core.schemas import Page
from app.knowledge import service
from app.knowledge.constants import CompanyEntryType, PolicyCategory
from app.knowledge.seed import ImportResult, import_seed

router = APIRouter(prefix="/knowledge", tags=["knowledge"])


class CompanyEntryIn(BaseModel):
    type: CompanyEntryType
    title: str
    content_zh: str = ""
    content_en: str = ""


class CompanyEntryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    type: CompanyEntryType
    title: str
    content_zh: str
    content_en: str
    updated_at: datetime


class PolicyEntryIn(BaseModel):
    category: PolicyCategory
    content: str
    source_url: str


class PolicyEntryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    category: PolicyCategory
    content: str
    source_url: str
    verified_at: datetime | None  # 空表示未核实
    updated_at: datetime


# ---------- 公司资料 ----------


@router.get("/company-entries")
async def list_company_entries(
    db: DbSession, type: CompanyEntryType | None = None
) -> Page[CompanyEntryOut]:
    entries = await service.get_company_entries(db, type=type)
    items = [CompanyEntryOut.model_validate(e) for e in entries]
    return Page(items=items, total=len(items))


@router.post("/company-entries", status_code=201)
async def create_company_entry(body: CompanyEntryIn, db: DbSession) -> CompanyEntryOut:
    entry = await service.create_company_entry(db, **body.model_dump())
    return CompanyEntryOut.model_validate(entry)


@router.put("/company-entries/{entry_id}")
async def update_company_entry(
    entry_id: uuid.UUID, body: CompanyEntryIn, db: DbSession
) -> CompanyEntryOut:
    entry = await service.update_company_entry(db, entry_id, **body.model_dump())
    return CompanyEntryOut.model_validate(entry)


@router.delete("/company-entries/{entry_id}", status_code=204)
async def delete_company_entry(entry_id: uuid.UUID, db: DbSession) -> None:
    await service.delete_company_entry(db, entry_id)


# ---------- 政策条目 ----------


@router.get("/policy-entries")
async def list_policy_entries(
    db: DbSession, category: PolicyCategory | None = None, verified: bool | None = None
) -> Page[PolicyEntryOut]:
    """verified 不给时返回全部；true 只要已核实的，false 只要未核实的。"""
    entries = await service.get_policy_entries(db, category=category, include_unverified=True)
    if verified is not None:
        entries = [e for e in entries if (e.verified_at is not None) is verified]
    items = [PolicyEntryOut.model_validate(e) for e in entries]
    return Page(items=items, total=len(items))


@router.post("/policy-entries", status_code=201)
async def create_policy_entry(body: PolicyEntryIn, db: DbSession) -> PolicyEntryOut:
    entry = await service.create_policy_entry(db, **body.model_dump())
    return PolicyEntryOut.model_validate(entry)


@router.put("/policy-entries/{entry_id}")
async def update_policy_entry(
    entry_id: uuid.UUID, body: PolicyEntryIn, db: DbSession
) -> PolicyEntryOut:
    entry = await service.update_policy_entry(db, entry_id, **body.model_dump())
    return PolicyEntryOut.model_validate(entry)


@router.post("/policy-entries/{entry_id}/verify")
async def verify_policy_entry(entry_id: uuid.UUID, db: DbSession) -> PolicyEntryOut:
    entry = await service.verify_policy_entry(db, entry_id)
    return PolicyEntryOut.model_validate(entry)


@router.delete("/policy-entries/{entry_id}", status_code=204)
async def delete_policy_entry(entry_id: uuid.UUID, db: DbSession) -> None:
    await service.delete_policy_entry(db, entry_id)


# ---------- 初始条目 ----------


@router.post("/seed/import")
async def import_seed_entries(db: DbSession) -> ImportResult:
    """导入初始条目。可重复执行：已导入过的不会重复，用户改过、核实过、删掉的不动。"""
    return await import_seed(db)
