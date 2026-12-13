"""材料：上传、自动归类和抽取、确认修正、改类型、替换保留旧版本。"""

import shutil
from pathlib import Path
from uuid import uuid4

from app.core.enums import JobStatus
from app.core.jobs import MAX_ATTEMPTS, run_once
from app.llm.gateway import FilePart, TextPart
from tests.helpers import PDF_BYTES, PNG_BYTES, count_jobs, latest_job
from tests.materials.helpers import (
    DOCX,
    OLE_BYTES,
    PASSPORT_REPLY_FIELDS,
    add_material,
    docx_bytes,
    field,
    model_reply,
    upload,
)

JOB = "materials.extract"
FIXTURES = Path(__file__).parent / "fixtures"


def by_key(material: dict) -> dict[str, dict]:
    return {f["key"]: f for f in material["fields"]}


async def get(client, material_id) -> dict:
    r = await client.get(f"/api/materials/{material_id}")
    assert r.status_code == 200, r.text
    return r.json()


async def extracted(client, case, fake_provider, reply=None, **upload_kw) -> dict:
    fake_provider.queue(reply or model_reply("passport", PASSPORT_REPLY_FIELDS))
    m = await add_material(client, case.id, **upload_kw)
    assert await run_once() is True
    return await get(client, m["id"])


async def test_upload_classifies_and_extracts(client, db, make_case, fake_provider):
    case = await make_case()
    fake_provider.queue(
        model_reply(
            "passport",
            PASSPORT_REPLY_FIELDS + [field("blood_type", "O", label="血型"), field("gender", " ")],
            summary="陈明远的护照信息页",
            full_text="护照 PASSPORT ……",
        )
    )
    m = await add_material(client, case.id)
    assert (m["status"], m["type"], m["version"], m["is_current"]) == (
        "processing", "unclassified", 1, True
    )  # fmt: skip
    assert m["file"]["filename"] == "护照.pdf"
    await db.refresh(case)
    assert case.status == "collecting"  # 第一次上传后个案进入"材料收集中"

    assert await run_once() is True
    m = await get(client, m["id"])
    assert (m["status"], m["type"], m["type_label"], m["category"]) == (
        "ready", "passport", "护照信息页", "身份"
    )  # fmt: skip
    assert (m["type_source"], m["summary"], m["text"]) == (
        "model", "陈明远的护照信息页", "护照 PASSPORT ……"
    )  # fmt: skip
    fields = by_key(m)
    assert fields["name_zh"] == {
        "key": "name_zh",
        "label": "中文姓名",
        "value": "陈明远",
        "model_value": "陈明远",
        "confidence": "high",
        "evidence": "",
        "confirmed": False,
    }
    # 把握不大的要标出来；该类型应有、模型没给的字段留空等人填
    assert fields["passport_no"]["confidence"] == "low"
    assert (fields["gender"]["value"], fields["gender"]["confidence"]) == ("", "none")
    assert fields["nationality"]["value"] == ""
    # 类型清单之外、模型额外给的字段也保留
    assert fields["blood_type"]["label"] == "血型"
    # 字段顺序：先按类型清单，再是额外的
    keys = [f["key"] for f in m["fields"]]
    assert keys.index("name_zh") < keys.index("passport_no") < keys.index("blood_type")
    assert m["low_confidence_count"] == 1 and m["confirmed_at"] is None

    # 证件扫描件原样发给了模型
    sent = fake_provider.calls[0]
    parts = sent["messages"][0].parts
    assert any(isinstance(p, FilePart) and p.data == PDF_BYTES for p in parts)
    assert "护照信息页" in sent["system"] and "passport" in sent["system"]


async def test_unknown_type_from_model_falls_back_to_other(client, make_case, fake_provider):
    m = await extracted(client, await make_case(), fake_provider, model_reply("不知道", []))
    assert (m["status"], m["type"], m["type_label"]) == ("ready", "other", "其他")


async def test_word_file_is_sent_as_text_with_known_values_masked(client, make_case, fake_provider):
    case = await make_case()
    passport = await extracted(client, case, fake_provider)
    r = await client.post(f"/api/materials/{passport['id']}/confirm")
    assert r.status_code == 200

    letter = docx_bytes(["在职证明", "兹证明陈明远（护照号 EK7203561）为我司市场经理。"])
    fake_provider.queue(
        model_reply(
            "employment_cert",
            [field("passport_no", "[[passport_no]]"), field("position", "市场经理")],
        )
    )
    m = await add_material(client, case.id, name="在职证明.docx", data=letter, content_type=DOCX)
    assert await run_once() is True
    m = await get(client, m["id"])
    assert (m["status"], m["type"]) == ("ready", "employment_cert")

    parts = fake_provider.calls[1]["messages"][0].parts
    assert all(isinstance(p, TextPart) for p in parts)  # 不发文件本身
    sent_text = "".join(p.text for p in parts)
    assert "兹证明陈明远" in sent_text
    assert "EK7203561" not in sent_text and "[[passport_no]]" in sent_text
    # 模型输出里的占位符换回了原值；原文留的是取出来的文字
    assert by_key(m)["passport_no"]["value"] == "EK7203561"
    assert "EK7203561" in m["text"]


async def test_legacy_doc_is_read_and_sent_as_text(client, make_case, fake_provider):
    case = await make_case()
    fake_provider.queue(model_reply("dispatch_letter", []))
    m = await add_material(
        client,
        case.id,
        name="派遣函.doc",
        data=(FIXTURES / "legacy-word.doc").read_bytes(),
        content_type="application/msword",
    )
    assert await run_once() is True
    assert (await get(client, m["id"]))["status"] == "ready"
    [part] = fake_provider.calls[0]["messages"][0].parts
    assert isinstance(part, TextPart) and "兹派遣我司员工陈明远赴美参加会议。" in part.text


async def test_broken_legacy_doc_fails_without_calling_model(client, make_case, fake_provider):
    case = await make_case()
    m = await add_material(
        client, case.id, name="旧.doc", data=OLE_BYTES, content_type="application/msword"
    )
    assert await run_once() is True
    m = await get(client, m["id"])
    assert m["status"] == "failed" and "损坏" in m["error"]
    assert fake_provider.calls == []


async def test_phone_photo_in_heic_is_sent_as_jpeg(client, make_case, fake_provider):
    import io

    import pillow_heif
    from PIL import Image

    pillow_heif.register_heif_opener()
    out = io.BytesIO()
    Image.new("RGB", (60, 40), "white").save(out, format="HEIF")
    case = await make_case()
    m = await extracted(
        client,
        case,
        fake_provider,
        name="护照.HEIC",
        data=out.getvalue(),
        content_type="image/heic",
    )
    assert m["status"] == "ready"
    sent = fake_provider.calls[0]["messages"][0].parts[0]
    assert isinstance(sent, FilePart) and sent.content_type == "image/jpeg"


async def test_network_failure_is_retried_later_then_reported_as_network(
    client, db, make_case, fake_provider, freeze_time
):
    import httpx

    case = await make_case()
    m = await add_material(client, case.id)
    for _ in range(MAX_ATTEMPTS):
        fake_provider.queue(httpx.ConnectError("refused"), httpx.ConnectError("refused"))
        assert await run_once() is True
        freeze_time.tick(minutes=5)
        if _ < MAX_ATTEMPTS - 1:
            # 网络断了不马上判失败：材料保持识别中，任务过一会儿自动再试
            assert (await get(client, m["id"]))["status"] == "processing"
    m = await get(client, m["id"])
    assert m["status"] == "failed"
    assert "网络" in m["error"] and "重试" in m["error"]


async def test_network_recovering_on_a_later_attempt_succeeds(
    client, make_case, fake_provider, freeze_time
):
    import httpx

    case = await make_case()
    m = await add_material(client, case.id)
    fake_provider.queue(httpx.ConnectError("refused"), httpx.ConnectError("refused"))
    assert await run_once() is True
    freeze_time.tick(minutes=5)
    fake_provider.queue(model_reply("passport", PASSPORT_REPLY_FIELDS))
    assert await run_once() is True
    assert (await get(client, m["id"]))["status"] == "ready"


async def test_model_failure_marks_material_failed_and_notifies(
    client, db, make_case, fake_provider
):
    case = await make_case()
    fake_provider.queue(TimeoutError("slow"), TimeoutError("slow"))
    m = await add_material(client, case.id)
    assert await run_once() is True
    m = await get(client, m["id"])
    assert m["status"] == "failed" and "识别失败" in m["error"]
    assert (await latest_job(db, JOB)).status == JobStatus.done
    note = (await client.get("/api/notifications")).json()["items"][0]
    assert (note["kind"], note["link"]) == ("materials.extract_failed", f"/cases/{case.id}")

    # 重试
    fake_provider.queue(model_reply("passport", PASSPORT_REPLY_FIELDS))
    r = await client.post(f"/api/materials/{m['id']}/retry")
    assert r.status_code == 200 and r.json()["status"] == "processing"
    assert await run_once() is True
    assert (await get(client, m["id"]))["status"] == "ready"


async def test_material_is_marked_failed_when_job_gives_up(
    client, db, make_case, freeze_time, tmp_storage
):
    case = await make_case()
    m = await add_material(client, case.id)
    shutil.rmtree(tmp_storage)
    for _ in range(MAX_ATTEMPTS):
        assert await run_once() is True
        freeze_time.tick(minutes=5)
    assert (await latest_job(db, JOB)).status == JobStatus.failed
    assert (await get(client, m["id"]))["status"] == "failed"


async def test_job_run_twice_does_not_extract_again(client, db, make_case, fake_provider):
    from app.core.jobs import enqueue

    m = await extracted(client, await make_case(), fake_provider)
    await enqueue(db, JOB, {"material_id": m["id"]})
    assert await run_once() is True
    assert len(fake_provider.calls) == 1


async def test_edit_and_confirm_fields(client, make_case, fake_provider, freeze_time):
    m = await extracted(client, await make_case(), fake_provider)
    url = f"/api/materials/{m['id']}/fields"

    r = await client.put(
        url,
        json={
            "fields": [
                {"key": "passport_no", "value": " EK7203567 ", "confirmed": True},
                {"key": "name_zh", "confirmed": True},
            ]
        },
    )
    assert r.status_code == 200, r.text
    m = r.json()
    f = by_key(m)
    assert (f["passport_no"]["value"], f["passport_no"]["model_value"]) == (
        "EK7203567", "EK7203561"
    )  # fmt: skip
    assert f["passport_no"]["confirmed"] and f["name_zh"]["confirmed"]
    assert not f["name_en"]["confirmed"]
    assert m["confirmed_at"] is None and m["unconfirmed_field_count"] == len(m["fields"]) - 2

    r = await client.put(url, json={"fields": [{"key": "no_such", "value": "x"}]})
    assert r.status_code == 422

    # 全部确认（顺带保存这次改的值）
    r = await client.post(
        f"/api/materials/{m['id']}/confirm",
        json={"fields": [{"key": "nationality", "value": "中国"}]},
    )
    m = r.json()
    assert m["confirmed_at"] is not None and m["unconfirmed_field_count"] == 0
    assert by_key(m)["nationality"]["value"] == "中国"

    # 确认后取消某一项的确认：整份材料回到未确认
    r = await client.put(url, json={"fields": [{"key": "name_en", "confirmed": False}]})
    assert r.json()["confirmed_at"] is None


async def test_processing_material_cannot_be_edited(client, make_case):
    m = await add_material(client, (await make_case()).id)
    r = await client.post(f"/api/materials/{m['id']}/confirm")
    assert r.status_code == 409 and r.json()["code"] == "conflict"


async def test_change_type_reextracts_with_that_type(client, make_case, fake_provider):
    m = await extracted(client, await make_case(), fake_provider)
    await client.post(f"/api/materials/{m['id']}/confirm")

    r = await client.patch(f"/api/materials/{m['id']}", json={"type": "id_card"})
    assert r.status_code == 200, r.text
    m = r.json()
    assert (m["type"], m["type_source"], m["status"], m["confirmed_at"]) == (
        "id_card", "manual", "processing", None
    )  # fmt: skip

    # 模型即使说是别的类型，也以人选的为准
    fake_provider.queue(model_reply("passport", [field("id_card_no", "440301198806150011")]))
    assert await run_once() is True
    m = await get(client, m["id"])
    assert (m["type"], m["status"]) == ("id_card", "ready")
    assert by_key(m)["id_card_no"]["value"] == "440301198806150011"
    assert "passport_no" not in by_key(m)
    system = fake_provider.calls[-1]["system"]
    assert "身份证" in system and "已经确定" in system

    r = await client.patch(f"/api/materials/{m['id']}", json={"type": "nonsense"})
    assert r.status_code == 422


async def test_replace_keeps_old_version(client, make_case, fake_provider):
    case = await make_case()
    old = await extracted(client, case, fake_provider)
    await client.post(f"/api/materials/{old['id']}/confirm")

    fake_provider.queue(model_reply("id_card", [field("passport_no", "EK9999999")]))
    new = await add_material(client, case.id, name="护照-新.pdf", replaces_id=old["id"])
    assert (new["version"], new["supersedes_id"], new["type"], new["type_source"]) == (
        2, old["id"], "passport", "inherited"
    )  # fmt: skip
    assert await run_once() is True
    new = await get(client, new["id"])
    assert new["type"] == "passport" and by_key(new)["passport_no"]["value"] == "EK9999999"

    # 列表只列最新版本
    page = (await client.get("/api/materials", params={"case_id": str(case.id)})).json()
    assert page["total"] == 1
    assert [(i["id"], i["version"], i["version_count"]) for i in page["items"]] == [
        (new["id"], 2, 2)
    ]
    # 旧版本还能看，但不能再改
    versions = (await client.get(f"/api/materials/{new['id']}/versions")).json()
    assert [(v["version"], v["is_current"]) for v in versions["items"]] == [(2, True), (1, False)]
    old_now = await get(client, old["id"])
    assert old_now["confirmed_at"] is not None and old_now["file"]["filename"] == "护照.pdf"
    r = await client.post(f"/api/materials/{old['id']}/confirm")
    assert r.status_code == 409
    # 已被替换的版本不能再被替换
    f = await upload(client, case.id)
    r = await client.post(
        "/api/materials",
        json={"case_id": str(case.id), "file_id": f["id"], "replaces_id": old["id"]},
    )
    assert r.status_code == 409


async def test_list_has_checklist_of_required_materials(client, make_case, fake_provider):
    case = await make_case()
    await extracted(client, case, fake_provider)
    await extracted(
        client, case, fake_provider, model_reply("itinerary", []), name="行程.png",
        data=PNG_BYTES, content_type="image/png",
    )  # fmt: skip
    page = (await client.get("/api/materials", params={"case_id": str(case.id)})).json()
    assert page["total"] == 2
    checklist = {c["label"]: c["satisfied"] for c in page["checklist"]}
    assert checklist == {
        "护照信息页": True,
        "信息采集表": False,
        "在职证明": False,
        "出行目的材料（邀请函、会议或展会注册确认、行程安排、对方公司资料至少一项）": True,
        "签证照片": False,
    }


async def test_material_types_endpoint(client):
    types = (await client.get("/api/materials/types")).json()
    by = {t["key"]: t for t in types}
    assert (
        by["dispatch_letter"]["label"] == "派遣函" and by["dispatch_letter"]["category"] == "在职"
    )
    assert "other" in by and "unclassified" not in by


async def test_delete_removes_all_versions_and_files(client, db, make_case, fake_provider):
    case = await make_case()
    old = await extracted(client, case, fake_provider)
    new = await add_material(client, case.id, replaces_id=old["id"])
    r = await client.delete(f"/api/materials/{new['id']}")
    assert r.status_code == 204
    assert (await client.get(f"/api/materials/{old['id']}")).status_code == 404
    assert (await client.get(f"/api/files/{old['file']['id']}/content")).status_code == 404
    page = (await client.get("/api/materials", params={"case_id": str(case.id)})).json()
    assert page["total"] == 0


async def test_bad_references(client, db, make_case):
    case, other = await make_case(), await make_case()
    f = await upload(client, other.id)
    r = await client.post("/api/materials", json={"case_id": str(case.id), "file_id": f["id"]})
    assert r.status_code == 422 and "不属于" in r.json()["message"]
    r = await client.post("/api/materials", json={"case_id": str(uuid4()), "file_id": f["id"]})
    assert r.status_code == 404 and r.json()["message"] == "个案不存在"
    r = await client.post("/api/materials", json={"case_id": str(case.id), "file_id": str(uuid4())})
    assert r.status_code == 404 and r.json()["message"] == "文件不存在"
    assert (await client.get(f"/api/materials/{uuid4()}")).status_code == 404
    assert (await client.get("/api/materials", params={"case_id": str(uuid4())})).status_code == 404
    assert await count_jobs(db, JOB) == 0
