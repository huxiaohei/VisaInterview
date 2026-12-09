"""题库：载入 questions.toml，按个案的情况筛出适用的题。"""

import tomllib
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

from app.core.enums import TripPurpose

BANK_FILE = Path(__file__).parent / "questions.toml"

Category = Literal[
    "purpose",
    "itinerary",
    "counterpart",
    "expense",
    "work",
    "background",
    "travel_history",
    "return_ties",
]
# 顺序就是真实面签里大致的提问顺序，也是页面上类别的显示顺序
CATEGORY_LABELS: dict[str, str] = {
    "purpose": "出行目的",
    "itinerary": "行程",
    "counterpart": "对方",
    "expense": "费用",
    "work": "工作",
    "background": "个人背景",
    "travel_history": "出行史",
    "return_ties": "回国约束",
}
CATEGORY_ORDER = {key: i for i, key in enumerate(CATEGORY_LABELS)}
# 第九类：不在题库里，由面试策略根据预检的追问点和事实底稿现出（PRD 6.5.4"个案追问"）
CASE_FOLLOWUP = "case_followup"
CASE_FOLLOWUP_LABEL = "个案追问"


class BankQuestion(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    category: Category
    zh: str
    en: str
    zh_alt: str
    en_alt: str
    checkpoints: str
    first_time: Literal["any", "first", "repeat"] = "any"
    purposes: list[TripPurpose] = []
    core: bool = False

    def text(self, language: str) -> str:
        return self.zh if language == "zh" else self.en

    def alt_text(self, language: str) -> str:
        return self.zh_alt if language == "zh" else self.en_alt

    def applies(self, *, is_first_time: bool, purposes: list[str]) -> bool:
        if self.first_time == "first" and not is_first_time:
            return False
        if self.first_time == "repeat" and is_first_time:
            return False
        # 个案没填出行目的类型时不按目的筛
        return not self.purposes or not purposes or any(p in purposes for p in self.purposes)


@lru_cache
def load_bank() -> tuple[BankQuestion, ...]:
    data = tomllib.loads(BANK_FILE.read_text(encoding="utf-8"))
    questions = tuple(BankQuestion(**q) for q in data["questions"])
    ids = [q.id for q in questions]
    assert len(ids) == len(set(ids)), "题库里有重复的编号"
    return questions


def applicable_questions(
    *, is_first_time: bool, purposes: list[str], categories: list[str] | None = None
) -> list[BankQuestion]:
    """适用于这个个案的题，按类别的固定顺序排。categories 不给就是全部类别。"""
    chosen = [
        q
        for q in load_bank()
        if q.applies(is_first_time=is_first_time, purposes=purposes)
        and (categories is None or q.category in categories)
    ]
    return sorted(chosen, key=lambda q: CATEGORY_ORDER[q.category])
