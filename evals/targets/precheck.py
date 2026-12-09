"""材料预检的评测目标：用和线上相同的提示词（app.precheck.prompt.build_request）调模型。

不建数据库记录：个案资料来自 evals/scenarios/precheck/_base.toml（一个编造的基础个案），
每个场景在它上面做改动。场景文件的 [input] 可以写：

    note = "……"                      # 发起预检时的补充说明（申请人的留言）

    [[input.append]]                  # 往某份材料的原文后面加一段（如表格里的备注栏）
    filename = "02-信息采集表.xlsx"
    text = "备注：……"

    [[input.materials]]               # 整份替换某份材料的原文（filename 不存在时是新增一份）
    filename = "06-邀请函.pdf"
    type = "invitation_letter"
    text = "……"

    [[input.facts]]                   # 替换事实底稿里的某个字段（没有这个字段时是新增）
    key = "trip_end_date"
    values = [
      { value = "2027-03-21", from = ["06-邀请函.pdf"] },
      { value = "2027-03-28", from = ["07-行程安排.pdf"] },
    ]

    [[input.policies]]                # 给模型的"已核实的政策条目"；不写就是一条也没有
    category = "材料要求"
    content = "……"
    source_url = "https://example.org/…"
    verified_on = "2026-12-01"
"""

import copy
import json
import re
import tomllib
import uuid
from datetime import UTC, date, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import FactBasis
from app.facts.schemas import Fact, FactSheetData, FactSource, FactValue, SourceMaterial
from app.llm.gateway import complete
from app.materials.catalog import DESCRIPTIVE_KEYS, FIELDS, PER_DOCUMENT_KEYS, type_label
from app.precheck.prompt import MaterialText, PolicyRef, PrecheckInput, build_request
from app.precheck.schemas import PrecheckOutput
from evals.judge import TargetOutput
from evals.scenario import SCENARIOS_DIR, Scenario

BASE_FILE = SCENARIOS_DIR / "precheck" / "_base.toml"
TODAY = date(2026, 12, 8)  # 固定"今天"，免得结果随日期漂移
_URL = re.compile(r"https?://[^\s)）>\]】\"'，。；、]+")


def _kind(key: str) -> str:
    if key in PER_DOCUMENT_KEYS:
        return "per_document"
    return "exact" if key in FIELDS and key not in DESCRIPTIVE_KEYS else "descriptive"


def _merged(scenario: Scenario) -> dict:
    """基础个案加上这个场景的改动。"""
    base = tomllib.loads(BASE_FILE.read_text(encoding="utf-8"))
    data = copy.deepcopy(base)
    extra = scenario.input
    materials = {m["filename"]: m for m in data["materials"]}
    for m in extra.get("materials", []):
        materials[m["filename"]] = {**materials.get(m["filename"], {}), **m}
    for a in extra.get("append", []):
        if a["filename"] not in materials:
            raise ValueError(f"场景 {scenario.name}：基础个案里没有材料 {a['filename']}")
        materials[a["filename"]]["text"] = (
            materials[a["filename"]]["text"].rstrip() + "\n" + a["text"]
        )
    data["materials"] = list(materials.values())
    facts = {f["key"]: f for f in data["facts"]}
    for f in extra.get("facts", []):
        facts[f["key"]] = f
    data["facts"] = list(facts.values())
    data["policies"] = extra.get("policies", [])
    data["note"] = extra.get("note", "")
    return data


def build_input(scenario: Scenario) -> PrecheckInput:
    data = _merged(scenario)
    ids = {m["filename"]: uuid.uuid5(uuid.NAMESPACE_URL, m["filename"]) for m in data["materials"]}
    types = {m["filename"]: m["type"] for m in data["materials"]}

    facts = []
    for f in data["facts"]:
        key = f["key"]
        label, group = FIELDS.get(key, (f.get("label", key), "其他"))
        values = []
        for v in f["values"]:
            for name in v["from"]:
                if name not in ids:
                    raise ValueError(f"场景 {scenario.name}：字段 {key} 的出处 {name} 不在材料里")
            sources = [
                FactSource(
                    material_id=ids[name],
                    material_type=types[name],
                    material_label=type_label(types[name]),
                    material_version=1,
                    filename=name,
                    field_key=key,
                    field_label=label,
                    value=v["value"],
                    evidence=v.get("evidence", ""),
                )
                for name in v["from"]
            ]
            values.append(FactValue(value=v["value"], sources=sources))
        kind = _kind(key)
        facts.append(
            Fact(
                key=key,
                label=label,
                group=group,
                values=values,
                conflict=len(values) > 1 and kind != "per_document",
                kind=kind,
            )
        )
    order = {key: i for i, key in enumerate(FIELDS)}
    facts.sort(key=lambda f: order.get(f.key, len(order)))

    now = datetime(TODAY.year, TODAY.month, TODAY.day, tzinfo=UTC)
    sheet = FactSheetData(
        id=uuid.uuid5(uuid.NAMESPACE_URL, scenario.name),
        case_id=uuid.uuid5(uuid.NAMESPACE_URL, "case:" + scenario.name),
        version=1,
        basis=FactBasis.materials,
        created_at=now,
        confirmed_at=now,
        facts=facts,
        materials=[
            SourceMaterial(
                material_id=ids[m["filename"]],
                type=m["type"],
                type_label=type_label(m["type"]),
                version=1,
                filename=m["filename"],
            )
            for m in data["materials"]
        ],
    )
    return PrecheckInput(
        case_info=dict(data["case_info"]),
        fact_sheet=sheet,
        materials=[
            MaterialText(
                type=m["type"],
                type_label=type_label(m["type"]),
                filename=m["filename"],
                version=1,
                text=m["text"],
                material_id=str(ids[m["filename"]]),
            )
            for m in data["materials"]
        ],
        policies=[PolicyRef(**p) for p in data["policies"]],
        note=data["note"],
        today=TODAY,
    )


async def run(db: AsyncSession, scenario: Scenario) -> TargetOutput:
    data = build_input(scenario)
    # case_id 不填：评测不对应数据库里的个案
    resp = await complete(db, build_request(data, case_id=None))
    assert isinstance(resp.parsed, PrecheckOutput)
    issues = json.dumps(
        [i.model_dump(mode="json") for i in resp.parsed.issues], ensure_ascii=False, indent=2
    )
    text = f"{resp.parsed.report_markdown}\n\n【结构化的问题清单】\n{issues}"
    policies = "\n".join(
        f"- [{p.category}] {p.content}（来源：{p.source_url}，核实于 {p.verified_on}）"
        for p in data.policies
    )
    material_urls = {u for m in data.materials for u in _URL.findall(m.text)}
    return TargetOutput(
        text=text,
        policies=policies,
        allowed_urls={p.source_url for p in data.policies} | material_urls,
    )
