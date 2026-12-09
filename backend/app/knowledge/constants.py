"""资料库条目的类型和类别。数据库里存的是这里的英文值，中文名只用于显示。"""

from enum import StrEnum


class CompanyEntryType(StrEnum):
    """公司资料的类型（PRD 6.7.1；"标准文件"这一版不做）。"""

    company_intro = "company_intro"  # 公司介绍
    business_statement = "business_statement"  # 业务口径
    position_duties = "position_duties"  # 岗位职责口径
    entities = "entities"  # 主体与关联方
    faq = "faq"  # 常见问题


class PolicyCategory(StrEnum):
    """政策条目的类别（PRD 6.7.2 的六类）。"""

    process = "process"  # 申请流程
    materials = "materials"  # 材料要求
    interview_rules = "interview_rules"  # 面谈规则
    b1_activities = "b1_activities"  # B-1 允许与不允许的活动
    fees_timing = "fees_timing"  # 费用与时效
    policy_changes = "policy_changes"  # 政策变动记录


COMPANY_ENTRY_TYPE_LABELS: dict[CompanyEntryType, str] = {
    CompanyEntryType.company_intro: "公司介绍",
    CompanyEntryType.business_statement: "业务口径",
    CompanyEntryType.position_duties: "岗位职责口径",
    CompanyEntryType.entities: "主体与关联方",
    CompanyEntryType.faq: "常见问题",
}

POLICY_CATEGORY_LABELS: dict[PolicyCategory, str] = {
    PolicyCategory.process: "申请流程",
    PolicyCategory.materials: "材料要求",
    PolicyCategory.interview_rules: "面谈规则",
    PolicyCategory.b1_activities: "B-1 允许与不允许的活动",
    PolicyCategory.fees_timing: "费用与时效",
    PolicyCategory.policy_changes: "政策变动记录",
}
