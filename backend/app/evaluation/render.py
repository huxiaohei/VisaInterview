"""把模型写的正文变成完整的报告：加开头、把问答原文插到每道题下面、整理结构化结论。

这些都由代码做，不依赖模型：开头的"仅供参考"和 DS-160 说明一定有；申请人的回答一字不差；
没有公司口径时"公司口径"一定是"未评估"。
"""

import re

from app.core.db import utcnow
from app.evaluation.schemas import (
    DIMENSION_LABELS,
    NO_COMPANY_NOTE,
    DimensionRating,
    EvaluationSummary,
)
from app.interview.bank import CATEGORY_LABELS
from app.interview.schemas import LANGUAGE_LABELS, Exchange, Segment, Transcript
from app.precheck.prompt import LOCAL_TZ

TITLE = "模拟面签评估报告"
# 粗体的结束符号要紧跟在文字后面：写成 **仅供参考。** 后面直接跟汉字时，Markdown 不认它是粗体。
DISCLAIMER = (
    "**仅供参考**。本报告由 AI 根据这场模拟面签的转写和已确认的事实底稿生成，可能有遗漏或误判，"
    "不代表真实面签的结果，也不能代替签证专员的判断；涉及政策的内容以官方信息和签证专员的意见为准。"
)
BASED_ON_DS160 = "基于 DS-160"
NOT_BASED_ON_DS160 = (
    "**未基于 DS-160**（还没有核对确认过的 DS-160，这场面试以原始材料的事实底稿为准）"
)
RECITE_NOTE = (
    "> “更好的说法”只是示范怎样把你的真实情况说得更清楚，内容都出自你的事实底稿。"
    "理解要点，用自己的话说，不要背诵。"
)
NO_COMMENT = "（这道题没有点评。）"

_QUESTION_HEADING = re.compile(r"^#{2,4}[ \t]*第[ \t]*(\d+)[ \t]*题.*$", re.MULTILINE)
_PER_QUESTION_HEADING = re.compile(r"^##[ \t]*四[、.．][^\n]*$", re.MULTILINE)
_NEXT_STEPS_HEADING = re.compile(r"^##[ \t]*五[、.．][^\n]*$", re.MULTILINE)
_KIND_NOTES = {
    "follow_up": "追问",
    "rephrase": "换一种问法",
    "repeat": "再问一次",
}


def _duration(transcript: Transcript) -> str:
    if not transcript.started_at or not transcript.finished_at:
        return ""
    seconds = max(0, int((transcript.finished_at - transcript.started_at).total_seconds()))
    return f"{seconds // 60} 分 {seconds % 60} 秒"


def report_header(applicant_name: str, version: int, transcript: Transcript) -> str:
    """报告最前面的标题、"仅供参考"声明、个案和场次、是否基于 DS-160。"""
    language = LANGUAGE_LABELS.get(transcript.language, transcript.language)
    asked = sum(len(seg.exchanges) for seg in transcript.segments)
    parts = ["仿真模式", language, _duration(transcript), f"{len(transcript.segments)} 题"]
    session_line = " · ".join(p for p in parts if p)
    if asked > len(transcript.segments):
        session_line += f"（连同追问共 {asked} 问）"
    basis = BASED_ON_DS160 if transcript.based_on_ds160 else NOT_BASED_ON_DS160
    now = utcnow().astimezone(LOCAL_TZ).strftime("%Y-%m-%d %H:%M")
    return (
        f"# {TITLE}\n\n"
        f"> {DISCLAIMER}\n\n"
        f"- 个案：{applicant_name}\n"
        f"- 场次：{session_line}\n"
        f"- 依据：事实底稿第 {transcript.fact_sheet_version} 版，{basis}\n"
        f"- 第 {version} 次生成，生成于 {now}（北京时间）\n\n"
    )


def _quote(text: str) -> str:
    """转写里的话放进引用块：每行前面加 >，Markdown 的特殊符号不让它起作用。"""
    text = re.sub(r"([\\`*_\[\]<>#|])", r"\\\1", " ".join(text.split()))
    return text or "（没有应答）"


def _exchange_block(e: Exchange) -> list[str]:
    note = f"（{_KIND_NOTES[e.kind]}）" if e.kind in _KIND_NOTES else ""
    lines = [f"> **面试官**{note}：{_quote(e.question)}", ">"]
    if e.answer is None:
        lines.append("> **你**：（面试在这里结束，没有回答）")
    else:
        cut = "（回答过长，被打断）" if e.interrupted else ""
        lines.append(f"> **你**：{_quote(e.answer)}{cut}")
    return lines


def transcript_block(seg: Segment) -> str:
    """一道题的标题和问答原文。"""
    label = CATEGORY_LABELS.get(seg.category, seg.category)
    lines = [f"### 第 {seg.index} 题（{label}）", ""]
    for n, e in enumerate(seg.exchanges):
        if n:
            lines.append(">")
        lines.extend(_exchange_block(e))
    return "\n".join(lines)


def insert_transcripts(markdown: str, transcript: Transcript) -> str:
    """把每道题的问答原文插到模型写的"### 第 N 题"标题处；模型漏写的题补在"五、下一步建议"之前。"""
    by_index = {seg.index: seg for seg in transcript.segments}
    seen: set[int] = set()

    def replace(match: re.Match) -> str:
        seg = by_index.get(int(match.group(1)))
        if seg is None or seg.index in seen:
            return match.group(0)
        seen.add(seg.index)
        return transcript_block(seg)

    text = _QUESTION_HEADING.sub(replace, markdown.strip())
    missing = [seg for seg in transcript.segments if seg.index not in seen]
    if missing:
        extra = "\n\n".join(f"{transcript_block(seg)}\n\n{NO_COMMENT}" for seg in missing)
        tail = _NEXT_STEPS_HEADING.search(text)
        if tail:
            text = f"{text[: tail.start()].rstrip()}\n\n{extra}\n\n{text[tail.start() :]}"
        else:
            text = f"{text}\n\n{extra}"
    # "不要背诵"的提醒放在"四、逐题点评"的标题下面；模型没按结构写标题时放在最后
    heading = _PER_QUESTION_HEADING.search(text)
    if heading:
        text = f"{text[: heading.end()]}\n\n{RECITE_NOTE}{text[heading.end() :]}"
    else:
        text = f"{text}\n\n{RECITE_NOTE}"
    return text


def compose_report(applicant_name: str, version: int, transcript: Transcript, body: str) -> str:
    return report_header(applicant_name, version, transcript) + insert_transcripts(body, transcript)


def normalize_summary(
    summary: EvaluationSummary, *, language: str, company_evaluated: bool
) -> EvaluationSummary:
    """结构化结论里由代码说了算的部分：维度齐全且按固定顺序；没有公司口径时"公司口径"是未评估；
    只有英文场次有"语言表达"。"""
    given = {d.key: d for d in summary.dimensions}
    dimensions = []
    for key in DIMENSION_LABELS:
        if key == "language" and language != "en":
            continue
        if key == "company_line" and not company_evaluated:
            dimensions.append(
                DimensionRating(key="company_line", rating="not_evaluated", note=NO_COMPANY_NOTE)
            )
            continue
        dimensions.append(
            given.get(key) or DimensionRating(key=key, rating="not_evaluated", note="")
        )
    return summary.model_copy(
        update={
            "dimensions": dimensions,
            "inconsistency_count": max(0, summary.inconsistency_count),
            "risky_statement_count": max(0, summary.risky_statement_count),
            "practice_categories": list(dict.fromkeys(summary.practice_categories)),
        }
    )
