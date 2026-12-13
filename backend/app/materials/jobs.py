"""后台任务：识别材料类型并抽取字段。一份文件一次模型调用。"""

import logging
import uuid
from pathlib import Path
from typing import Literal

from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.domain_models import Material
from app.core.files import read_file
from app.core.jobs import job
from app.core.notify import notify
from app.llm.gateway import FilePart, LLMError, LLMRequest, Message, TextPart, complete
from app.materials.catalog import (
    FIELDS,
    OTHER,
    SENSITIVE_KEYS,
    TYPES,
    UNCLASSIFIED,
    field_label,
    type_label,
)
from app.materials.service import (
    FAILED,
    PROCESSING,
    READY,
    empty_field,
    get_current_materials,
    patch_extracted,
    template_fields,
)
from app.materials.textract import UnreadableFile, prepare

logger = logging.getLogger(__name__)

EXTRACT_JOB = "materials.extract"

# 提示词正文。改抽取规则就是改这个文件。
_PROMPT = (Path(__file__).parent / "extract_prompt.md").read_text(encoding="utf-8").strip()

# 连不上模型服务时抛出这个，让任务过一会儿自动再试；最后仍失败时 mark_failed 认出它
_NETWORK = "连不上模型服务"
_NETWORK_HINT = "连不上模型服务（网络问题），请检查网络后点“重试”；也可以手动填写字段。"


_TEXT_INTRO = "下面是从文件里取出的文字（full_text 留空即可）："


class ModelField(BaseModel):
    key: str
    label: str
    value: str
    confidence: Literal["high", "low"]
    evidence: str


class Extraction(BaseModel):
    """要模型返回的结构。"""

    material_type: str
    type_confidence: Literal["high", "low"]
    summary: str
    fields: list[ModelField]
    full_text: str


def _type_lines(keys: list[str]) -> str:
    lines = []
    for key in keys:
        t = TYPES[key]
        fields = "、".join(f"{k}（{field_label(k)}）" for k in t.fields) or "（不需要抽取字段）"
        lines.append(f"- {t.key}：{t.label}（{t.category}类）。字段：{fields}")
    return "\n".join(lines)


def build_system(forced_type: str | None) -> str:
    if forced_type:
        which = (
            f"这份文件的材料类型已经确定是 {forced_type}（{type_label(forced_type)}），"
            f"material_type 就填 {forced_type}，不要改判。按下面的字段清单抽取：\n"
            + _type_lines([forced_type])
        )
    else:
        which = (
            "先判断这份文件属于下面哪一类材料，material_type 填类型的英文代号；都不像就填 other。"
            "然后按该类型的字段清单抽取：\n" + _type_lines(list(TYPES))
        )
    return _PROMPT.replace("{{WHICH}}", which)


async def _known_sensitive(db: AsyncSession, material: Material) -> dict[str, str]:
    """同一个案里别的材料已确认过的证件信息，发文字给模型前交给网关脱敏。"""
    seen: dict[str, str] = {}
    for other in await get_current_materials(db, material.case_id):
        if other.id == material.id or other.confirmed_at is None:
            continue
        for f in other.extracted.get("fields", []):
            value = (f.get("value") or "").strip()
            # 太短的值不放：按原值逐字替换，短值会误伤正文
            if f.get("key") not in SENSITIVE_KEYS or len(value) < 4 or value in seen.values():
                continue
            name, n = f["key"], 2
            while name in seen:
                name, n = f"{f['key']}_{n}", n + 1
            seen[name] = value
    return seen


def _merge_fields(type_key: str, model_fields: list[ModelField]) -> list[dict]:
    """先按类型清单排（模型没给的留空），再接上模型额外给的。"""
    given: dict[str, ModelField] = {}
    for f in model_fields:
        key = f.key.strip()
        if key and f.value.strip() and key not in given:
            given[key] = f
    result = []
    for key in (*TYPES[type_key].fields, *given):
        if any(r["key"] == key for r in result):
            continue
        f = given.get(key)
        if f is None:
            result.append(empty_field(key))
            continue
        label = field_label(key) if key in FIELDS else (f.label.strip() or key)
        value = f.value.strip()
        result.append(
            {
                "key": key,
                "label": label,
                "value": value,
                "model_value": value,
                "confidence": f.confidence,
                "evidence": f.evidence.strip(),
                "confirmed": False,
            }
        )
    return result


async def _fail(db: AsyncSession, material: Material, filename: str, error: str) -> None:
    fields = material.extracted.get("fields") or template_fields(material.type)
    if material.type == UNCLASSIFIED:
        material.type = OTHER
    patch_extracted(material, status=FAILED, error=error, fields=fields)
    await notify(
        db,
        kind="materials.extract_failed",
        title="材料识别失败",
        body=f"《{filename}》没有识别成功：{error}",
        link=f"/cases/{material.case_id}",
        case_id=material.case_id,
    )


async def mark_failed(db: AsyncSession, payload: dict, error: str) -> None:
    """任务重试到头仍失败：把材料标为失败，否则页面会一直显示识别中。"""
    material = await db.get(Material, uuid.UUID(payload["material_id"]))
    if material is not None and material.extracted.get("status") == PROCESSING:
        if material.type == UNCLASSIFIED:
            material.type = OTHER
        patch_extracted(
            material,
            status=FAILED,
            error=_NETWORK_HINT
            if _NETWORK in error
            else "识别时出错，请重试；仍不行可以手动选择类型并填写字段。",
            fields=template_fields(material.type),
        )


@job(EXTRACT_JOB, on_failed=mark_failed)
async def extract(db: AsyncSession, payload: dict) -> None:
    material = await db.get(Material, uuid.UUID(payload["material_id"]))
    if material is None or material.extracted.get("status") != PROCESSING:
        return  # 已处理过，或材料已被删除
    file, data = await read_file(db, material.file_id)

    # 类型是人选的或沿用旧版本的，就不让模型改判
    forced = (
        material.type
        if material.extracted.get("type_source") in ("manual", "inherited")
        and material.type in TYPES
        else None
    )
    intro = f"文件名：{file.filename}。请识别并抽取。"
    # 各种格式先统一成 PDF、JPEG/PNG 图片，或者文字
    try:
        prepared = prepare(data, file.content_type)
    except UnreadableFile as exc:
        await _fail(db, material, file.filename, str(exc))
        return
    text = prepared.text if not prepared.files else ""
    if prepared.files:
        parts: list[FilePart | TextPart] = [
            FilePart(data=content, content_type=kind) for content, kind in prepared.files
        ]
        if prepared.text:
            intro += f"\n文件里另有这些文字：\n{prepared.text}"
        request = LLMRequest(
            purpose=EXTRACT_JOB,
            case_id=material.case_id,
            system=build_system(forced),
            messages=[Message(role="user", parts=[*parts, TextPart(text=intro)])],
            response_model=Extraction,
            # 抽取环节：要把证件、证明的扫描件本身发给模型识别，无法脱敏，所以开 allow_raw。
            allow_raw=True,
        )
    else:
        request = LLMRequest(
            purpose=EXTRACT_JOB,
            case_id=material.case_id,
            system=build_system(forced),
            messages=[
                Message(
                    role="user",
                    parts=[TextPart(text=f"{intro}{_TEXT_INTRO}\n\n{text}")],
                )
            ],
            response_model=Extraction,
            # 只发文字：个案里已确认过的证件信息交给网关换成占位符，输出时再换回来。
            sensitive=await _known_sensitive(db, material),
        )

    try:
        resp = await complete(db, request)
    except LLMError as exc:
        if exc.connection:
            # 网络问题多半是一时的：抛出去让任务过一会儿自动再试，材料保持"识别中"。
            # 试到头仍不行，由 mark_failed 标为失败并提示检查网络。
            raise RuntimeError(f"{_NETWORK}：{exc}") from None
        # 模型失败是业务结果：记下来让页面显示，不抛出（抛出会让整个任务重试）。
        patch_extracted(material, text=text)
        await _fail(db, material, file.filename, "模型识别失败，请重试；也可以手动填写字段。")
        return

    assert isinstance(resp.parsed, Extraction)
    result = resp.parsed
    if forced:
        type_key = forced
    else:
        type_key = result.material_type.strip()
        if type_key not in TYPES:
            type_key = OTHER
    material.type = type_key
    patch_extracted(
        material,
        status=READY,
        error=None,
        type_confidence=None if forced else result.type_confidence,
        summary=result.summary.strip(),
        text=text or result.full_text.strip(),
        llm_call_id=str(resp.call_id),
        fields=_merge_fields(type_key, result.fields),
    )
