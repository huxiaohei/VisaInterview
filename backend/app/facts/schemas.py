"""事实底稿的数据结构。fact_sheets.facts 列里存的是
{"schema_version": 1, "facts": [Fact...], "materials": [SourceMaterial...]}。"""

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel

from app.core.enums import FactBasis

SCHEMA_VERSION = 1


class FactSource(BaseModel):
    """一条事实的一个出处：哪份材料的哪个字段。"""

    material_id: uuid.UUID
    material_type: str  # 材料类型代号，如 invitation_letter
    material_label: str  # 材料类型中文名，如 邀请函
    material_version: int
    filename: str
    field_key: str
    field_label: str
    value: str  # 这份材料里的原写法
    evidence: str  # 原文片段（可能为空）


class FactValue(BaseModel):
    value: str  # 第一次出现时的写法
    sources: list[FactSource]


class Fact(BaseModel):
    key: str  # 字段名，见 app.materials.catalog.FIELDS
    label: str
    group: str
    # 只有一项：各材料一致。多于一项：不同材料取值不同，全部保留，没有替谁做选择。
    values: list[FactValue]
    conflict: bool  # 不同材料取值不同（per_document 的字段恒为 False）
    # exact：应当逐字相同的字段（姓名、证件号、日期、职位、天数等），取值不同多半是真矛盾。
    # descriptive：描述性的字段（出行目的、费用承担方、目的地等），措辞不同不一定矛盾，要看内容。
    # per_document：说的是文件本身的字段（出具日期、是否盖章等），每份文件各有各的，
    #   values 里逐份列出，不比较、不算冲突。
    kind: Literal["exact", "descriptive", "per_document"] = "exact"


class SourceMaterial(BaseModel):
    """生成这份底稿时用到的材料。"""

    material_id: uuid.UUID
    type: str
    type_label: str
    version: int
    filename: str


class FactSheetData(BaseModel):
    id: uuid.UUID
    case_id: uuid.UUID
    version: int
    basis: FactBasis  # materials：基于原始材料；ds160：基于 DS-160（由 DS-160 核对写入）
    created_at: datetime
    confirmed_at: datetime | None
    facts: list[Fact]
    materials: list[SourceMaterial]

    def get(self, key: str) -> Fact | None:
        return next((f for f in self.facts if f.key == key), None)

    def conflicts(self, kind: Literal["exact", "descriptive"] | None = None) -> list[Fact]:
        """取值不同的事实。kind="exact" 只要应当逐字相同的那些，"descriptive" 只要措辞不同的。"""
        return [f for f in self.facts if f.conflict and kind in (None, f.kind)]
