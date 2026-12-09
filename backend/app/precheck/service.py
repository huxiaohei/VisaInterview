"""预检报告的读取。给其他模块用的入口是 get_followup_points。"""

import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import AdviceKind
from app.precheck.models import DONE, PENDING, PrecheckReport
from app.precheck.schemas import LEVEL_ORDER, FollowupPoint, Issue


def report_issues(report: PrecheckReport) -> list[Issue]:
    return [Issue.model_validate(i) for i in report.issues or []]


async def list_reports(db: AsyncSession, case_id: uuid.UUID) -> list[PrecheckReport]:
    """该个案的全部预检报告，新的在前。"""
    stmt = (
        select(PrecheckReport)
        .where(PrecheckReport.case_id == case_id)
        .order_by(PrecheckReport.version.desc())
    )
    return list((await db.scalars(stmt)).all())


async def next_version(db: AsyncSession, case_id: uuid.UUID) -> int:
    last = await db.scalar(
        select(func.max(PrecheckReport.version)).where(PrecheckReport.case_id == case_id)
    )
    return (last or 0) + 1


async def has_pending(db: AsyncSession, case_id: uuid.UUID) -> bool:
    stmt = select(PrecheckReport.id).where(
        PrecheckReport.case_id == case_id, PrecheckReport.status == PENDING
    )
    return (await db.scalars(stmt)).first() is not None


async def get_latest_done_report(db: AsyncSession, case_id: uuid.UUID) -> PrecheckReport | None:
    """该个案最近一份已完成的预检报告；没有返回 None。进行中和失败的不算。"""
    stmt = (
        select(PrecheckReport)
        .where(PrecheckReport.case_id == case_id, PrecheckReport.status == DONE)
        .order_by(PrecheckReport.version.desc())
        .limit(1)
    )
    return (await db.scalars(stmt)).first()


async def get_followup_points(db: AsyncSession, case_id: uuid.UUID) -> list[FollowupPoint]:
    """该个案的追问点：最近一份已完成的预检报告里"准备解释"类的问题（F3-9）。

    模拟面签用它决定重点追问什么。按等级从高到低排。还没做过预检、或最近一次预检里没有
    这类问题时返回空列表。重新预检后以新报告为准。
    """
    report = await get_latest_done_report(db, case_id)
    if report is None:
        return []
    points = [
        FollowupPoint(
            title=i.title,
            summary=i.summary,
            level=i.level,
            category=i.category,
            report_id=report.id,
            report_version=report.version,
        )
        for i in report_issues(report)
        if i.advice_kind == AdviceKind.prepare_explanation
    ]
    return sorted(points, key=lambda p: LEVEL_ORDER[p.level])
