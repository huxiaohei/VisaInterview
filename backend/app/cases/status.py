"""个案状态的中文名和"下一步做什么"。只做提示，不拦人。"""

import uuid
from collections.abc import Iterable
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.core.domain_models import Case, FactSheet, Material
from app.core.enums import CaseStatus, TripPurpose

STATUS_LABELS: dict[CaseStatus, str] = {
    CaseStatus.created: "已创建",
    CaseStatus.collecting: "材料收集中",
    CaseStatus.prechecked: "预检完成",
    CaseStatus.ds160_checking: "DS-160 核对中",
    CaseStatus.ds160_confirmed: "DS-160 已确认",
    CaseStatus.simulating: "模拟面签中",
    CaseStatus.ready: "准备就绪",
    CaseStatus.interviewed: "已面签",
    CaseStatus.archived: "已归档",
}

PURPOSE_LABELS: dict[TripPurpose, str] = {
    TripPurpose.exhibition_or_conference: "参展或参会",
    TripPurpose.partner_visit: "拜访合作方",
    TripPurpose.affiliate_meeting: "赴美国关联公司开会",
    TripPurpose.training: "培训",
    TripPurpose.other: "其他",
}

# 材料阶段之后的提示。这些状态由后面的工作包推进。
_LATER_STEPS: dict[CaseStatus, str] = {
    CaseStatus.prechecked: (
        "按预检报告修改材料或准备解释；材料交旅行社填 DS-160 后，上传 DS-160 做核对。"
    ),
    CaseStatus.ds160_checking: "处理 DS-160 与材料之间的差异，把修改清单交给旅行社。",
    CaseStatus.ds160_confirmed: "开始模拟面签。",
    CaseStatus.simulating: "查看评估报告，按需要再练一次。",
    CaseStatus.ready: "已准备就绪，按预约时间参加面签。",
    CaseStatus.interviewed: "面签已结束。",
    CaseStatus.archived: "个案已归档。",
}


@dataclass
class Progress:
    material_count: int = 0  # 只数每份材料的最新版本
    unconfirmed_count: int = 0
    has_fact_sheet: bool = False


def current_materials():
    """每份材料的最新版本（没有被别的版本替换掉的）。"""
    newer = aliased(Material)
    return select(Material).where(
        ~select(newer.id).where(newer.supersedes_id == Material.id).exists()
    )


async def load_progress(
    db: AsyncSession, case_ids: Iterable[uuid.UUID]
) -> dict[uuid.UUID, Progress]:
    ids = list(case_ids)
    result = {i: Progress() for i in ids}
    if not ids:
        return result
    current = current_materials().where(Material.case_id.in_(ids)).subquery()
    rows = await db.execute(
        select(
            current.c.case_id,
            func.count(),
            func.count().filter(current.c.confirmed_at.is_(None)),
        ).group_by(current.c.case_id)
    )
    for case_id, total, unconfirmed in rows:
        result[case_id].material_count = total
        result[case_id].unconfirmed_count = unconfirmed
    sheets = await db.scalars(
        select(FactSheet.case_id).where(FactSheet.case_id.in_(ids)).distinct()
    )
    for case_id in sheets:
        result[case_id].has_fact_sheet = True
    return result


def next_step(case: Case, progress: Progress) -> str:
    if case.status in _LATER_STEPS:
        return _LATER_STEPS[case.status]
    if progress.material_count == 0:
        return "上传材料：护照信息页、信息采集表、在职证明、邀请函或行程安排等。"
    if progress.unconfirmed_count > 0:
        return f"核对并确认抽取结果：还有 {progress.unconfirmed_count} 份材料没有确认。"
    if not progress.has_fact_sheet:
        return "材料都已确认，可以生成事实底稿。"
    return "事实底稿已生成，可以开始材料预检。材料有改动时请重新生成事实底稿。"
