"""DS-160 核对测试共用：造一个有事实底稿的个案、预置模型回复、上传并发起核对。"""

import json

from app.core.jobs import run_once
from app.llm.providers import ProviderResult
from tests.helpers import PDF_BYTES, PNG_BYTES
from tests.materials.helpers import add_material, field, model_reply, upload

PASSPORT_NO = "EJ5518347"


def result(body: dict) -> ProviderResult:
    return ProviderResult(
        text=json.dumps(body, ensure_ascii=False), input_tokens=10, output_tokens=10
    )


def form_field(section: str, label: str, value: str, key: str = "", label_zh: str = "") -> dict:
    return {
        "section": section,
        "label": label,
        "label_zh": label_zh or label,
        "value": value,
        "key": key,
    }


# 一份 DS-160 的抽取结果：和下面的材料相比，入职日期不同、身份证号没填、多了父亲姓名
FORM = [
    form_field("Personal", "Surnames / Given Names", "LIN XIAOWEN", "name_en", "姓名"),
    form_field("Personal", "Date of Birth", "02 NOVEMBER 1996", "birth_date", "出生日期"),
    form_field("Personal", "National Identification Number", "DOES NOT APPLY", "id_card_no"),
    form_field("Passport", "Passport Number", PASSPORT_NO, "passport_no", "护照号"),
    form_field("Address and Phone", "Primary Phone Number", "13955500164", "phone", "电话"),
    form_field("Work", "Start Date", "17 AUGUST 2025", "hire_date", "入职日期"),
    form_field("Travel", "Intended Length of Stay", "22 DAYS", "stay_days", "停留时长"),
    form_field("Family", "Father's Surnames / Given Names", "LIN JIANGUO", "father_name", "父亲"),
    form_field("Travel", "Persons traveling with you", "", "travel_companions", "同行人"),
]


def extraction(fields: list[dict] | None = None, *, is_ds160: bool = True, notes: str = ""):
    return result(
        {"is_ds160": is_ds160, "fields": FORM if fields is None else fields, "notes": notes}
    )


def diff(key: str, kind: str = "mismatch", **over) -> dict:
    base = {
        "key": key,
        "field": f"{key} 字段",
        "ds160_value": "DS 值",
        "material_value": "材料值",
        "kind": kind,
        "note": "两边写的不一样。",
    }
    return {**base, **over}


HIRE_DIFF = diff(
    "hire_date",
    field="入职日期（Present Employer - Start Date）",
    ds160_value="17 AUGUST 2025",
    material_value="2026-08-17（在职证明）",
)
ID_DIFF = diff(
    "id_card_no",
    "missing",
    field="身份证号（National Identification Number）",
    ds160_value="DOES NOT APPLY",
    material_value="430102199611020026",
)
STAY_DIFF = diff(
    "stay_days",
    field="停留时长（Intended Length of Stay）",
    ds160_value="22 DAYS",
    material_value="7 天（邀请函）；22 天（行程安排）",
)
TRAVEL_DIFF = diff(
    "travel_history",
    "extra",
    field="近五年去过的国家（Countries Visited）",
    ds160_value="THAILAND; JAPAN",
    material_value="（材料中没有）",
)


def comparison(diffs: list[dict], markdown: str = "## 概览\n\n共若干项差异。"):
    return result({"report_markdown": markdown, "diffs": diffs})


def summary(text: str = "## 个人信息\n\n- 姓名：LIN XIAOWEN"):
    return result({"summary_markdown": text})


async def add_confirmed(client, case, fake_provider, mtype, fields, name) -> dict:
    fake_provider.queue(model_reply(mtype, fields))
    m = await add_material(client, case.id, name=name, data=PNG_BYTES, content_type="image/png")
    assert await run_once() is True
    r = await client.post(f"/api/materials/{m['id']}/confirm")
    assert r.status_code == 200, r.text
    return r.json()


async def case_with_fact_sheet(client, make_case, fake_provider, **case_fields):
    """一个有三份已确认材料和事实底稿（第 1 版，基于材料）的个案。"""
    case = await make_case(applicant_name="林晓雯", **case_fields)
    await add_confirmed(
        client, case, fake_provider, "passport",
        [field("name_en", "LIN XIAOWEN"), field("passport_no", PASSPORT_NO),
         field("birth_date", "1996-11-02"), field("passport_expiry_date", "2027-08-20")],
        "01-护照信息页.png",
    )  # fmt: skip
    await add_confirmed(
        client, case, fake_provider, "employment_cert",
        [field("hire_date", "2026-08-17", evidence="自 2026 年 8 月 17 日起"),
         field("position", "商务拓展专员"), field("has_stamp", "否")],
        "03-在职证明.png",
    )  # fmt: skip
    await add_confirmed(
        client, case, fake_provider, "info_form",
        [field("id_card_no", "430102199611020026"), field("phone", "139-5550-0164"),
         field("home_address", "深圳市宝安区创业二路 19 号"), field("stay_days", "22"),
         field("visa_refusal_history", "2024 年 6 月申请 B1/B2 被拒")],
        "02-信息采集表.png",
    )  # fmt: skip
    r = await client.post("/api/facts", json={"case_id": str(case.id)})
    assert r.status_code == 201, r.text
    fake_provider.calls.clear()
    return case


async def start(client, case, *, names=("ds160.pdf",), note: str = ""):
    """上传文件并发起核对，返回响应。"""
    ids = []
    for name in names:
        if name.endswith(".png"):
            f = await upload(client, case.id, name=name, data=PNG_BYTES, content_type="image/png")
        else:
            f = await upload(client, case.id, name=name, data=PDF_BYTES)
        ids.append(f["id"])
    return await client.post(
        "/api/ds160/checks", json={"case_id": str(case.id), "file_ids": ids, "note": note}
    )


async def done_check(client, case, fake_provider, diffs: list[dict], **start_kw) -> dict:
    """发起并跑完一次核对（抽取 + 比对），返回核对记录。"""
    r = await start(client, case, **start_kw)
    assert r.status_code == 201, r.text
    fake_provider.queue(extraction(), comparison(diffs))
    assert await run_once() is True
    got = (await client.get(f"/api/ds160/checks/{r.json()['id']}")).json()
    assert got["status"] == "done", got
    return got


async def decide(client, check: dict, diff_id: str, decision: str | None, **extra):
    return await client.put(
        f"/api/ds160/checks/{check['id']}/diffs/{diff_id}", json={"decision": decision, **extra}
    )
