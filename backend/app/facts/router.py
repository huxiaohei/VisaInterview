"""事实底稿接口：/api/facts。"""

import uuid

from fastapi import APIRouter
from pydantic import BaseModel

from app.core.db import DbSession
from app.core.domain_models import Case
from app.core.errors import not_found
from app.facts.schemas import FactSheetData
from app.facts.service import generate_fact_sheet, get_latest_fact_sheet, is_stale

router = APIRouter(prefix="/facts", tags=["facts"])


class FactSheetCreate(BaseModel):
    case_id: uuid.UUID


class FactSheetOut(FactSheetData):
    conflict_count: int  # 应当逐字相同、却取值不同的事实有几条
    wording_diff_count: int  # 描述性的事实里，不同材料措辞不同的有几条


class FactSheetStatus(BaseModel):
    sheet: FactSheetOut | None  # 还没生成过是 null
    stale: bool  # 生成之后材料又有变动，需要重新生成


def _out(data: FactSheetData) -> FactSheetOut:
    differing = data.conflicts()
    exact = sum(f.kind == "exact" for f in differing)
    return FactSheetOut(
        **data.model_dump(), conflict_count=exact, wording_diff_count=len(differing) - exact
    )


@router.post("", status_code=201)
async def create_fact_sheet(body: FactSheetCreate, db: DbSession) -> FactSheetOut:
    """根据已确认的材料生成新一版事实底稿。旧版本保留。"""
    return _out(await generate_fact_sheet(db, body.case_id))


@router.get("")
async def get_fact_sheet(case_id: uuid.UUID, db: DbSession) -> FactSheetStatus:
    if await db.get(Case, case_id) is None:
        raise not_found("个案不存在")
    data = await get_latest_fact_sheet(db, case_id)
    if data is None:
        return FactSheetStatus(sheet=None, stale=False)
    return FactSheetStatus(sheet=_out(data), stale=await is_stale(db, data))
