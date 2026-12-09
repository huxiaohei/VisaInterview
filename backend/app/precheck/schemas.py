"""预检的数据结构：模型要返回的、存在报告里的、给其他模块读的。"""

import uuid
from typing import Literal

from pydantic import BaseModel

from app.core.enums import AdviceKind, RiskLevel

Category = Literal["completeness", "consistency", "compliance", "risk_profile", "wording"]

CATEGORY_LABELS: dict[str, str] = {
    "completeness": "完整性",
    "consistency": "一致性",
    "compliance": "合规性",
    "risk_profile": "风险画像",
    "wording": "表述风险",
}
LEVEL_LABELS: dict[RiskLevel, str] = {
    RiskLevel.high: "高",
    RiskLevel.medium: "中",
    RiskLevel.low: "低",
}
ADVICE_LABELS: dict[AdviceKind, str] = {
    AdviceKind.fix_material: "修改材料",
    AdviceKind.prepare_explanation: "准备解释",
}
LEVEL_ORDER = {RiskLevel.high: 0, RiskLevel.medium: 1, RiskLevel.low: 2}


class Issue(BaseModel):
    """报告里的一个问题。precheck_reports.issues 里存的就是它的列表。"""

    title: str
    level: RiskLevel
    category: Category
    advice_kind: AdviceKind
    summary: str  # 一两句话写清涉及的具体事实


class PrecheckOutput(BaseModel):
    """要模型一次返回的两样东西：报告正文和结构化的问题清单。"""

    report_markdown: str
    issues: list[Issue]


class FollowupPoint(BaseModel):
    """追问点：预检里"准备解释"类的问题，模拟面签要重点追问（F3-9）。"""

    title: str  # 问题标题，如"有美签拒签史"
    summary: str  # 涉及的具体事实，如"2024 年 6 月申请 B1/B2 被拒（214(b)）"
    level: RiskLevel
    category: Category
    report_id: uuid.UUID  # 出自哪份预检报告
    report_version: int
