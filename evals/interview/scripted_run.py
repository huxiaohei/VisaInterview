"""按剧本跑一场模拟面签（文字），打印完整转写、追问点覆盖情况和每句决定的耗时。验收和调提示词用。

直接调控制层（app.interview.service），不经过 HTTP，也不需要另开后台任务进程。
要用真实模型，个案要已经有事实底稿（最好做过预检）：

    cd backend && LLM_PROVIDER=anthropic uv run python ../evals/interview/scripted_run.py \
        --case 林晓雯 --script ../evals/interview/case-b-sim-zh.toml

--case 可以是个案的 ID，也可以是申请人姓名（取最新的一个）。结果另存到 evals/results/（不进 git）。
每句决定的超时用环境变量 INTERVIEW_DECIDE_TIMEOUT_SECONDS 调（默认值见 config.py）。

剧本是一个 TOML 文件（例子见同目录的 case-b-*.toml）：

    mode = "simulation"            # 或 "training"
    language = "zh"                # 或 "en"
    categories = ["work"]          # 只有训练模式用
    default_reply = "就是这样。"    # 没有规则对得上时说的话

    [[answers]]
    category = "travel_history"    # 这条规则用于哪个类别的题（不写就不限类别）
    match = ["拒签", "refus"]      # 主问题里有其中一个词才用这条；不写就是该类别通用
    note = "故意隐瞒拒签史"         # 给人看的说明，会印在转写里
    replies = ["没有。", "哦，2024 年被拒过一次。"]   # 依次用于这道题的第 1、2、3……次回答
    # 训练模式里 replies 还可以写 "@hint"（要提示）、"@retry"（重答）、"@next"（下一题）

先找关键词对得上的规则，再找只写了类别的；都是从上往下，先对上的先用。一条规则只用于一道题。
"""

import argparse
import asyncio
import json
import statistics
import sys
import tomllib
import uuid
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "backend"), str(ROOT)]

from sqlalchemy import select  # noqa: E402

from app.core.config import get_settings  # noqa: E402
from app.core.db import get_engine, session_scope  # noqa: E402
from app.core.domain_models import Case  # noqa: E402
from app.core.enums import InterviewMode  # noqa: E402
from app.interview import jobs, service  # noqa: E402
from app.interview.bank import CATEGORY_LABELS  # noqa: E402
from app.interview.config import get_interview_settings  # noqa: E402
from app.interview.schemas import ASSESSMENT_LABELS, VERDICT_LABELS  # noqa: E402
from app.modules import discover  # noqa: E402

RESULTS_DIR = ROOT / "evals" / "results"
MAX_TURNS = 60


async def find_case(ref: str) -> Case:
    async with session_scope() as db:
        try:
            case = await db.get(Case, uuid.UUID(ref))
        except ValueError:
            stmt = select(Case).where(Case.applicant_name == ref).order_by(Case.created_at.desc())
            case = (await db.scalars(stmt)).first()
        if case is None:
            raise SystemExit(f"找不到个案：{ref}")
        return case


class Script:
    def __init__(self, data: dict) -> None:
        self.mode = InterviewMode(data.get("mode", "simulation"))
        self.language = data.get("language", "zh")
        self.categories = data.get("categories", [])
        self.default_reply = data.get("default_reply", "就是这样。")
        self.rules = data.get("answers", [])
        self._by_question: dict[str, dict] = {}
        self._used: set[int] = set()
        self._count: dict[str, int] = {}

    def _rule_for(self, question_id: str, question: str, category: str) -> dict:
        if question_id in self._by_question:
            return self._by_question[question_id]
        text = question.lower()
        chosen: dict = {}
        # 先找写了关键词的规则（类别也要对得上，没写类别的不限），再找只写了类别的
        for by_keyword in (True, False):
            for n, rule in enumerate(self.rules):
                if n in self._used:
                    continue
                if rule.get("category") not in (None, category):
                    continue
                words = [w.lower() for w in rule.get("match", [])]
                if (by_keyword and any(w in text for w in words)) or (
                    not by_keyword and not words and rule.get("category") == category
                ):
                    chosen = rule
                    self._used.add(n)
                    break
            if chosen:
                break
        self._by_question[question_id] = chosen
        return chosen

    def next_reply(self, question_id: str, question: str, category: str) -> tuple[str, str]:
        """这道题接下来说什么。返回（要说的话或 @命令，剧本里的说明）。"""
        rule = self._rule_for(question_id, question, category)
        n = self._count.get(question_id, 0)
        self._count[question_id] = n + 1
        replies = rule.get("replies", [])
        if n < len(replies):
            return replies[n], rule.get("note", "")
        fallback = "@next" if self.mode == InterviewMode.training else self.default_reply
        return fallback, rule.get("note", "")


async def run(args: argparse.Namespace) -> str:
    discover()
    script = Script(tomllib.loads(Path(args.script).read_text(encoding="utf-8")))
    case = await find_case(args.case)
    settings = get_settings()
    isettings = get_interview_settings()
    out: list[str] = []

    def say(line: str = "") -> None:
        print(line, flush=True)
        out.append(line)

    async with session_scope() as db:
        session = await service.create_session(
            db, case.id, script.mode, script.language, script.categories
        )
        session_id = session.id
    # 准备任务直接在这里跑（不依赖后台任务进程）；队列里那条留给 worker 时它会发现已处理过
    async with session_scope() as db:
        await jobs.prepare(db, {"session_id": str(session_id)})
    async with session_scope() as db:
        strategy = service.session_strategy(await service.get_session(db, session_id))
    assert strategy is not None

    mode_label = "仿真" if script.mode == InterviewMode.simulation else "训练"
    say(f"# 模拟面签：{case.applicant_name}，{mode_label}，语言 {script.language}")
    say()
    say(f"- 场次：{session_id}")
    models = {
        "default": settings.LLM_DEFAULT_MODEL,
        "strong": settings.LLM_STRONG_MODEL,
        "fast": settings.LLM_FAST_MODEL,
    }
    tiers = {
        "逐句决定": isettings.DECIDE_TIER,
        "点评": isettings.COACH_TIER,
        "面试策略": isettings.PLAN_TIER,
    }
    used = "；".join(f"{k} {t}（{models[t]}）" for k, t in tiers.items())
    say(f"- 模型档位：{used}，{settings.LLM_PROVIDER}")
    say(f"- 每句决定的超时：{isettings.DECIDE_TIMEOUT_SECONDS:g} 秒")
    say(
        f"- 事实底稿：第 {strategy.fact_sheet_version} 版，"
        f"{'基于 DS-160' if strategy.based_on_ds160 else '未基于 DS-160（以材料的事实底稿为准）'}"
    )
    say(f"- 公司口径：{strategy.company_reference}；策略由 {strategy.generated_by} 生成")
    say()
    say("## 面试策略（申请人不可见）")
    say()
    for item in strategy.items:
        points = f"，覆盖 {'、'.join(item.point_ids)}" if item.point_ids else ""
        core = "，必问" if item.core else ""
        say(
            f"- {item.id}［{CATEGORY_LABELS[item.category]}｜{item.source}"
            f"{' ' + item.bank_id if item.bank_id else ''}{core}{points}］{item.text}"
        )
        if item.expected:
            say(f"  - 底稿相关事实：{item.expected}")
    say()
    say("## 对话")
    say()

    async with session_scope() as db:
        decision = await service.start_interview(db, session_id)
    for _ in range(MAX_TURNS):
        tag = "（兜底）" if decision.fallback else ""
        who = "教练" if decision.speaker == "coach" else "面试官"
        say(f"**{who}**〔{decision.action}，{decision.latency_ms} 毫秒{tag}〕：{decision.text}")
        if decision.session_status != "in_progress":
            break
        async with session_scope() as db:
            transcript = await service.get_transcript(db, session_id)
        seg = transcript.segments[-1]
        reply, note = script.next_reply(seg.question_id, seg.question, seg.category)
        async with session_scope() as db:
            if reply.startswith("@"):
                say(f"**申请人**（点按钮）：{reply[1:]}")
                decision = await service.command(db, session_id, reply[1:])
            else:
                say(f"**申请人**：{reply}" + (f"　〔剧本说明：{note}〕" if note else ""))
                decision = await service.decide(db, session_id, reply)
        say()

    async with session_scope() as db:
        transcript = await service.get_transcript(db, session_id)
        state = service.session_state(await service.get_state_row(db, session_id))
    assert state is not None

    say()
    say("## 转写记录（按题分段，评估报告读的就是这个）")
    say()
    for seg in transcript.segments:
        points = f"，追问点 {'、'.join(seg.point_ids)}" if seg.point_ids else ""
        say(f"### 第 {seg.index} 题（{CATEGORY_LABELS[seg.category]}，{seg.source}{points}）")
        for e in seg.exchanges:
            reason = f"　〔原因：{e.reason}〕" if e.reason else ""
            say(f"- 〔{e.kind}〕问：{e.question}{reason}")
            if e.answer is None:
                say("  - （没有回答）")
                continue
            label = ASSESSMENT_LABELS.get(e.assessment or "", "没有判断（兜底）")
            note = f"：{e.assessment_note}" if e.assessment_note else ""
            say(f"  - 答：{e.answer or '（沉默）'}")
            if script.mode == InterviewMode.simulation:
                say(f"  - 判断：{label}{note}")
            for hint in e.hints:
                say(f"  - 提示：{hint}")
            if e.feedback:
                say(f"  - 点评：{e.feedback}")
        say(f"- 是否追问：{'是' if seg.followed_up else '否'}")
        say()

    if strategy.followup_points:
        say("## 预检追问点的覆盖情况")
        say()
        say("| 追问点 | 等级 | 题单里对应的题 | 实际问到 |")
        say("|---|---|---|---|")
        asked = {seg.question_id for seg in transcript.segments}
        for p in strategy.followup_points:
            items = [i.id for i in strategy.items if p.id in i.point_ids]
            hit = [i for i in items if i in asked]
            say(
                f"| {p.id} {p.title} | {p.level.value} | {'、'.join(items) or '（没有）'} | "
                f"{'是（' + '、'.join(hit) + '）' if hit else '否'} |"
            )
        say()

    judged = [d for d in state.decisions if d.llm_ms is not None]
    say("## 每句决定的耗时")
    say()
    if judged:
        total = [d.latency_ms for d in judged]
        ok = [d.llm_ms for d in judged if not d.fallback]
        say(f"- 调了模型的决定：{len(judged)} 次；兜底：{sum(d.fallback for d in judged)} 次")
        say(f"- 耗时（含兜底）：中位数 {statistics.median(total):.0f} 毫秒，最大 {max(total)} 毫秒")
        if ok:
            say(
                f"- 模型调用成功的那些：中位数 {statistics.median(ok):.0f} 毫秒，"
                f"最大 {max(ok)} 毫秒，超过 3 秒的 {sum(1 for m in ok if m > 3000)} 次"
            )
        say("- 逐次：" + "、".join(f"{d.latency_ms}{'*' if d.fallback else ''}" for d in judged))
    other = [d for d in state.decisions if d.llm_ms is None]
    say(f"- 没调模型的决定（开场、沉默、打断、按钮）：{len(other)} 次")
    if transcript.verdict:
        say()
        say(f"**模拟结论：{VERDICT_LABELS[transcript.verdict]['zh']}**（{state.verdict_by}）")

    text = "\n".join(out) + "\n"
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    target = RESULTS_DIR / f"interview-{stamp}-{Path(args.script).stem}"
    target.mkdir(parents=True, exist_ok=True)
    (target / "run.md").write_text(text, encoding="utf-8")
    (target / "transcript.json").write_text(
        json.dumps(transcript.model_dump(mode="json"), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    (target / "strategy.json").write_text(
        json.dumps(strategy.model_dump(mode="json"), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    (target / "decisions.json").write_text(
        json.dumps(
            [d.model_dump(mode="json") for d in state.decisions], ensure_ascii=False, indent=2
        ),
        encoding="utf-8",
    )
    print(f"\n结果存在：{target}")
    await get_engine().dispose()
    return text


def main() -> None:
    parser = argparse.ArgumentParser(description="按剧本跑一场模拟面签")
    parser.add_argument("--case", required=True, help="个案 ID 或申请人姓名")
    parser.add_argument("--script", required=True, help="剧本文件（TOML）")
    asyncio.run(run(parser.parse_args()))


if __name__ == "__main__":
    main()
