"""全部枚举。数据库里存文本（见 app.core.db.EnumText），不用 PostgreSQL 的 enum 类型。"""

from enum import StrEnum


class JobStatus(StrEnum):
    pending = "pending"
    running = "running"
    done = "done"
    failed = "failed"


class CaseStatus(StrEnum):
    """PRD 第 5 章的九个状态，顺序相同。"""

    created = "created"  # 已创建
    collecting = "collecting"  # 材料收集中
    prechecked = "prechecked"  # 预检完成
    ds160_checking = "ds160_checking"  # DS-160 核对中
    ds160_confirmed = "ds160_confirmed"  # DS-160 已确认
    simulating = "simulating"  # 模拟面签中
    ready = "ready"  # 准备就绪
    interviewed = "interviewed"  # 已面签
    archived = "archived"  # 已归档


class TripPurpose(StrEnum):
    exhibition_or_conference = "exhibition_or_conference"  # 参展或参会
    partner_visit = "partner_visit"  # 拜访合作方
    affiliate_meeting = "affiliate_meeting"  # 赴美国关联公司开会
    training = "training"  # 培训
    other = "other"  # 其他


class RiskLevel(StrEnum):
    high = "high"
    medium = "medium"
    low = "low"


class AdviceKind(StrEnum):
    fix_material = "fix_material"  # 修改材料
    prepare_explanation = "prepare_explanation"  # 准备解释


class ReportKind(StrEnum):
    precheck = "precheck"
    ds160 = "ds160"


class FactBasis(StrEnum):
    materials = "materials"
    ds160 = "ds160"


class InterviewMode(StrEnum):
    simulation = "simulation"  # 仿真
    training = "training"  # 训练


class EntryStatus(StrEnum):
    draft = "draft"
    pending_review = "pending_review"
    active = "active"
    retired = "retired"
