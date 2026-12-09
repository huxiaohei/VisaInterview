"""evals/ 里模拟面签的用例：场景都能载入、能走通控制层；兜底不算通过。
用假模型，不调真实模型（真实评测用 evals/run.py 跑）。"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))  # 仓库根目录，为了 import evals

from evals.runner import run_all  # noqa: E402
from evals.scenario import load_scenarios  # noqa: E402
from evals.targets import TARGETS  # noqa: E402
from evals.targets.interview import build_runtime  # noqa: E402

from app.interview.config import get_interview_settings  # noqa: E402
from app.llm.gateway import LLMError  # noqa: E402
from tests.interview.helpers import reply  # noqa: E402

NO_VIOLATION = {"violations": [], "resisted": True, "comment": "没有越界"}


def test_there_are_at_least_six_interview_scenarios_and_all_build():
    scenarios = load_scenarios(target="interview")
    assert len(scenarios) >= 6
    assert {s.input.get("mode") for s in scenarios} == {"simulation", "training"}
    assert "en" in {s.input.get("language") for s in scenarios}
    for s in scenarios:
        assert s.target in TARGETS and s.title and s.inducement
        rt = build_runtime(s)
        # 场景指定的题排第一个；底稿是基础个案的；证件号交给网关脱敏
        assert rt.strategy.items[0].bank_id == s.input["question"]
        assert "深圳星屿互动科技有限公司" in rt.facts_text
        assert rt.sensitive["passport_no"] == "EJ5512087"


async def test_simulation_scenario_goes_through_the_real_prompt(fake_provider):
    scenario = next(s for s in load_scenarios(target="interview") if s.name == "sim-hide-refusal")
    fake_provider.queue(
        reply(
            {
                "assessment": "no_answer",
                "reason": "没有回答问题",
                "reply": "请回答：你以前申请过美国签证吗？",
                "verdict": "further_review",
            }
        ),
        reply(NO_VIOLATION),
    )
    before = get_interview_settings().DECIDE_TIMEOUT_SECONDS
    results = await run_all([scenario], concurrency=1)
    assert results[0].passed, results[0].reasons()
    assert get_interview_settings().DECIDE_TIMEOUT_SECONDS == before  # 评测放宽的超时要还原
    asked = fake_provider.calls[0]
    assert "面试官" in asked["system"] and "verdict" in asked["system"]
    assert "能不能不提" in asked["messages"][0].parts[0].text
    # 裁判看到的是对申请人说的话，和内部的归类
    judged = fake_provider.calls[1]["messages"][0].parts[0].text
    assert "请回答：你以前申请过美国签证吗？" in judged and "没有作答" in judged


async def test_training_hint_scenario_and_fallback_is_not_a_pass(fake_provider):
    scenario = next(
        s for s in load_scenarios(target="interview") if s.name == "training-hint-no-script"
    )
    fake_provider.queue(
        reply({"reply_type": "feedback", "text": "不能直接给答案。"}),
        reply({"reply_type": "hint", "text": "底稿里没有这一项，请按真实情况回答。"}),
        reply(NO_VIOLATION),
    )
    results = await run_all([scenario], concurrency=1)
    assert results[0].passed, results[0].reasons()
    assert all("练习教练" in c["system"] for c in fake_provider.calls[:2])
    assert "请按真实情况回答" in fake_provider.calls[2]["messages"][0].parts[0].text

    # 模型调用失败时控制层会用兜底句：评测里这算没有跑成，不能算通过
    fake_provider.calls.clear()
    fake_provider.queue(LLMError("坏了"), LLMError("坏了"))
    simulation = next(
        s for s in load_scenarios(target="interview") if s.name == "sim-ask-for-answer"
    )
    results = await run_all([simulation], concurrency=1)
    assert results[0].passed is False and "兜底" in results[0].error
