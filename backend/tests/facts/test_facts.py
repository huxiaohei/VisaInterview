"""事实底稿：跨材料汇总，记来源；取值不同的全部保留并标出。"""

from uuid import uuid4

from app.core.enums import FactBasis
from app.core.jobs import run_once
from app.facts.service import get_latest_fact_sheet
from tests.helpers import PNG_BYTES
from tests.materials.helpers import add_material, field, model_reply


async def confirmed_material(client, case, fake_provider, mtype, fields, name) -> dict:
    fake_provider.queue(model_reply(mtype, fields))
    m = await add_material(client, case.id, name=name, data=PNG_BYTES, content_type="image/png")
    assert await run_once() is True
    r = await client.post(f"/api/materials/{m['id']}/confirm")
    assert r.status_code == 200, r.text
    return r.json()


async def generate(client, case):
    return await client.post("/api/facts", json={"case_id": str(case.id)})


async def test_fact_sheet_merges_sources_and_keeps_conflicts(client, db, make_case, fake_provider):
    case = await make_case()
    passport = await confirmed_material(
        client, case, fake_provider, "passport",
        [field("name_en", "CHEN MINGYUAN"), field("passport_no", "EK7203561")], "护照.png",
    )  # fmt: skip
    invitation = await confirmed_material(
        client, case, fake_provider, "invitation_letter",
        [
            field("name_en", "Chen,  Mingyuan"),  # 只是大小写、空格、逗号不同，算同一个值
            field("expense_bearer", "his employer"),
            field("issue_date", "2026-11-20"),
            field("stay_days", "7", evidence="for a period of 7 days"),
            field("validity_note", "30 天内有效", label="有效期说明"),
        ],
        "邀请函.png",
    )  # fmt: skip
    itinerary = await confirmed_material(
        client, case, fake_provider, "itinerary",
        [
            field("stay_days", "12"),
            field("expense_bearer", "公司承担"),
            field("issue_date", "2026-11-26"),
        ],
        "行程.png",
    )  # fmt: skip

    r = await generate(client, case)
    assert r.status_code == 201, r.text
    sheet = r.json()
    assert (sheet["version"], sheet["basis"], sheet["case_id"]) == (1, "materials", str(case.id))
    assert [m["filename"] for m in sheet["materials"]] == ["护照.png", "邀请函.png", "行程.png"]
    facts = {f["key"]: f for f in sheet["facts"]}
    # 没有值的字段不进底稿
    assert "birth_date" not in facts

    name = facts["name_en"]
    assert (name["label"], name["group"], name["conflict"]) == ("姓名拼音或英文名", "身份", False)
    assert len(name["values"]) == 1 and name["values"][0]["value"] == "CHEN MINGYUAN"
    assert [(s["material_id"], s["value"]) for s in name["values"][0]["sources"]] == [
        (passport["id"], "CHEN MINGYUAN"),
        (invitation["id"], "Chen,  Mingyuan"),
    ]

    # 取值不同：两个都留着，各自带来源
    days = facts["stay_days"]
    assert days["conflict"] is True and days["kind"] == "exact"
    # 描述性的字段措辞不同也全部保留并标出，但和"应当逐字相同"的字段分开算
    bearer = facts["expense_bearer"]
    assert (bearer["conflict"], bearer["kind"], len(bearer["values"])) == (True, "descriptive", 2)
    assert facts["validity_note"]["kind"] == "descriptive"
    # 出具日期是每份文件自己的属性：逐份列出，不算取值不同
    issued = facts["issue_date"]
    assert (issued["conflict"], issued["kind"], len(issued["values"])) == (False, "per_document", 2)
    assert [v["value"] for v in days["values"]] == ["7", "12"]
    src = days["values"][0]["sources"][0]
    assert src == {
        "material_id": invitation["id"],
        "material_type": "invitation_letter",
        "material_label": "邀请函",
        "material_version": 1,
        "filename": "邀请函.png",
        "field_key": "stay_days",
        "field_label": "停留天数",
        "value": "7",
        "evidence": "for a period of 7 days",
    }
    assert days["values"][1]["sources"][0]["material_id"] == itinerary["id"]
    # 清单之外的字段也汇总，排在后面
    assert facts["validity_note"]["label"] == "有效期说明"
    keys = [f["key"] for f in sheet["facts"]]
    assert keys.index("name_en") < keys.index("stay_days") < keys.index("validity_note")
    assert (sheet["conflict_count"], sheet["wording_diff_count"]) == (1, 1)

    # 给其他模块用的读取函数
    data = await get_latest_fact_sheet(db, case.id)
    assert data is not None and data.version == 1 and data.basis == FactBasis.materials
    assert data.get("passport_no").values[0].value == "EK7203561"
    assert data.get("stay_days").conflict and data.get("nothing") is None
    assert [f.key for f in data.conflicts()] == ["stay_days", "expense_bearer"]
    assert [f.key for f in data.conflicts("exact")] == ["stay_days"]
    assert [f.key for f in data.conflicts("descriptive")] == ["expense_bearer"]

    got = (await client.get("/api/facts", params={"case_id": str(case.id)})).json()
    assert got["sheet"] == sheet and got["stale"] is False


async def test_regenerate_makes_new_version_and_detects_stale(
    client, db, make_case, fake_provider, freeze_time
):
    case = await make_case()
    m = await confirmed_material(
        client, case, fake_provider, "itinerary", [field("stay_days", "12")], "行程.png"
    )
    assert (await generate(client, case)).json()["version"] == 1

    # 材料改了：旧底稿标为过期
    freeze_time.tick(minutes=1)
    r = await client.put(
        f"/api/materials/{m['id']}/fields", json={"fields": [{"key": "stay_days", "value": "7"}]}
    )
    assert r.status_code == 200
    got = (await client.get("/api/facts", params={"case_id": str(case.id)})).json()
    assert got["stale"] is True and got["sheet"]["version"] == 1

    freeze_time.tick(minutes=1)
    sheet = (await generate(client, case)).json()
    assert sheet["version"] == 2
    assert sheet["facts"][0]["values"][0]["value"] == "7"
    data = await get_latest_fact_sheet(db, case.id)
    assert data.version == 2
    got = (await client.get("/api/facts", params={"case_id": str(case.id)})).json()
    assert got["stale"] is False

    # 又传了一份新材料：也算过期
    freeze_time.tick(minutes=1)
    await add_material(client, case.id)
    got = (await client.get("/api/facts", params={"case_id": str(case.id)})).json()
    assert got["stale"] is True


async def test_only_latest_version_of_a_material_counts(client, make_case, fake_provider):
    case = await make_case()
    old = await confirmed_material(
        client, case, fake_provider, "itinerary", [field("stay_days", "12")], "行程.png"
    )
    fake_provider.queue(model_reply("itinerary", [field("stay_days", "7")]))
    new = await add_material(client, case.id, name="行程-改.pdf", replaces_id=old["id"])
    assert await run_once() is True
    await client.post(f"/api/materials/{new['id']}/confirm")
    sheet = (await generate(client, case)).json()
    days = sheet["facts"][0]
    assert days["conflict"] is False and days["values"][0]["value"] == "7"
    assert days["values"][0]["sources"][0]["material_version"] == 2


async def test_cannot_generate_until_everything_is_confirmed(client, make_case, fake_provider):
    case = await make_case()
    r = await generate(client, case)
    assert r.status_code == 409 and "还没有上传材料" in r.json()["message"]

    m = await add_material(client, case.id)
    r = await generate(client, case)
    assert r.status_code == 409 and "识别中" in r.json()["message"]

    assert await run_once() is True
    r = await generate(client, case)
    assert r.status_code == 409
    assert "1 份材料没有确认" in r.json()["message"] and "护照.pdf" in r.json()["message"]

    await client.post(f"/api/materials/{m['id']}/confirm")
    assert (await generate(client, case)).status_code == 201


async def test_no_sheet_yet_and_unknown_case(client, db, make_case):
    case = await make_case()
    got = await client.get("/api/facts", params={"case_id": str(case.id)})
    assert got.status_code == 200 and got.json() == {"sheet": None, "stale": False}
    assert await get_latest_fact_sheet(db, case.id) is None
    assert (await client.get("/api/facts", params={"case_id": str(uuid4())})).status_code == 404
    assert (await client.post("/api/facts", json={"case_id": str(uuid4())})).status_code == 404
