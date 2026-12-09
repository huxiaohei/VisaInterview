"""DS-160 核对的数据结构：模型要返回的、存在核对记录里的。"""

from typing import Literal

from pydantic import BaseModel

DiffKind = Literal["mismatch", "missing", "extra", "spelling"]
Decision = Literal["ds160", "materials"]

KIND_LABELS: dict[str, str] = {
    "mismatch": "信息不一致",
    "missing": "DS-160 漏填",
    "extra": "DS-160 多出",
    "spelling": "译法或拼写",
}
DECISION_LABELS: dict[str, str] = {"ds160": "以 DS-160 为准", "materials": "以材料为准"}


class FormField(BaseModel):
    """DS-160 上的一栏。ds160_checks.form 里存的就是它的列表。"""

    section: str  # 所在的部分，照表上的英文标题，如 "Travel Information"
    label: str  # 栏目名，照表上的英文
    label_zh: str  # 栏目的中文名
    value: str  # 填的内容，照抄；没填是空字符串
    # 对应事实底稿的哪个字段（app.materials.catalog.FIELDS 的 key）；清单里没有的是模型自拟的英文名
    key: str


class Extraction(BaseModel):
    """抽取这一步要模型返回的。"""

    is_ds160: bool  # 上传的文件是不是 DS-160（草稿、确认页或申请表打印页）
    fields: list[FormField]
    notes: str  # 看不清、被遮挡、缺页等需要告诉使用者的情况；没有就空着


class ModelDiff(BaseModel):
    """模型返回的一项差异。"""

    key: str  # 事实底稿的字段名；底稿里没有这个字段时用表上那一栏的 key
    field: str  # 字段的中文名加表上的英文栏目名，如"入职日期（Present Employer - Start Date）"
    ds160_value: str  # DS-160 的值，照抄；没填写"（未填）"
    material_value: str  # 原始材料的值和出处；材料里没有写"（材料中没有）"
    kind: DiffKind
    note: str  # 一句话说明差在哪


class CompareOutput(BaseModel):
    """比对这一步要模型返回的两样东西：报告正文和结构化的差异清单。"""

    report_markdown: str
    diffs: list[ModelDiff]


class SummaryOutput(BaseModel):
    summary_markdown: str


class Diff(ModelDiff):
    """存下来的一项差异：模型给的内容加上人的选择。"""

    id: str  # 这次核对里的编号：d1、d2……
    decision: Decision | None = None  # 没选是 None
    correct_value: str = ""  # 选"以材料为准"时可以写明应改成什么；不写就用 material_value
    inherited: bool = False  # 选择是从上一次核对沿用过来的
