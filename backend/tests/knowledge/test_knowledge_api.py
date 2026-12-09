"""资料库接口：公司资料和政策条目的增删改，政策条目的来源校验与核实状态。"""

from uuid import uuid4

import pytest

from app.modules import discover

COMPANY = "/api/knowledge/company-entries"
POLICY = "/api/knowledge/policy-entries"

NEW_COMPANY = {
    "type": "business_statement",
    "title": "公司是做什么的",
    "content_zh": "【测试】中文口径",
    "content_en": "[test] English statement",
}
NEW_POLICY = {
    "category": "materials",
    "content": "【测试】护照要求",
    "source_url": "https://travel.state.gov/content/travel/en/us-visas.html",
}


def test_knowledge_is_discovered():
    assert "knowledge" in discover()


async def test_company_entry_crud(client):
    c = client
    created = await c.post(COMPANY, json=NEW_COMPANY)
    assert created.status_code == 201
    entry = created.json()
    assert {k: entry[k] for k in NEW_COMPANY} == NEW_COMPANY

    listed = (await c.get(COMPANY)).json()
    assert listed["total"] == 1 and listed["items"][0]["id"] == entry["id"]

    changed = await c.put(f"{COMPANY}/{entry['id']}", json={**NEW_COMPANY, "title": "新标题"})
    assert changed.status_code == 200 and changed.json()["title"] == "新标题"
    assert (await c.get(COMPANY)).json()["items"][0]["title"] == "新标题"

    assert (await c.delete(f"{COMPANY}/{entry['id']}")).status_code == 204
    assert (await c.get(COMPANY)).json() == {"items": [], "total": 0}


async def test_company_entries_can_be_filtered_by_type(client):
    c = client
    await c.post(COMPANY, json=NEW_COMPANY)
    await c.post(COMPANY, json={**NEW_COMPANY, "type": "faq", "title": "注意事项"})
    got = (await c.get(COMPANY, params={"type": "faq"})).json()
    assert [e["title"] for e in got["items"]] == ["注意事项"]
    assert got["total"] == 1


@pytest.mark.parametrize("patch", [{"type": "标准文件"}, {"title": "   "}, {"title": ""}])
async def test_company_entry_rejects_bad_input(client, patch):
    r = await client.post(COMPANY, json={**NEW_COMPANY, **patch})
    assert r.status_code == 422 and r.json()["code"] == "validation_error"
    assert (await client.get(COMPANY)).json()["total"] == 0


async def test_unknown_ids_are_404(client):
    c = client
    for r in [
        await c.put(f"{COMPANY}/{uuid4()}", json=NEW_COMPANY),
        await c.delete(f"{COMPANY}/{uuid4()}"),
        await c.put(f"{POLICY}/{uuid4()}", json=NEW_POLICY),
        await c.delete(f"{POLICY}/{uuid4()}"),
        await c.post(f"{POLICY}/{uuid4()}/verify"),
    ]:
        assert r.status_code == 404 and r.json()["code"] == "not_found"


async def test_policy_entry_crud_starts_unverified(client):
    c = client
    created = await c.post(POLICY, json=NEW_POLICY)
    assert created.status_code == 201
    entry = created.json()
    assert {k: entry[k] for k in NEW_POLICY} == NEW_POLICY
    assert entry["verified_at"] is None

    changed = await c.put(f"{POLICY}/{entry['id']}", json={**NEW_POLICY, "category": "process"})
    assert changed.status_code == 200 and changed.json()["category"] == "process"

    assert (await c.delete(f"{POLICY}/{entry['id']}")).status_code == 204
    assert (await c.get(POLICY)).json() == {"items": [], "total": 0}


@pytest.mark.parametrize(
    "source_url",
    [
        "",
        "   ",
        "travel.state.gov",
        "ftp://travel.state.gov/a",
        "https://",
        "官网",
        "https://a b.gov/x",
    ],
)
async def test_policy_entry_requires_a_valid_source_url(client, source_url):
    c = client
    r = await c.post(POLICY, json={**NEW_POLICY, "source_url": source_url})
    assert r.status_code == 422 and r.json()["code"] == "validation_error"
    assert "来源链接" in r.json()["message"]
    assert (await c.get(POLICY)).json()["total"] == 0

    # 修改时同样不能把来源改成不合法的
    entry = (await c.post(POLICY, json=NEW_POLICY)).json()
    r = await c.put(f"{POLICY}/{entry['id']}", json={**NEW_POLICY, "source_url": source_url})
    assert r.status_code == 422
    assert (await c.get(POLICY)).json()["items"][0]["source_url"] == NEW_POLICY["source_url"]


async def test_policy_entry_without_source_field_is_rejected(client):
    body = {k: v for k, v in NEW_POLICY.items() if k != "source_url"}
    assert (await client.post(POLICY, json=body)).status_code == 422


@pytest.mark.parametrize("patch", [{"category": "其他"}, {"content": " "}])
async def test_policy_entry_rejects_bad_input(client, patch):
    r = await client.post(POLICY, json={**NEW_POLICY, **patch})
    assert r.status_code == 422 and r.json()["code"] == "validation_error"


async def test_verify_records_now(client, freeze_time):
    c = client
    entry = (await c.post(POLICY, json=NEW_POLICY)).json()
    freeze_time.tick(days=2)
    verified = await c.post(f"{POLICY}/{entry['id']}/verify")
    assert verified.status_code == 200
    assert verified.json()["verified_at"] == freeze_time.now.isoformat().replace("+00:00", "Z")


@pytest.mark.parametrize(
    ("patch", "still_verified"),
    [
        ({"content": "【测试】改过的内容"}, False),
        ({"source_url": "https://www.evus.gov/"}, False),
        ({"category": "process"}, True),
        ({}, True),
        # 只是首尾多了空白，不算改动
        ({"content": NEW_POLICY["content"] + "  \n"}, True),
    ],
)
async def test_editing_content_or_source_resets_verification(client, patch, still_verified):
    c = client
    entry = (await c.post(POLICY, json=NEW_POLICY)).json()
    await c.post(f"{POLICY}/{entry['id']}/verify")
    changed = (await c.put(f"{POLICY}/{entry['id']}", json={**NEW_POLICY, **patch})).json()
    assert (changed["verified_at"] is not None) is still_verified


async def test_policy_list_filters(client):
    c = client
    a = (await c.post(POLICY, json=NEW_POLICY)).json()
    await c.post(POLICY, json={**NEW_POLICY, "category": "process", "content": "【测试】流程"})
    await c.post(f"{POLICY}/{a['id']}/verify")

    assert (await c.get(POLICY)).json()["total"] == 2
    by_cat = (await c.get(POLICY, params={"category": "process"})).json()["items"]
    assert [e["content"] for e in by_cat] == ["【测试】流程"]
    verified = (await c.get(POLICY, params={"verified": "true"})).json()["items"]
    assert [e["id"] for e in verified] == [a["id"]]
    unverified = (await c.get(POLICY, params={"verified": "false"})).json()["items"]
    assert [e["content"] for e in unverified] == ["【测试】流程"]
