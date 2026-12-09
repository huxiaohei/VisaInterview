"""给其他模块用的查询函数。"""

from app.core.domain_models import CompanyEntry, PolicyEntry
from app.knowledge.constants import CompanyEntryType, PolicyCategory
from app.knowledge.service import get_company_entries, get_policy_entries

COMPANY = "/api/knowledge/company-entries"
POLICY = "/api/knowledge/policy-entries"
URL = "https://travel.state.gov/content/travel/en/us-visas.html"


async def test_get_company_entries(client, db):
    c = client
    for type_, title in [("faq", "注意"), ("company_intro", "介绍"), ("faq", "注意二")]:
        await c.post(COMPANY, json={"type": type_, "title": title, "content_zh": "【测试】"})

    everything = await get_company_entries(db)
    assert all(isinstance(e, CompanyEntry) for e in everything)
    # 按类型的固定顺序排，同类型按录入先后
    assert [e.title for e in everything] == ["介绍", "注意", "注意二"]
    faq = await get_company_entries(db, type=CompanyEntryType.faq)
    assert [e.title for e in faq] == ["注意", "注意二"]
    assert await get_company_entries(db, type=CompanyEntryType.entities) == []


async def test_get_policy_entries_returns_only_verified_by_default(client, db):
    c = client
    ids = {}
    rows = [("materials", "材料甲"), ("process", "流程"), ("materials", "材料乙")]
    for category, content in rows:
        body = {"category": category, "content": content, "source_url": URL}
        ids[content] = (await c.post(POLICY, json=body)).json()["id"]
    await c.post(f"{POLICY}/{ids['材料甲']}/verify")
    await c.post(f"{POLICY}/{ids['流程']}/verify")

    verified = await get_policy_entries(db)
    assert all(isinstance(e, PolicyEntry) for e in verified)
    assert [e.content for e in verified] == ["流程", "材料甲"]
    assert all(e.verified_at is not None and e.source_url == URL for e in verified)

    materials = await get_policy_entries(db, category=PolicyCategory.materials)
    assert [e.content for e in materials] == ["材料甲"]
    with_unverified = await get_policy_entries(
        db, category=PolicyCategory.materials, include_unverified=True
    )
    assert [e.content for e in with_unverified] == ["材料甲", "材料乙"]


async def test_entry_edited_after_verification_is_no_longer_returned(client, db):
    c = client
    body = {"category": "materials", "content": "材料甲", "source_url": URL}
    entry = (await c.post(POLICY, json=body)).json()
    await c.post(f"{POLICY}/{entry['id']}/verify")
    assert len(await get_policy_entries(db)) == 1
    await c.put(f"{POLICY}/{entry['id']}", json={**body, "content": "改过"})
    assert await get_policy_entries(db) == []
