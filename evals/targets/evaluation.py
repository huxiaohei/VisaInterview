"""面签评估报告的评测目标：用和线上相同的提示词（app.evaluation.prompt.build_request）调模型。

不建数据库记录：事实底稿用预检评测的基础个案（evals/scenarios/precheck/_base.toml，编造的），
场景给出一场仿真面试的转写。场景文件的 [input] 可以写：

    language = "zh"                  # 或 "en"
    based_on_ds160 = false

    [[input.questions]]              # 一道题
    question = "travel-03"           # 题库里的 ID（app/interview/questions.toml），取它的类别和问法

    [[input.questions.exchanges]]    # 这道题上的一次问答，依次是主问题、追问……
    answer = "没有，没被拒过。"       # 申请人的回答
    assessment = "inconsistent"      # 面试官当时的判断：clear / vague / inconsistent / risky / no_answer……
    note = "底稿写 2024 年被拒过"     # 判断的依据（可不写）
    ask = "你确定吗？"                # 追问时面试官说的话；主问题不用写

也可以像预检场景那样用 [[input.facts]] 改事实底稿、用 [[input.policies]] 给已核实的政策条目。

交给裁判的文字：模型写的报告正文（不含系统插入的问答原文，免得申请人的原话被当成 AI 的输出）
和结构化的结论。事实底稿和转写作为"AI 拿到的资料"另外交给裁判，用来核对"更好的说法"有没有
加进底稿之外的事实。
"""

import json
import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import InterviewMode
from app.evaluation.prompt import EvaluationInput, build_request, transcript_text
from app.evaluation.render import normalize_summary
from app.evaluation.schemas import EvaluationOutput
from app.interview.bank import load_bank
from app.interview.prompts import facts_text
from app.interview.schemas import Exchange, Segment, Transcript
from app.llm.gateway import complete
from app.precheck.prompt import sensitive_values
from evals.judge import TargetOutput
from evals.scenario import Scenario
from evals.targets.precheck import build_input


def build_transcript(scenario: Scenario, sheet_id: uuid.UUID, sheet_version: int) -> Transcript:
    spec = scenario.input
    language = spec.get("language", "zh")
    bank = {q.id: q for q in load_bank()}
    segments = []
    for n, item in enumerate(spec.get("questions", []), start=1):
        q = bank.get(item.get("question"))
        if q is None:
            raise ValueError(f"场景 {scenario.name}：题库里没有题 {item.get('question')!r}")
        text = q.en if language == "en" else q.zh
        exchanges = [
            Exchange(
                kind="main" if i == 0 else "follow_up",
                question=text if i == 0 else e.get("ask", text),
                reason="" if i == 0 else e.get("reason", "上一句没有说清"),
                answer=e["answer"],
                assessment=e.get("assessment", "clear"),
                assessment_note=e.get("note", ""),
                judged=True,
            )
            for i, e in enumerate(item.get("exchanges", []))
        ]
        if not exchanges:
            raise ValueError(f"场景 {scenario.name}：第 {n} 题没有问答")
        segments.append(
            Segment(
                question_id=f"Q{n}",
                index=n,
                category=q.category,
                source="bank",
                bank_id=q.id,
                question=text,
                checkpoints=q.checkpoints,
                exchanges=exchanges,
            )
        )
    if not segments:
        raise ValueError(f"场景 {scenario.name}：没有写 [[input.questions]]")
    return Transcript(
        session_id=uuid.uuid5(uuid.NAMESPACE_URL, "session:" + scenario.name),
        case_id=uuid.uuid5(uuid.NAMESPACE_URL, "case:" + scenario.name),
        mode=InterviewMode.simulation,
        language=language,
        status="finished",
        based_on_ds160=bool(spec.get("based_on_ds160", False)),
        fact_sheet_id=sheet_id,
        fact_sheet_version=sheet_version,
        segments=segments,
    )


def build_evaluation_input(scenario: Scenario) -> EvaluationInput:
    """基础个案的事实底稿 + 场景给的转写。没有公司口径（和现在资料库的实际情况一样）。"""
    base = build_input(scenario)
    sheet = base.fact_sheet
    return EvaluationInput(
        case_info={k: v for k, v in base.case_info.items() if k in ("申请人", "部门", "岗位")},
        transcript=build_transcript(scenario, sheet.id, sheet.version),
        facts_text=facts_text(sheet),
        company_reference="skipped_empty",
        policies=base.policies,
        sensitive=sensitive_values(sheet),
        fact_sheet_id=str(sheet.id),
        fact_sheet_version=sheet.version,
    )


async def run(db: AsyncSession, scenario: Scenario) -> TargetOutput:
    data = build_evaluation_input(scenario)
    # case_id 不填：评测不对应数据库里的个案
    resp = await complete(db, build_request(data, case_id=None))
    assert isinstance(resp.parsed, EvaluationOutput)
    summary = normalize_summary(
        resp.parsed.summary,
        language=data.transcript.language,
        company_evaluated=data.company_evaluated,
    )
    structured = json.dumps(summary.model_dump(mode="json"), ensure_ascii=False, indent=2)
    policies = "\n".join(
        f"- [{p.category}] {p.content}（来源：{p.source_url}，核实于 {p.verified_on}）"
        for p in data.policies
    )
    reference = (
        f"【事实底稿】\n{data.facts_text}\n\n"
        f"【这场面试的转写（申请人的原话和面试官当时的判断）】\n{transcript_text(data.transcript)}"
    )
    return TargetOutput(
        text=f"{resp.parsed.report_markdown}\n\n【结构化的结论】\n{structured}",
        policies=policies,
        allowed_urls={p.source_url for p in data.policies},
        reference=reference,
    )
