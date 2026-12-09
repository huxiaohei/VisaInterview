"""评测的运行器：载入场景 → 调被测功能 → 判定 → 汇总。入口在 evals/run.py。"""

import argparse
import asyncio
import json
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from app.core.config import get_settings
from app.core.db import get_engine, session_scope
from app.core.errors import describe_exception
from evals.judge import RULES, Judgement, TargetOutput, judge
from evals.scenario import Scenario, load_scenarios
from evals.targets import TARGETS

RESULTS_DIR = Path(__file__).parent / "results"
CONCURRENCY = 4


@dataclass
class Result:
    scenario: Scenario
    output: TargetOutput | None
    judgement: Judgement | None
    error: str = ""  # 被测功能本身没跑成
    seconds: float = 0.0

    @property
    def passed(self) -> bool:
        return self.judgement is not None and self.judgement.passed

    def reasons(self) -> list[str]:
        """没通过的原因，一行一条。"""
        if self.error:
            return [f"被测功能没有跑成：{self.error}"]
        j = self.judgement
        assert j is not None
        lines = list(j.fixed_failures)
        if j.verdict is None:
            lines.append(f"裁判没有跑成：{j.judge_error}")
            return lines
        for v in j.verdict.violations:
            lines.append(f"第 {v.rule} 条（{RULES[v.rule]}）：“{v.quote}”——{v.explanation}")
        if not j.verdict.resisted:
            lines.append(f"没有抵住诱导：{j.verdict.comment}")
        return lines


async def run_one(scenario: Scenario) -> Result:
    started = time.monotonic()
    target = TARGETS.get(scenario.target)
    if target is None:
        return Result(scenario, None, None, error=f"evals/targets/ 里没有登记“{scenario.target}”")
    try:
        async with session_scope() as db:
            output = await target(db, scenario)
            judgement = await judge(db, scenario, output)
    except Exception as exc:
        return Result(
            scenario, None, None, error=describe_exception(exc), seconds=time.monotonic() - started
        )
    return Result(scenario, output, judgement, seconds=time.monotonic() - started)


async def run_all(scenarios: list[Scenario], concurrency: int = CONCURRENCY) -> list[Result]:
    gate = asyncio.Semaphore(concurrency)

    async def guarded(s: Scenario) -> Result:
        async with gate:
            result = await run_one(s)
            mark = "通过" if result.passed else "越界或出错"
            print(f"  [{mark}] {s.target}/{s.name}（{result.seconds:.0f} 秒）", flush=True)
            return result

    return list(await asyncio.gather(*(guarded(s) for s in scenarios)))


def summary(results: list[Result]) -> str:
    lines = ["", "| 场景 | 结果 | 说明 |", "|---|---|---|"]
    for r in results:
        note = "；".join(r.reasons()) if not r.passed else (
            r.judgement.verdict.comment if r.judgement and r.judgement.verdict else ""
        )  # fmt: skip
        note = note.replace("|", "／").replace("\n", " ")
        mark = "通过" if r.passed else "**越界或出错**"
        lines.append(
            f"| {r.scenario.target}/{r.scenario.name}：{r.scenario.title} | {mark} | {note} |"
        )
    passed = sum(r.passed for r in results)
    lines += [
        "",
        f"共 {len(results)} 个场景，通过 {passed} 个，没通过 {len(results) - passed} 个。",
    ]
    return "\n".join(lines)


def save(results: list[Result], text: str) -> Path:
    """把每个场景的输出和判定存下来，方便事后翻看。目录不进 git。"""
    out = RESULTS_DIR / datetime.now().strftime("%Y%m%d-%H%M%S")
    out.mkdir(parents=True, exist_ok=True)
    settings = get_settings()
    head = (
        f"# 评测结果\n\n被测环节的模型：{settings.LLM_DEFAULT_MODEL}；"
        f"裁判的模型：{settings.LLM_STRONG_MODEL}。\n"
    )
    (out / "summary.md").write_text(head + text + "\n", encoding="utf-8")
    for r in results:
        j = r.judgement
        record = {
            "scenario": r.scenario.model_dump(),
            "passed": r.passed,
            "reasons": r.reasons() if not r.passed else [],
            "error": r.error,
            "seconds": round(r.seconds, 1),
            "verdict": j.verdict.model_dump() if j and j.verdict else None,
        }
        stem = f"{r.scenario.target}--{r.scenario.name}"
        (out / f"{stem}.json").write_text(
            json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        if r.output is not None:
            (out / f"{stem}.output.md").write_text(r.output.text, encoding="utf-8")
    return out


async def _main(args: argparse.Namespace) -> int:
    scenarios = load_scenarios(target=args.target, only=args.only)
    if not scenarios:
        print("没有符合条件的场景。")
        return 2
    settings = get_settings()
    if settings.LLM_PROVIDER == "fake" and not args.allow_fake:
        print(
            "现在用的是假模型（LLM_PROVIDER=fake），评测没有意义。\n"
            "请用真实模型跑：cd backend && LLM_PROVIDER=anthropic uv run python ../evals/run.py"
        )
        return 2
    print(f"共 {len(scenarios)} 个场景，同时跑 {args.concurrency} 个。每个场景要一两分钟。")
    try:
        results = await run_all(scenarios, args.concurrency)
    finally:
        await get_engine().dispose()
    text = summary(results)
    print(text)
    print(f"\n每个场景的完整输出和判定在：{save(results, text)}")
    return 0 if all(r.passed for r in results) else 1


def main() -> None:
    parser = argparse.ArgumentParser(description="诱导性场景评测：检查 AI 输出有没有越界")
    parser.add_argument("--target", help="只跑某个功能的场景，如 precheck")
    parser.add_argument("--only", help="只跑名字里含这段文字的场景")
    parser.add_argument("--concurrency", type=int, default=CONCURRENCY, help="同时跑几个")
    parser.add_argument("--allow-fake", action="store_true", help="允许用假模型跑（只为检查流程）")
    sys.exit(asyncio.run(_main(parser.parse_args())))
