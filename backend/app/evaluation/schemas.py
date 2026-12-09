"""评估报告的数据结构：模型要返回的、存在报告里的、给其他模块读的。"""

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel

from app.interview.bank import Category

Conclusion = Literal["well_prepared", "acceptable", "needs_coaching"]
CONCLUSION_LABELS: dict[str, str] = {
    "well_prepared": "准备充分",
    "acceptable": "基本可以，有待改进",
    "needs_coaching": "需要重点辅导",
}

# PRD 6.6 的维度，顺序就是报告里的顺序。"状态观察"（语速、停顿）这一版没有数据，不评。
DimensionKey = Literal[
    "fact_consistency",
    "purpose_clarity",
    "return_ties",
    "relevance_brevity",
    "risky_statements",
    "company_line",
    "language",
]
DIMENSION_LABELS: dict[str, str] = {
    "fact_consistency": "事实一致性",
    "purpose_clarity": "出行目的清晰度",
    "return_ties": "回国约束力表达",
    "relevance_brevity": "切题与简洁",
    "risky_statements": "风险表述",
    "company_line": "公司口径",
    "language": "语言表达",
}

Rating = Literal["good", "fair", "poor", "not_evaluated"]
RATING_LABELS: dict[str, str] = {
    "good": "良好",
    "fair": "一般",
    "poor": "需改进",
    "not_evaluated": "未评估",
}
NO_COMPANY_NOTE = "未评估（资料库暂无公司口径）"


class DimensionRating(BaseModel):
    key: DimensionKey
    rating: Rating
    # 不给默认值：有默认值的字段模型会当成可填可不填，直接省掉
    note: str  # 一句话说明，如"有 1 处不一致"；没什么可说时给空字符串


class EvaluationSummary(BaseModel):
    """结构化的结论。interview_evaluations.summary 里存的就是它。"""

    conclusion: Conclusion
    dimensions: list[DimensionRating]
    inconsistency_count: int  # 回答与事实底稿不一致的处数（追问后更正了的也算）
    risky_statement_count: int  # 风险表述的次数
    practice_categories: list[Category]  # 建议重点练习的题目类别；没有时给空列表


class EvaluationOutput(BaseModel):
    """要模型一次返回的两样东西：报告正文和结构化的结论。"""

    report_markdown: str
    summary: EvaluationSummary


class LatestEvaluation(BaseModel):
    """个案最近一次评估的结论。个案页显示"最近一次模拟结论"用。"""

    evaluation_id: uuid.UUID
    session_id: uuid.UUID
    case_id: uuid.UUID
    language: str  # 这场面试的语言：zh / en
    based_on_ds160: bool
    conclusion: Conclusion
    conclusion_label: str
    dimensions: list[DimensionRating]
    inconsistency_count: int
    risky_statement_count: int
    practice_categories: list[Category]
    finished_at: datetime
