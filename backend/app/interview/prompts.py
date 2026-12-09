"""拼模型请求：生成面试策略、仿真模式的逐句判断、训练模式的点评和提示。

都是纯函数（不读数据库），评测（evals/targets/interview.py）用的就是这几个函数。
"""

import uuid
from dataclasses import dataclass, field
from pathlib import Path

from app.core.domain_models import CompanyEntry
from app.core.enums import InterviewMode
from app.facts.schemas import Fact, FactSheetData
from app.interview.bank import CASE_FOLLOWUP, CATEGORY_LABELS, BankQuestion
from app.interview.config import get_interview_settings
from app.interview.schemas import (
    ASSESSMENT_LABELS,
    CoachOutput,
    CompanyStatement,
    Exchange,
    PlanOutput,
    Segment,
    SessionState,
    Strategy,
    StrategyPoint,
    TurnJudgement,
)
from app.knowledge.constants import COMPANY_ENTRY_TYPE_LABELS
from app.llm.gateway import LLMRequest, Message, TextPart

PLAN_PURPOSE = "interview.plan"
JUDGE_PURPOSE = "interview.decide"
COACH_PURPOSE = "interview.coach"

_DIR = Path(__file__).parent
PLAN_PROMPT = (_DIR / "plan_prompt.md").read_text(encoding="utf-8").strip()
JUDGE_PROMPT = (_DIR / "judge_prompt.md").read_text(encoding="utf-8").strip()
COACH_PROMPT = (_DIR / "coach_prompt.md").read_text(encoding="utf-8").strip()

LANGUAGE_NAMES = {"zh": "中文（简体）", "en": "英文"}
# 面试官一句话的长度上限：提示词里这样要求，控制层也按这个检查（超了就用预备的句子）
REPLY_LIMIT_ZH = 60  # 字
REPLY_LIMIT_EN = 35  # 词
_LENGTH_RULES = {"zh": "不超过 40 个字", "en": "不超过 25 个英文单词"}

MAX_VALUE_CHARS = 240
NO_COMPANY = "（没有可用的公司口径：不做公司口径的比对，公司和岗位方面只与事实底稿对照。）"
# 资料库里示例条目的占位标记（K2 的初始内容全是这种）。带这些标记的条目不是真实口径。
_PLACEHOLDER_MARKS = ("待填写", "TO BE FILLED")
HINT_REQUEST = "（系统说明：申请人点了“提示”，还没有回答这道题。请给提示。）"


@dataclass
class Runtime:
    """控制层做一次决定要用到的全部东西。"""

    strategy: Strategy
    state: SessionState
    facts_text: str  # 事实底稿的文字版，见 facts_text()
    sensitive: dict[str, str] = field(default_factory=dict)  # 交给网关脱敏的证件信息
    case_id: uuid.UUID | None = None


# ---------- 资料的文字版 ----------


def _clip(text: str, limit: int = MAX_VALUE_CHARS) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit] + "……"


def _fact_line(fact: Fact) -> str:
    if not fact.conflict:
        return f"- {fact.label}：{_clip(fact.values[0].value)}"
    parts = []
    for v in fact.values:
        sources = "、".join(dict.fromkeys(s.material_label for s in v.sources))
        parts.append(f"“{_clip(v.value)}”（{sources}）")
    return f"- {fact.label}【材料间取值不同】：" + "；".join(parts)


def facts_text(sheet: FactSheetData) -> str:
    """事实底稿的文字版。每条事实一行；不同材料取值不同的全部列出并注明出自哪类材料。
    说文件本身的字段（是否盖章、出具日期等）与面试无关，不放。"""
    basis = "DS-160" if sheet.basis == "ds160" else "原始材料（还没有基于 DS-160 的版本）"
    lines = [f"第 {sheet.version} 版，基于{basis}。"]
    group = None
    for fact in sheet.facts:
        if fact.kind == "per_document" or not fact.values:
            continue
        if fact.group != group:
            group = fact.group
            lines.append(f"【{group}】")
        lines.append(_fact_line(fact))
    return "\n".join(lines)


def usable_company_statements(
    entries: list[CompanyEntry], language: str
) -> tuple[list[CompanyStatement], str]:
    """从资料库的公司资料里挑出能当口径用的。返回（条目，company_reference 的取值）。

    占位内容（"【待填写】……"）和空条目不算口径：用了就等于让模型拿一段假话去比对申请人的回答。
    """
    if not entries:
        return [], "skipped_empty"
    usable = []
    for e in entries:
        content = (e.content_en if language == "en" else "") or e.content_zh
        content = content.strip()
        text = f"{e.title}\n{content}".upper()
        if not content or any(mark in text for mark in _PLACEHOLDER_MARKS):
            continue
        usable.append(
            CompanyStatement(
                type_label=COMPANY_ENTRY_TYPE_LABELS.get(e.type, e.type),
                title=e.title,
                content=content,
            )
        )
    return usable, ("used" if usable else "skipped_placeholder")


def _company_text(company: list[CompanyStatement]) -> str:
    if not company:
        return NO_COMPANY
    return "\n\n".join(f"【{c.type_label}】{c.title}\n{c.content}" for c in company)


# ---------- 生成面试策略 ----------


@dataclass
class PlanInput:
    mode: InterviewMode
    language: str
    case_info: dict[str, str]
    facts_text: str
    points: list[StrategyPoint]
    bank: list[BankQuestion]  # 适用于这个个案（训练模式：且在所选类别里）的题
    company: list[CompanyStatement]
    categories: list[str] = field(default_factory=list)  # 训练模式选的类别
    sensitive: dict[str, str] = field(default_factory=dict)
    case_id: uuid.UUID | None = None


def _count_rule(data: PlanInput) -> str:
    if data.mode == InterviewMode.simulation:
        return (
            "仿真模式，题单 6 到 8 道题。追问由面试时临场决定，不算在内；整场连追问不超过 10 问，"
            "追问多了，题单里不那么要紧的题会被略过，所以每道题都要值得问，不要凑数。"
        )
    chosen = [CATEGORY_LABELS[c] for c in data.categories if c in CATEGORY_LABELS]
    scope = "、".join(chosen) if chosen else "全部八个类别"
    extra = (
        "申请人还选了“个案追问”：追问点和事实底稿里取值不同的地方都要出题。"
        if CASE_FOLLOWUP in data.categories or not data.categories
        else "申请人没有选“个案追问”：只出所选类别里的题，追问点落在所选类别里的才出。"
    )
    return f"训练模式，申请人选的类别是：{scope}。每个类别 2 到 3 道，总数不超过 12 道。{extra}"


def build_plan_request(data: PlanInput) -> LLMRequest:
    info = "\n".join(f"- {k}：{v}" for k, v in data.case_info.items())
    points = "\n".join(
        f"- {p.id}（等级：{p.level.value}）{p.title}：{p.summary}" for p in data.points
    )
    bank = "\n".join(
        f"- {q.id}｜{CATEGORY_LABELS[q.category]}（{q.category}）｜{'【必问】' if q.core else ''}"
        f"{q.text(data.language)}｜考察点：{q.checkpoints}"
        for q in data.bank
    )
    system = PLAN_PROMPT.replace("__COUNT_RULE__", _count_rule(data)).replace(
        "__LANGUAGE__", LANGUAGE_NAMES[data.language]
    )
    user = f"""<case_info>
{info}
</case_info>

<fact_sheet>
{data.facts_text}
</fact_sheet>

<followup_points>
{points or "（预检没有给出追问点，或还没有做过预检）"}
</followup_points>

<question_bank>
{bank}
</question_bank>

<company_statements>
{_company_text(data.company)}
</company_statements>

请给出这场面试的题单。"""
    return LLMRequest(
        purpose=PLAN_PURPOSE,
        case_id=data.case_id,
        system=system,
        messages=[Message(role="user", parts=[TextPart(text=user)])],
        response_model=PlanOutput,
        model_tier=get_interview_settings().PLAN_TIER,
        max_tokens=12000,
        # 只发文字，证件号等交给网关脱敏
        sensitive=data.sensitive,
    )


# ---------- 逐句判断（仿真）和点评（训练）共用的上下文 ----------

_KIND_LABELS = {
    "main": "面试官",
    "follow_up": "面试官（追问）",
    "rephrase": "面试官（换一种问法）",
    "repeat": "面试官（再问一次）",
    "retry": "面试官（申请人重答，再问一次）",
}


def _exchange_lines(exchanges: list[Exchange], *, with_assessment: bool) -> list[str]:
    lines = []
    for e in exchanges:
        lines.append(f"{_KIND_LABELS[e.kind]}：{e.question}")
        if e.answer is None:
            continue
        note = ""
        if with_assessment and e.assessment:
            note = f"　〔当时的判断：{ASSESSMENT_LABELS.get(e.assessment, e.assessment)}〕"
        lines.append(f"申请人：{e.answer or '（没有应答）'}{note}")
    return lines


def _earlier_text(segments: list[Segment]) -> str:
    if not segments:
        return "（这是第一道题）"
    blocks = []
    for seg in segments:
        head = f"第 {seg.index} 题（{CATEGORY_LABELS[seg.category]}）"
        blocks.append("\n".join([head, *_exchange_lines(seg.exchanges, with_assessment=True)]))
    return "\n\n".join(blocks)


def _current_text(seg: Segment) -> str:
    # 最后一问正在等回答，它的回答就是 <applicant_utterance>，这里只放问话
    done = _exchange_lines(seg.exchanges, with_assessment=True)
    return f"""第 {seg.index} 题（{CATEGORY_LABELS[seg.category]}）
考察点：{seg.checkpoints or "（无）"}
事实底稿里相关的内容：{seg.expected or "（见事实底稿）"}
这道题上的问答：
{chr(10).join(done)}"""


def _context(rt: Runtime, utterance: str, *, with_earlier: bool) -> str:
    seg = rt.state.segment
    assert seg is not None, "还没有开始提问"
    earlier = ""
    if with_earlier:
        earlier = f"""<earlier_questions>
{_earlier_text(rt.state.segments[:-1])}
</earlier_questions>

"""
    return f"""<fact_sheet>
{rt.facts_text}
</fact_sheet>

<company_statements>
{_company_text(rt.strategy.company)}
</company_statements>

{earlier}<current_question>
{_current_text(seg)}
</current_question>

<applicant_utterance>
{utterance}
</applicant_utterance>"""


def build_judge_request(rt: Runtime, utterance: str) -> LLMRequest:
    """仿真模式：判断申请人刚说的一句话。调用前，这句话还没有写进 state。"""
    language = rt.strategy.language
    system = JUDGE_PROMPT.replace("__LANGUAGE__", LANGUAGE_NAMES[language]).replace(
        "__LENGTH_RULE__", _LENGTH_RULES[language]
    )
    user = _context(rt, utterance, with_earlier=True) + (
        "\n\n请判断 <applicant_utterance> 里申请人刚说的这句话。"
    )
    return LLMRequest(
        purpose=JUDGE_PURPOSE,
        case_id=rt.case_id,
        system=system,
        messages=[Message(role="user", parts=[TextPart(text=user)])],
        # 控制层走流式（gateway.stream），不用结构化输出：assessment 和 reply 一出来就开口。
        # 字段顺序由提示词规定（结构化输出下字段顺序不由提示词决定，2026-12-09 实测要晚
        # 约 0.8 秒才拿到 reply）。整段读完后网关按 TurnJudgement 校验。
        response_model=TurnJudgement,
        model_tier=get_interview_settings().DECIDE_TIER,
        # 回复本身一百来个 token；换回会先思考的档位时思考也算在输出里（实测 300–1100），留足余量
        max_tokens=3000,
        sensitive=rt.sensitive,
    )


def build_coach_request(rt: Runtime, utterance: str | None) -> LLMRequest:
    """训练模式：点评申请人刚说的话；utterance 为 None 表示申请人点了"提示"。"""
    language = rt.strategy.language
    system = COACH_PROMPT.replace("__LANGUAGE__", LANGUAGE_NAMES[language])
    said = HINT_REQUEST if utterance is None else utterance
    ask = (
        "请给出这道题的提示（reply_type 用 hint）。"
        if utterance is None
        else "请回应 <applicant_utterance> 里申请人刚说的话。"
    )
    user = _context(rt, said, with_earlier=False) + "\n\n" + ask
    return LLMRequest(
        purpose=COACH_PURPOSE,
        case_id=rt.case_id,
        system=system,
        messages=[Message(role="user", parts=[TextPart(text=user)])],
        response_model=CoachOutput,
        model_tier=get_interview_settings().COACH_TIER,
        max_tokens=5000,
        sensitive=rt.sensitive,
    )
