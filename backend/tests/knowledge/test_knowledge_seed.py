"""初始条目的导入：可重复执行，不产生重复，不覆盖用户改过或核实过的条目。"""

from urllib.parse import urlsplit

from sqlalchemy import func, select

from app.core.domain_models import CompanyEntry, PolicyEntry
from app.knowledge.constants import CompanyEntryType, PolicyCategory
from app.knowledge.seed import (
    OFFICIAL_HOSTS,
    CompanySeed,
    PolicySeed,
    import_seed,
    load_seed,
)
from app.knowledge.service import clean_source_url, get_company_entries, get_policy_entries

COMPANY = "/api/knowledge/company-entries"
POLICY = "/api/knowledge/policy-entries"
URL = "https://travel.state.gov/content/travel/en/us-visas.html"

COMPANY_SEEDS = [
    CompanySeed(key="c.intro", type="company_intro", title="介绍", content_zh="【待填写】甲"),
]
POLICY_SEEDS = [
    PolicySeed(key="p.passport", category="materials", content="护照要求甲", source_url=URL),
    PolicySeed(key="p.fee", category="fees_timing", content="费用甲", source_url=URL),
]


def _changed(seed: PolicySeed, content: str) -> list[PolicySeed]:
    return [seed.model_copy(update={"content": content})]


async def _count(db, model) -> int:
    return await db.scalar(select(func.count()).select_from(model))


async def test_import_creates_entries_and_policy_starts_unverified(db):
    result = await import_seed(db, company=COMPANY_SEEDS, policy=POLICY_SEEDS)
    assert (result.created, result.updated, result.skipped) == (3, 0, 0)
    assert [e.title for e in await get_company_entries(db)] == ["介绍"]
    assert await get_policy_entries(db) == []
    drafted = await get_policy_entries(db, include_unverified=True)
    assert [(e.content, e.verified_at) for e in drafted] == [("护照要求甲", None), ("费用甲", None)]


async def test_import_twice_creates_no_duplicates(db):
    await import_seed(db, company=COMPANY_SEEDS, policy=POLICY_SEEDS)
    result = await import_seed(db, company=COMPANY_SEEDS, policy=POLICY_SEEDS)
    assert (result.created, result.updated, result.skipped) == (0, 0, 3)
    assert (await _count(db, CompanyEntry), await _count(db, PolicyEntry)) == (1, 2)


async def test_import_adds_only_the_new_seed(db):
    await import_seed(db, company=[], policy=POLICY_SEEDS[:1])
    result = await import_seed(db, company=COMPANY_SEEDS, policy=POLICY_SEEDS)
    assert (result.created, result.skipped) == (2, 1)


async def test_untouched_entry_follows_a_changed_seed(db):
    await import_seed(db, company=[], policy=POLICY_SEEDS[:1])
    result = await import_seed(db, company=[], policy=_changed(POLICY_SEEDS[0], "护照要求乙"))
    assert (result.created, result.updated, result.skipped) == (0, 1, 0)
    entries = await get_policy_entries(db, include_unverified=True)
    assert [e.content for e in entries] == ["护照要求乙"]


async def test_entry_edited_by_user_is_not_overwritten(client, db):
    await import_seed(db, company=COMPANY_SEEDS, policy=POLICY_SEEDS[:1])
    policy = (await client.get(POLICY)).json()["items"][0]
    body = {"category": "materials", "content": "用户改过的", "source_url": URL}
    await client.put(f"{POLICY}/{policy['id']}", json=body)
    company = (await client.get(COMPANY)).json()["items"][0]
    await client.put(
        f"{COMPANY}/{company['id']}",
        json={"type": "company_intro", "title": "介绍", "content_zh": "真实的公司介绍"},
    )

    # 原样再导一次，以及数据文件改过之后再导，都不动用户的内容
    for company_seeds, policy_seeds in [
        (COMPANY_SEEDS, POLICY_SEEDS[:1]),
        (
            [COMPANY_SEEDS[0].model_copy(update={"content_zh": "【待填写】乙"})],
            _changed(POLICY_SEEDS[0], "护照要求乙"),
        ),
    ]:
        result = await import_seed(db, company=company_seeds, policy=policy_seeds)
        assert (result.created, result.updated) == (0, 0)
    assert (await client.get(POLICY)).json()["items"][0]["content"] == "用户改过的"
    assert (await client.get(COMPANY)).json()["items"][0]["content_zh"] == "真实的公司介绍"


async def test_verified_entry_is_not_overwritten(client, db):
    await import_seed(db, company=[], policy=POLICY_SEEDS[:1])
    policy = (await client.get(POLICY)).json()["items"][0]
    await client.post(f"{POLICY}/{policy['id']}/verify")

    result = await import_seed(db, company=[], policy=_changed(POLICY_SEEDS[0], "护照要求乙"))
    assert (result.created, result.updated, result.skipped) == (0, 0, 1)
    after = (await client.get(POLICY)).json()["items"][0]
    assert after["content"] == "护照要求甲" and after["verified_at"] is not None


async def test_deleted_entry_is_not_brought_back(client, db):
    await import_seed(db, company=[], policy=POLICY_SEEDS[:1])
    policy = (await client.get(POLICY)).json()["items"][0]
    await client.delete(f"{POLICY}/{policy['id']}")
    for seeds in (POLICY_SEEDS[:1], _changed(POLICY_SEEDS[0], "护照要求乙")):
        result = await import_seed(db, company=[], policy=seeds)
        assert (result.created, result.updated, result.skipped) == (0, 0, 1)
    assert await _count(db, PolicyEntry) == 0


async def test_import_endpoint_uses_the_shipped_seed(client):
    company, policy = load_seed()
    first = await client.post("/api/knowledge/seed/import")
    assert first.status_code == 200
    assert first.json() == {"created": len(company) + len(policy), "updated": 0, "skipped": 0}
    second = (await client.post("/api/knowledge/seed/import")).json()
    assert second == {"created": 0, "updated": 0, "skipped": len(company) + len(policy)}
    assert (await client.get(COMPANY)).json()["total"] == len(company)
    listed = (await client.get(POLICY)).json()
    assert listed["total"] == len(policy)
    assert all(e["verified_at"] is None for e in listed["items"])


def test_shipped_seed_is_well_formed():
    company, policy = load_seed()
    keys = [s.key for s in company] + [s.key for s in policy]
    assert len(keys) == len(set(keys)), "初始条目的 key 有重复"

    # 公司资料：每种类型一条，全是占位说明，不含编造的公司业务
    assert sorted(s.type for s in company) == sorted(CompanyEntryType)
    for seed in company:
        assert "【待填写】" in seed.content_zh and "【待填写】" in seed.title

    # 政策条目：六类都有；来源是合法网址且在官方域名之内
    assert {s.category for s in policy} == set(PolicyCategory)
    for seed in policy:
        assert clean_source_url(seed.source_url) == seed.source_url
        host = urlsplit(seed.source_url).hostname
        assert host in OFFICIAL_HOSTS, f"{seed.key} 的来源不是官方网站：{host}"
        assert urlsplit(seed.source_url).scheme == "https"
        assert seed.content.strip() == seed.content and len(seed.content) > 20
