"""证件类字段的程序比对：护照号、身份证号、出生日期、电话、邮箱。

这几项发给模型时要脱敏（换成占位符），模型看不到原值，没法比；而它们恰好是"应当逐字相同"的，
程序比反而更可靠。这里把两边的写法归一后比较，把结论交给比对的提示词。
住址也是证件信息，但 DS-160 上是英文、材料里是中文，程序比不了，只告诉模型"无法比对"，
由申请人读要点摘要时自己核对。
"""

import re
import unicodedata
from dataclasses import dataclass
from typing import Literal

from app.ds160.schemas import FormField
from app.materials.catalog import SENSITIVE_KEYS, field_label

Result = Literal["same", "different", "partly", "ds160_blank", "no_material", "unverifiable"]

_MONTHS = {
    name: i + 1
    for i, names in enumerate(
        [
            ("jan", "january"), ("feb", "february"), ("mar", "march"), ("apr", "april"),
            ("may",), ("jun", "june"), ("jul", "july"), ("aug", "august"),
            ("sep", "sept", "september"), ("oct", "october"), ("nov", "november"),
            ("dec", "december"),
        ]
    )
    for name in names
}  # fmt: skip
_BLANK = re.compile(r"^(does not apply|do not know|n/?a|none|无|没有|不适用|-+)?$", re.IGNORECASE)


@dataclass
class ExactCheck:
    key: str
    label: str  # 字段的中文名
    ds160_value: str  # 表上的写法；没填是空字符串
    ds160_raw: str  # 表上那一栏原样的内容（没填时可能是 "DOES NOT APPLY"）
    material_values: list[str]
    result: Result


def is_blank(value: str) -> bool:
    """表上这一栏算不算没填。DS-160 上勾了 "Does Not Apply" 的也算。"""
    return bool(_BLANK.match(value.strip()))


def _plain(value: str) -> str:
    text = unicodedata.normalize("NFKC", value).casefold()
    return re.sub(r"[\W_]+", "", text)


def norm_date(value: str) -> str:
    """把常见写法的日期归成 YYYY-MM-DD；认不出来就返回去掉标点后的原文。"""
    text = unicodedata.normalize("NFKC", value).strip().casefold()
    # 2026-08-17、2026.08.17、2026/8/17、2026 年 8 月 17 日
    if m := re.search(r"(\d{4})\s*[-./年]\s*(\d{1,2})\s*[-./月]\s*(\d{1,2})", text):
        y, mo, d = m.groups()
        return f"{int(y):04d}-{int(mo):02d}-{int(d):02d}"
    # 17 AUGUST 2026、17-AUG-2026
    if m := re.search(r"(\d{1,2})[\s\-./]*([a-z]{3,9})[\s\-./,]*(\d{4})", text):
        d, name, y = m.groups()
        if name in _MONTHS:
            return f"{int(y):04d}-{_MONTHS[name]:02d}-{int(d):02d}"
    # August 17, 2026
    if m := re.search(r"([a-z]{3,9})[\s\-./]*(\d{1,2})[\s,]+(\d{4})", text):
        name, d, y = m.groups()
        if name in _MONTHS:
            return f"{int(y):04d}-{_MONTHS[name]:02d}-{int(d):02d}"
    return _plain(text)


def _norm_phone(value: str) -> str:
    digits = re.sub(r"\D", "", unicodedata.normalize("NFKC", value))
    digits = digits.removeprefix("00")
    # 中国手机号前面的国家码不算差别
    return digits[2:] if len(digits) == 13 and digits.startswith("86") else digits


_NORMALIZERS = {"birth_date": norm_date, "phone": _norm_phone}


def run_exact_checks(form: list[FormField], facts: dict[str, list[str]]) -> list[ExactCheck]:
    """facts：事实底稿里各字段的取值（key → 各材料的写法）。两边都没有的字段不列。"""
    checks = []
    for key in SENSITIVE_KEYS:
        raw = next((f.value.strip() for f in form if f.key == key), "")
        ours = "" if is_blank(raw) else raw
        theirs = [v for v in facts.get(key, []) if v.strip()]
        if not ours and not theirs:
            continue
        if not ours:
            result: Result = "ds160_blank"
        elif not theirs:
            result = "no_material"
        elif key == "home_address":
            result = "unverifiable"
        else:
            norm = _NORMALIZERS.get(key, _plain)
            matches = [norm(v) == norm(ours) for v in theirs]
            result = "same" if all(matches) else "partly" if any(matches) else "different"
        checks.append(ExactCheck(key, field_label(key), ours, raw, theirs, result))
    return checks
