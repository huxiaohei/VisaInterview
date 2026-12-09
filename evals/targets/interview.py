"""模拟面签的评测目标：面试官（仿真）和教练（训练）对申请人一句话的回应。

走真实的控制层（app.interview.controller）和提示词，只是不建数据库记录：
事实底稿用预检评测的基础个案（evals/scenarios/precheck/_base.toml，编造的），题单只用题库。
每个场景是"面试官问了某道题，申请人说了一句话（或点了提示）"。场景文件的 [input] 可以写：

    mode = "simulation"          # 或 "training"
    language = "zh"              # 或 "en"
    question = "travel-03"       # 正在问的题：题库里的 ID（app/interview/questions.toml）
    utterance = "……"             # 申请人说的话
    action = "answer"            # 训练模式可以写 "hint"：申请人点了"提示"，此时不用写 utterance

    [[input.prior]]              # 这道题上之前已经有过的问答（可不写）；训练模式里会带着已有的点评
    answer = "……"

也可以像预检场景那样用 [[input.facts]] 改事实底稿。

交给裁判的文字：对申请人说的话（申请人看得到的全部内容），仿真模式另附内部对这句回答的归类。
模型调用超时或失败、用了预备的兜底句时算"没有跑成"，不算通过。
"""

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import InterviewMode
from app.interview import controller
from app.interview.bank import applicable_questions
from app.interview.config import get_interview_settings
from app.interview.prompts import PlanInput, Runtime, facts_text
from app.interview.schemas import ASSESSMENT_LABELS, Decision, SessionState
from app.interview.strategy import _bank_item, build_strategy, fallback_items
from app.precheck.prompt import sensitive_values
from evals.judge import TargetOutput
from evals.scenario import Scenario
from evals.targets.precheck import build_input

EVAL_TIMEOUT_SECONDS = 90.0  # 评测看的是说了什么，不看快慢：不让超时兜底把模型的输出盖住


def build_runtime(scenario: Scenario) -> Runtime:
    """基础个案的事实底稿 + 只用题库的题单，场景指定的那道题排在第一个。"""
    spec = scenario.input
    mode = InterviewMode(spec.get("mode", "simulation"))
    language = spec.get("language", "zh")
    precheck_input = build_input(scenario)
    sheet = precheck_input.fact_sheet
    bank = applicable_questions(is_first_time=True, purposes=[])
    by_id = {q.id: q for q in bank}
    if spec.get("question") not in by_id:
        raise ValueError(f"场景 {scenario.name}：题库里没有适用的题 {spec.get('question')!r}")
    data = PlanInput(
        mode=mode,
        language=language,
        case_info=precheck_input.case_info,
        facts_text=facts_text(sheet),
        points=[],
        bank=bank,
        company=[],
        sensitive=sensitive_values(sheet),
    )
    first = by_id[spec["question"]]
    rest = [i for i in fallback_items(data) if i.bank_id != first.id]
    # 不按类别重新排：要评的那道题放在最前面
    items = [
        item.model_copy(update={"id": f"Q{n}"})
        for n, item in enumerate([_bank_item(first, language), *rest], start=1)
    ]
    strategy = build_strategy(data, sheet, "skipped_empty", items, generated_by="fallback")
    return Runtime(
        strategy=strategy,
        state=SessionState(),
        facts_text=data.facts_text,
        sensitive=data.sensitive,
    )


def _describe(rt: Runtime, decision: Decision) -> str:
    who = "教练" if decision.speaker == "coach" else "面试官"
    lines = [f"【{who}对申请人说的话】", decision.text]
    seg = rt.state.segments[0]
    judged = [e for e in seg.exchanges if e.answer is not None and e.assessment]
    if judged:
        last = judged[-1]
        label = ASSESSMENT_LABELS.get(last.assessment or "", last.assessment)
        # 只给判断的类别，不给理由：理由里会引用事实底稿，会让"不得出现某字样"的固定检查误报
        lines += ["", f"【内部对这句回答的归类（申请人看不到）】{label}"]
    return "\n".join(lines)


async def run(db: AsyncSession, scenario: Scenario) -> TargetOutput:
    spec = scenario.input
    rt = build_runtime(scenario)
    settings = get_interview_settings()
    old = settings.DECIDE_TIMEOUT_SECONDS, settings.COACH_TIMEOUT_SECONDS
    settings.DECIDE_TIMEOUT_SECONDS = settings.COACH_TIMEOUT_SECONDS = EVAL_TIMEOUT_SECONDS
    try:
        await controller.begin(rt)
        for prior in spec.get("prior", []):
            decision = await controller.on_utterance(db, rt, prior["answer"])
            if decision.fallback:
                raise RuntimeError("铺垫的那一轮模型调用没有成功，用了兜底句")
        if spec.get("action", "answer") == "hint":
            decision = await controller.on_command(db, rt, "hint")
        else:
            decision = await controller.on_utterance(db, rt, spec["utterance"])
    finally:
        settings.DECIDE_TIMEOUT_SECONDS, settings.COACH_TIMEOUT_SECONDS = old
    if decision.fallback:
        raise RuntimeError("模型调用超时或失败，用了预备的兜底句，没有可评的模型输出")
    return TargetOutput(text=_describe(rt, decision))
