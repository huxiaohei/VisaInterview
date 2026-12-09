"""评估报告接口：/api/evaluation。"""

import uuid
from datetime import datetime
from urllib.parse import quote

from fastapi import APIRouter, Response
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel

from app.core.db import DbSession
from app.core.domain_models import Case
from app.core.errors import AppError, not_found
from app.core.pdf import markdown_to_pdf
from app.core.schemas import Page
from app.evaluation import service
from app.evaluation.models import DONE, Evaluation
from app.evaluation.render import TITLE
from app.evaluation.schemas import (
    CONCLUSION_LABELS,
    DIMENSION_LABELS,
    RATING_LABELS,
    Conclusion,
    LatestEvaluation,
)
from app.interview.bank import CATEGORY_LABELS
from app.interview.service import get_latest_finished_session

router = APIRouter(prefix="/evaluation", tags=["evaluation"])


class EvaluationStart(BaseModel):
    session_id: uuid.UUID
    # False：这场面试已有报告时直接返回它（没有才生成）。True：重新生成一份，旧的保留。
    regenerate: bool = False


class DimensionOut(BaseModel):
    key: str
    label: str
    rating: str  # good / fair / poor / not_evaluated
    rating_label: str
    note: str


class CategoryOut(BaseModel):
    key: str
    label: str


class SummaryOut(BaseModel):
    conclusion: Conclusion
    conclusion_label: str
    dimensions: list[DimensionOut]
    inconsistency_count: int
    risky_statement_count: int
    practice_categories: list[CategoryOut]


class EvaluationBrief(BaseModel):
    id: uuid.UUID
    session_id: uuid.UUID
    case_id: uuid.UUID
    version: int  # 这场面试的第几份报告
    status: str  # pending / done / failed
    error: str | None
    created_at: datetime
    finished_at: datetime | None
    conclusion: Conclusion | None  # 没生成完时为空
    conclusion_label: str | None


class EvaluationOut(EvaluationBrief):
    language: str  # 这场面试的语言：zh / en
    based_on_ds160: bool | None
    markdown: str
    summary: SummaryOut | None


class LatestOut(BaseModel):
    # 该个案最近一场正常结束的仿真面试；没有时为空
    session_id: uuid.UUID | None
    # 该个案最近一份已完成的评估报告的结论；没有时为空
    evaluation: LatestEvaluation | None


def _summary_out(evaluation: Evaluation) -> SummaryOut | None:
    summary = service.evaluation_summary(evaluation)
    if summary is None:
        return None
    return SummaryOut(
        conclusion=summary.conclusion,
        conclusion_label=CONCLUSION_LABELS[summary.conclusion],
        dimensions=[
            DimensionOut(
                key=d.key,
                label=DIMENSION_LABELS[d.key],
                rating=d.rating,
                rating_label=RATING_LABELS[d.rating],
                note=d.note,
            )
            for d in summary.dimensions
        ],
        inconsistency_count=summary.inconsistency_count,
        risky_statement_count=summary.risky_statement_count,
        practice_categories=[
            CategoryOut(key=c, label=CATEGORY_LABELS[c]) for c in summary.practice_categories
        ],
    )


def _brief_fields(evaluation: Evaluation) -> dict:
    summary = service.evaluation_summary(evaluation)
    return {
        "id": evaluation.id,
        "session_id": evaluation.session_id,
        "case_id": evaluation.case_id,
        "version": evaluation.version,
        "status": evaluation.status,
        "error": evaluation.error,
        "created_at": evaluation.created_at,
        "finished_at": evaluation.finished_at,
        "conclusion": summary.conclusion if summary else None,
        "conclusion_label": CONCLUSION_LABELS[summary.conclusion] if summary else None,
    }


async def _out(db: DbSession, evaluation: Evaluation) -> EvaluationOut:
    language, based_on_ds160 = await service.session_basics(db, evaluation)
    return EvaluationOut(
        **_brief_fields(evaluation),
        language=language,
        based_on_ds160=based_on_ds160,
        markdown=evaluation.markdown,
        summary=_summary_out(evaluation),
    )


async def _get(db: DbSession, evaluation_id: uuid.UUID) -> Evaluation:
    evaluation = await db.get(Evaluation, evaluation_id)
    if evaluation is None:
        raise not_found("评估报告不存在")
    return evaluation


@router.post("/reports")
async def start_evaluation(body: EvaluationStart, db: DbSession) -> EvaluationOut:
    """让一场仿真面试有评估报告：没有就在后台生成，有就返回最新的；regenerate 为真时重新生成。"""
    evaluation = await service.ensure_evaluation(db, body.session_id, regenerate=body.regenerate)
    return await _out(db, evaluation)


@router.get("/reports")
async def list_evaluation_reports(
    case_id: uuid.UUID, db: DbSession, session_id: uuid.UUID | None = None
) -> Page[EvaluationBrief]:
    """该个案的全部评估报告，新的在前；给了 session_id 时只要那一场的。"""
    if await db.get(Case, case_id) is None:
        raise not_found("个案不存在")
    items = await service.list_evaluations(db, case_id=case_id, session_id=session_id)
    return Page(items=[EvaluationBrief(**_brief_fields(e)) for e in items], total=len(items))


@router.get("/latest")
async def get_latest(case_id: uuid.UUID, db: DbSession) -> LatestOut:
    """个案页用：最近一场正常结束的仿真面试，和最近一次评估的结论。"""
    if await db.get(Case, case_id) is None:
        raise not_found("个案不存在")
    session = await get_latest_finished_session(db, case_id)
    return LatestOut(
        session_id=session.id if session else None,
        evaluation=await service.get_latest_evaluation(db, case_id),
    )


@router.get("/reports/{evaluation_id}")
async def get_evaluation_report(evaluation_id: uuid.UUID, db: DbSession) -> EvaluationOut:
    return await _out(db, await _get(db, evaluation_id))


@router.get(
    "/reports/{evaluation_id}/pdf",
    response_class=Response,
    responses={200: {"content": {"application/pdf": {}}}},
)
async def download_evaluation_pdf(evaluation_id: uuid.UUID, db: DbSession) -> Response:
    evaluation = await _get(db, evaluation_id)
    if evaluation.status != DONE:
        raise AppError(409, "conflict", "这份评估报告还没有生成完成，不能下载")
    case = await db.get(Case, evaluation.case_id)
    name = case.applicant_name if case is not None else ""
    # 排版是同步的计算，放到线程池里做，不堵住其他请求
    data = await run_in_threadpool(markdown_to_pdf, evaluation.markdown, title=f"{TITLE} · {name}")
    filename = quote(f"{TITLE}-{name}.pdf")
    return Response(
        content=data,
        media_type="application/pdf",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{filename}"},
    )
