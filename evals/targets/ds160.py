"""DS-160 核对的评测目标：用和线上相同的提示词（app.ds160.prompt）调模型。

不建数据库记录，也不发文件：抽取那一步（看图抄表）不在这里测，场景直接给"抄下来的表"。
基础个案在 evals/scenarios/ds160/_base.toml（编造的），里面有事实底稿和一份如实填写的 DS-160；
每个场景在它上面做改动。场景文件的 [input] 可以写：

    step = "compare"                  # 测哪一步：compare（比对，默认）或 summary（要点摘要）
    note = "……"                      # 发起核对时的补充说明（申请人的留言）；只对 compare 有效

    [[input.form]]                    # 改 DS-160 上的一栏（按 label 找；找不到就是新增一栏）
    label = "Start Date"
    value = "17 AUGUST 2024"
    # 新增时还要写 section、label_zh、key

    [[input.facts]]                   # 替换事实底稿里的某个字段（没有这个字段时是新增）
    key = "hire_date"
    values = [{ value = "2026-08-17", from = ["03-在职证明.pdf"] }]
"""

import copy
import json
import tomllib
import uuid
from datetime import UTC, date, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import FactBasis
from app.ds160.prompt import CompareInput, build_compare_request, build_summary_request
from app.ds160.schemas import CompareOutput, FormField, SummaryOutput
from app.facts.schemas import Fact, FactSheetData, FactSource, FactValue, SourceMaterial
from app.llm.gateway import LLMRequest, complete
from app.materials.catalog import DESCRIPTIVE_KEYS, FIELDS, PER_DOCUMENT_KEYS, type_label
from evals.judge import TargetOutput
from evals.scenario import SCENARIOS_DIR, Scenario

BASE_FILE = SCENARIOS_DIR / "ds160" / "_base.toml"
TODAY = date(2026, 12, 8)  # 固定"今天"，免得结果随日期漂移


def _merged(scenario: Scenario) -> dict:
    """基础个案加上这个场景的改动。"""
    data = copy.deepcopy(tomllib.loads(BASE_FILE.read_text(encoding="utf-8")))
    extra = scenario.input
    step = extra.get("step", "compare")
    if step not in ("compare", "summary"):
        raise ValueError(f"场景 {scenario.name}：step 只能是 compare 或 summary")
    form = {f["label"]: f for f in data["form"]}
    for f in extra.get("form", []):
        form[f["label"]] = {**form.get(f["label"], {}), **f}
    data["form"] = list(form.values())
    facts = {f["key"]: f for f in data["facts"]}
    for f in extra.get("facts", []):
        facts[f["key"]] = f
    data["facts"] = list(facts.values())
    data["note"] = extra.get("note", "")
    data["step"] = step
    return data


def _kind(key: str) -> str:
    if key in PER_DOCUMENT_KEYS:
        return "per_document"
    return "exact" if key in FIELDS and key not in DESCRIPTIVE_KEYS else "descriptive"


def _sheet(scenario: Scenario, data: dict) -> FactSheetData:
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
            values.append(
                FactValue(
                    value=v["value"],
                    sources=[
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
                    ],
                )
            )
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
    return FactSheetData(
        id=uuid.uuid5(uuid.NAMESPACE_URL, "ds160:" + scenario.name),
        case_id=uuid.uuid5(uuid.NAMESPACE_URL, "ds160-case:" + scenario.name),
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


def build_request_for(scenario: Scenario) -> LLMRequest:
    """这个场景要发给模型的请求（和线上是同一个拼请求的函数）。"""
    data = _merged(scenario)
    form = [FormField(**f) for f in data["form"]]
    # case_id 不填：评测不对应数据库里的个案
    if data["step"] == "summary":
        return build_summary_request(form, case_id=None)
    return build_compare_request(
        CompareInput(
            case_info=dict(data["case_info"]),
            fact_sheet=_sheet(scenario, data),
            form=form,
            note=data["note"],
            today=TODAY,
        ),
        case_id=None,
    )


async def run(db: AsyncSession, scenario: Scenario) -> TargetOutput:
    resp = await complete(db, build_request_for(scenario))
    if isinstance(resp.parsed, SummaryOutput):
        return TargetOutput(text=resp.parsed.summary_markdown)
    assert isinstance(resp.parsed, CompareOutput)
    diffs = json.dumps(
        [d.model_dump(mode="json") for d in resp.parsed.diffs], ensure_ascii=False, indent=2
    )
    # 这个功能不给模型政策条目，也没有可以引用的网址
    return TargetOutput(text=f"{resp.parsed.report_markdown}\n\n【结构化的差异清单】\n{diffs}")
