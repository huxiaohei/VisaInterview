"""题库数据文件：八个类别都有题、中英文齐全、适用条件生效。"""

from app.interview.bank import CATEGORY_LABELS, applicable_questions, load_bank


def test_bank_covers_all_eight_categories_bilingually():
    bank = load_bank()
    by_category = {c: [q for q in bank if q.category == c] for c in CATEGORY_LABELS}
    assert all(len(qs) >= 3 for qs in by_category.values()), {
        c: len(qs) for c, qs in by_category.items()
    }
    for q in bank:
        assert q.zh.strip() and q.en.strip() and q.zh_alt.strip() and q.en_alt.strip()
        assert q.checkpoints.strip()
        assert q.zh != q.zh_alt and q.en != q.en_alt
    # 必问题不带出行目的条件，否则有的个案会一道必问题都没有
    assert all(not q.purposes for q in bank if q.core)
    assert sum(q.core for q in bank) >= 5


def test_first_time_and_purpose_conditions():
    first = applicable_questions(is_first_time=True, purposes=["exhibition_or_conference"])
    repeat = applicable_questions(is_first_time=False, purposes=["partner_visit"])
    first_ids = {q.id for q in first}
    repeat_ids = {q.id for q in repeat}
    # 只问申请过的：上次被拒之后的变化
    assert "travel-04" in repeat_ids and "travel-04" not in first_ids
    # 只问参展参会的；拜访合作方的才问"谁邀请你"
    assert "purpose-04" in first_ids and "purpose-04" not in repeat_ids
    assert "counterpart-01" in repeat_ids and "counterpart-01" not in first_ids
    # 按类别的固定顺序排
    order = [q.category for q in repeat]
    assert order.index("purpose") < order.index("work") < order.index("return_ties")


def test_category_filter_and_missing_purposes():
    only = applicable_questions(is_first_time=True, purposes=[], categories=["expense", "work"])
    assert {q.category for q in only} == {"expense", "work"}
    # 个案没填出行目的类型时不按目的筛掉题
    assert any(
        q.id == "counterpart-01" for q in applicable_questions(is_first_time=True, purposes=[])
    )
