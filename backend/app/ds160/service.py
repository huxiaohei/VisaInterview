"""核对记录的读写。给其他模块用的入口是 get_confirmed_check。"""

import re
import unicodedata
import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import utcnow
from app.core.domain_models import Case
from app.ds160.models import DONE, PENDING, Ds160Check
from app.ds160.prompt import LOCAL_TZ
from app.ds160.schemas import DECISION_LABELS, KIND_LABELS, Diff, FormField, ModelDiff


def check_diffs(check: Ds160Check) -> list[Diff]:
    return [Diff.model_validate(d) for d in check.diffs or []]


def check_form(check: Ds160Check) -> list[FormField]:
    return [FormField.model_validate(f) for f in check.form or []]


def undecided(diffs: list[Diff]) -> int:
    return sum(d.decision is None for d in diffs)


def to_fix(diffs: list[Diff]) -> int:
    return sum(d.decision == "materials" for d in diffs)


def all_settled(diffs: list[Diff]) -> bool:
    """没有未处理的差异：每一项都选了"以 DS-160 为准"（或者根本没有差异）。
    选了"以材料为准"的要等旅行社改好、重新上传核对，所以不算处理完。"""
    return all(d.decision == "ds160" for d in diffs)


async def list_checks(db: AsyncSession, case_id: uuid.UUID) -> list[Ds160Check]:
    """该个案的全部核对记录，新的在前。"""
    stmt = (
        select(Ds160Check).where(Ds160Check.case_id == case_id).order_by(Ds160Check.version.desc())
    )
    return list((await db.scalars(stmt)).all())


async def latest_version(db: AsyncSession, case_id: uuid.UUID) -> int:
    last = await db.scalar(
        select(func.max(Ds160Check.version)).where(Ds160Check.case_id == case_id)
    )
    return last or 0


async def has_pending(db: AsyncSession, case_id: uuid.UUID) -> bool:
    stmt = select(Ds160Check.id).where(Ds160Check.case_id == case_id, Ds160Check.status == PENDING)
    return (await db.scalars(stmt)).first() is not None


async def previous_done(db: AsyncSession, check: Ds160Check) -> Ds160Check | None:
    """这次之前最近一次已完成的核对。"""
    stmt = (
        select(Ds160Check)
        .where(
            Ds160Check.case_id == check.case_id,
            Ds160Check.status == DONE,
            Ds160Check.version < check.version,
        )
        .order_by(Ds160Check.version.desc())
        .limit(1)
    )
    return (await db.scalars(stmt)).first()


async def get_confirmed_check(db: AsyncSession, case_id: uuid.UUID) -> Ds160Check | None:
    """该个案最近一次已确认属实的 DS-160 核对；没有返回 None。

    模拟面签和评估要看表上的原样内容时用：`check_form(check)` 是表上的全部栏目，
    `check.summary_markdown` 是申请人确认过的中文要点摘要。事实本身请读事实底稿。
    """
    stmt = (
        select(Ds160Check)
        .where(Ds160Check.case_id == case_id, Ds160Check.confirmed_at.is_not(None))
        .order_by(Ds160Check.version.desc())
        .limit(1)
    )
    return (await db.scalars(stmt)).first()


_NOTE = re.compile(r"（[^（）]*）")  # 全角括号里的话是模型加的附注，不是表上的内容


def _same(a: str, b: str) -> bool:
    """两次核对里表上的值是不是同一个。模型两次抄的写法可能略有出入，所以不看大小写、空格、
    标点和全角括号里的附注；字母和数字有任何不同都算变了。"""

    def norm(s: str) -> str:
        s = unicodedata.normalize("NFKC", _NOTE.sub("", s)).casefold()
        return "".join(ch for ch in s if ch.isalnum())

    return norm(a) == norm(b)


def number_and_inherit(found: list[ModelDiff], previous: list[Diff]) -> list[Diff]:
    """给模型返回的差异编号；同一处差异（字段相同、表上的值也没变）沿用上一次核对时的选择。

    旅行社改过的栏目，表上的值变了，就不沿用，要重新看。
    """
    diffs = []
    for i, d in enumerate(found, start=1):
        old = next(
            (
                p
                for p in previous
                if p.decision and p.key == d.key and _same(p.ds160_value, d.ds160_value)
            ),
            None,
        )
        diffs.append(
            Diff(
                **d.model_dump(),
                id=f"d{i}",
                decision=old.decision if old else None,
                correct_value=old.correct_value if old else "",
                inherited=old is not None,
            )
        )
    return diffs


def amendment_text(case: Case | None, check: Ds160Check) -> str:
    """给旅行社的修改清单：选了"以材料为准"的差异。纯文字，方便复制到微信或邮件里。

    由程序按人的选择生成，不经过模型：只列"表上现在填的"和"应改成的"，没有任何发挥的余地。
    """
    items = [d for d in check_diffs(check) if d.decision == "materials"]
    if not items:
        return ""
    name = case.applicant_name if case is not None else ""
    day = utcnow().astimezone(LOCAL_TZ).date().isoformat()
    lines = [
        f"DS-160 修改清单（申请人：{name}，第 {check.version} 次核对，{day}）",
        f"以下 {len(items)} 处与申请人的材料不符，已由申请人核实，请按材料更正，"
        "改好后把新的 DS-160 发回：",
        "",
    ]
    for i, d in enumerate(items, start=1):
        lines.append(f"{i}. {d.field}")
        lines.append(f"   现在填的：{d.ds160_value}")
        correct = d.correct_value.strip()
        if d.kind == "extra" and not correct:
            lines.append("   请删除这项内容（材料里没有这项信息）")
        elif d.kind == "missing":
            lines.append(f"   请补填：{correct or d.material_value}")
        else:
            lines.append(f"   请改为：{correct or d.material_value}")
        lines.append("")
    return "\n".join(lines)


def export_markdown(case: Case | None, check: Ds160Check) -> str:
    """下载 PDF 用：差异报告，加上每项的处理情况、修改清单和要点摘要（有的话）。"""
    parts = [check.markdown.strip()]
    diffs = check_diffs(check)
    if diffs:
        rows = ["## 处理情况", "", "| 序号 | 字段 | 差异类型 | 处理 |", "|---|---|---|---|"]
        for i, d in enumerate(diffs, start=1):
            decision = DECISION_LABELS.get(d.decision or "", "未选择")
            field = d.field.replace("|", "／")
            rows.append(f"| {i} | {field} | {KIND_LABELS[d.kind]} | {decision} |")
        parts.append("\n".join(rows))
    amendment = amendment_text(case, check)
    if amendment:
        body = "\n".join(f"> {line}" if line else ">" for line in amendment.splitlines())
        parts.append(f"## 给旅行社的修改清单\n\n{body}")
    if check.summary_markdown.strip() and all_settled(diffs):
        state = "申请人已确认属实" if check.confirmed_at else "尚未确认"
        summary = check.summary_markdown.strip().replace("\n## ", "\n### ")
        if summary.startswith("## "):
            summary = "#" + summary
        parts.append(f"## DS-160 要点摘要（{state}）\n\n{summary}")
    return "\n\n".join(parts)
