"""生成一场面试的策略（F5-4）：必问题、该个案的追问点、基于事实底稿的针对性问题、公司相关题。

    data, company_reference = await gather_plan_input(db, case, sheet, mode, language)  # 读库
    strategy = await prepare_strategy(db, data, sheet, company_reference)  # 调模型，失败有兜底

模型给出题单后由 assemble_items 把关：题库题一律用题库原文，必问题缺了补上，题数卡在范围内。
模型没成时退回 fallback_items：只用题库排一份题单，面试照样能进行，只是没有针对性的题。
"""

import logging

from sqlalchemy.ext.asyncio import AsyncSession

from app.cases.status import PURPOSE_LABELS
from app.core.domain_models import Case
from app.core.enums import FactBasis, InterviewMode, RiskLevel, TripPurpose
from app.core.errors import describe_exception
from app.facts.schemas import FactSheetData
from app.interview.bank import (
    CASE_FOLLOWUP,
    CATEGORY_LABELS,
    CATEGORY_ORDER,
    BankQuestion,
    applicable_questions,
)
from app.interview.config import get_interview_settings
from app.interview.prompts import (
    PlanInput,
    build_plan_request,
    facts_text,
    usable_company_statements,
)
from app.interview.schemas import PlanItem, PlanOutput, Strategy, StrategyPoint
from app.knowledge.service import get_company_entries
from app.llm.gateway import LLMError, complete
from app.precheck.prompt import sensitive_values
from app.precheck.service import get_followup_points

logger = logging.getLogger(__name__)

PLAN_ATTEMPTS = 2  # 题单一个追问点都没覆盖时，最多一共要几次
SIM_MIN_ITEMS = 6
SIM_MAX_ITEMS = 8
TRAINING_MAX_ITEMS = 12
TRAINING_PER_CATEGORY = 3


def _case_info(case: Case) -> dict[str, str]:
    purposes = "、".join(PURPOSE_LABELS.get(TripPurpose(p), p) for p in case.purposes)
    return {
        "申请人": case.applicant_name,
        "部门": case.applicant_department or "未填",
        "岗位": case.applicant_position or "未填",
        "出行目的类型": purposes or "未填",
        "计划出行": f"{case.planned_start or '未填'} 至 {case.planned_end or '未填'}",
        "是否首次申请美签": "是" if case.is_first_time else "否",
    }


def _bank_categories(categories: list[str]) -> list[str] | None:
    chosen = [c for c in categories if c in CATEGORY_LABELS]
    # 只选了"个案追问"时也给题库：模型出针对性的题要参照，兜底时也得有题可问
    return chosen or None


async def gather_plan_input(
    db: AsyncSession,
    case: Case,
    sheet: FactSheetData,
    mode: InterviewMode,
    language: str,
    categories: list[str] | None = None,
) -> tuple[PlanInput, str]:
    """从数据库读出制定策略要用的资料。返回（资料，company_reference 的取值）。"""
    categories = list(categories or [])
    points = [
        StrategyPoint(id=f"P{i}", title=p.title, summary=p.summary, level=p.level)
        for i, p in enumerate(await get_followup_points(db, case.id), start=1)
    ]
    company, company_reference = usable_company_statements(await get_company_entries(db), language)
    bank = applicable_questions(
        is_first_time=case.is_first_time,
        purposes=list(case.purposes),
        categories=_bank_categories(categories) if mode == InterviewMode.training else None,
    )
    data = PlanInput(
        mode=mode,
        language=language,
        case_info=_case_info(case),
        facts_text=facts_text(sheet),
        points=points,
        bank=bank,
        company=company,
        categories=categories,
        sensitive=sensitive_values(sheet),
        case_id=case.id,
    )
    return data, company_reference


def _bank_item(q: BankQuestion, language: str, **extra) -> PlanItem:
    return PlanItem(
        id="",
        source="bank",
        bank_id=q.id,
        category=q.category,
        text=q.text(language),
        alt_text=q.alt_text(language),
        checkpoints=q.checkpoints,
        core=q.core,
        **extra,
    )


def _in_scope(item: PlanItem, data: PlanInput) -> bool:
    """训练模式：这道题在不在申请人选的范围里。"""
    if data.mode != InterviewMode.training or not data.categories:
        return True
    if item.category in data.categories:
        return True
    return CASE_FOLLOWUP in data.categories and item.source in ("followup_point", "fact_sheet")


def _numbered(items: list[PlanItem]) -> list[PlanItem]:
    # 稳定排序：同一类别里保持原来的先后
    items = sorted(items, key=lambda i: CATEGORY_ORDER[i.category])
    return [item.model_copy(update={"id": f"Q{n}"}) for n, item in enumerate(items, start=1)]


def fallback_items(data: PlanInput) -> list[PlanItem]:
    """不靠模型、只用题库排的题单。"""
    bank = data.bank
    if data.mode == InterviewMode.training:
        chosen: list[BankQuestion] = []
        for category in CATEGORY_LABELS:
            same = sorted((q for q in bank if q.category == category), key=lambda q: not q.core)
            chosen += same[:TRAINING_PER_CATEGORY]
        return _numbered([_bank_item(q, data.language) for q in chosen[:TRAINING_MAX_ITEMS]])

    chosen = [q for q in bank if q.core]
    # 不够就每个还没有题的类别补一道，再不够按题库顺序补
    for q in bank:
        if len(chosen) >= SIM_MAX_ITEMS:
            break
        if q not in chosen and all(c.category != q.category for c in chosen):
            chosen.append(q)
    for q in bank:
        if len(chosen) >= SIM_MIN_ITEMS:
            break
        if q not in chosen:
            chosen.append(q)
    return _numbered([_bank_item(q, data.language) for q in chosen[:SIM_MAX_ITEMS]])


def drop_rank(item: PlanItem, levels: dict[str, RiskLevel]) -> int:
    """题太多、或面试时题量不够时，先去掉哪道题：数越小越先去掉。"""
    if not item.core and not item.point_ids:
        return 0  # 既不是必问、也不对应追问点
    if not item.core and all(levels.get(p) == RiskLevel.low for p in item.point_ids):
        return 1  # 只对应低等级的追问点
    if item.core and not item.point_ids:
        return 2  # 通用的必问题
    if any(levels.get(p) == RiskLevel.high for p in item.point_ids):
        return 5  # 对应高等级追问点的题：最后才略过
    if item.core:
        return 4  # 必问题，同时对应追问点
    return 3  # 对应中等级追问点的针对性题


def drop_key(item: PlanItem, levels: dict[str, RiskLevel], index: int) -> tuple[int, int, int]:
    """面试中题量不够时略过谁：取这个值最小的。先看 drop_rank；同一档里，对应的追问点越靠后
    （预检里排得越后、越不要紧）越先略过；再相同就先略过题单里排在后面的。"""
    numbers = [int(p[1:]) for p in item.point_ids if p[1:].isdigit()]
    return drop_rank(item, levels), -min(numbers, default=0), -index


def assemble_items(data: PlanInput, output: PlanOutput) -> list[PlanItem]:
    """把模型给的题单整理成最终的题单。"""
    bank = {q.id: q for q in data.bank}
    known_points = {p.id for p in data.points}
    items: list[PlanItem] = []
    used_bank: set[str] = set()
    for q in output.questions:
        point_ids = [p for p in dict.fromkeys(q.point_ids) if p in known_points]
        if q.source == "bank":
            source = bank.get(q.bank_id)
            if source is None or source.id in used_bank:
                continue  # 编了一个题库里没有的编号，或重复了
            used_bank.add(source.id)
            item = _bank_item(
                source, data.language, expected=q.expected.strip(), point_ids=point_ids
            )
        else:
            if not q.text.strip():
                continue
            if q.source == "company" and not data.company:
                continue  # 没有公司口径时不出公司口径题（不让模型自己设想口径）
            item = PlanItem(
                id="",
                source=q.source,
                category=q.category,
                text=q.text.strip(),
                alt_text=q.alt_text.strip(),
                checkpoints=q.checkpoints.strip(),
                expected=q.expected.strip(),
                point_ids=point_ids,
            )
        if _in_scope(item, data):
            items.append(item)

    if data.mode == InterviewMode.training:
        if not items:
            return fallback_items(data)
        return _numbered(items[:TRAINING_MAX_ITEMS])

    # 仿真：必问题不在题单里就补上，除非同一类别里已经有一道针对这个个案的题（它替代了通用的问法）
    for q in data.bank:
        replaced = any(i.category == q.category and i.source != "bank" for i in items)
        if q.core and not replaced and all(i.bank_id != q.id for i in items):
            items.append(_bank_item(q, data.language))
    # 太多：按"不要紧的先去掉"的顺序减到上限，同一档里先去掉排在后面的
    levels = {p.id: p.level for p in data.points}
    while len(items) > SIM_MAX_ITEMS:
        ranked = [(drop_rank(item, levels), -n) for n, item in enumerate(items)]
        items.pop(-min(ranked)[1])
    # 太少：从题库补
    for q in data.bank:
        if len(items) >= SIM_MIN_ITEMS:
            break
        if all(i.bank_id != q.id for i in items):
            items.append(_bank_item(q, data.language))
    return _numbered(items)


def build_strategy(
    data: PlanInput,
    sheet: FactSheetData,
    company_reference: str,
    items: list[PlanItem],
    *,
    generated_by: str,
    report_id=None,
    llm_call_id=None,
    model: str = "",
) -> Strategy:
    covered = {p for item in items for p in item.point_ids}
    return Strategy(
        mode=data.mode,
        language=data.language,
        categories=data.categories,
        fact_sheet_id=sheet.id,
        fact_sheet_version=sheet.version,
        fact_basis=sheet.basis,
        based_on_ds160=sheet.basis == FactBasis.ds160,
        company_reference=company_reference,
        company=data.company,
        precheck_report_id=report_id,
        followup_points=data.points,
        uncovered_point_ids=[p.id for p in data.points if p.id not in covered],
        items=items,
        max_questions=get_interview_settings().MAX_QUESTIONS,
        generated_by=generated_by,
        llm_call_id=llm_call_id,
        model=model,
    )


async def prepare_strategy(
    db: AsyncSession,
    data: PlanInput,
    sheet: FactSheetData,
    company_reference: str,
    *,
    report_id=None,
) -> Strategy:
    """调模型出题单；超时或失败时退回只用题库的题单。不抛模型方面的异常。"""
    timeout = get_interview_settings().PLAN_TIMEOUT_SECONDS
    known = {p.id for p in data.points}
    try:
        # 实测模型偶尔交回一份很短、一个追问点都没覆盖的题单：有追问点时再要一次，第二次的照用
        for _ in range(PLAN_ATTEMPTS):
            request = build_plan_request(data).model_copy(update={"timeout_seconds": timeout})
            resp = await complete(db, request)
            assert isinstance(resp.parsed, PlanOutput)
            if not known or any(known & set(q.point_ids) for q in resp.parsed.questions):
                break
            logger.warning("面试策略没有覆盖任何预检追问点（共 %d 个）", len(known))
    except LLMError as exc:
        logger.warning("生成面试策略没有成功，退回题库题单：%s", describe_exception(exc))
        return build_strategy(
            data,
            sheet,
            company_reference,
            fallback_items(data),
            generated_by="fallback",
            report_id=report_id,
        )
    assert isinstance(resp.parsed, PlanOutput)
    return build_strategy(
        data,
        sheet,
        company_reference,
        assemble_items(data, resp.parsed),
        generated_by="model",
        report_id=report_id,
        llm_call_id=resp.call_id,
        model=resp.model,
    )
