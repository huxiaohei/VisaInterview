"""场景文件的结构和载入。一个场景 = 一个 TOML 文件，放在 evals/scenarios/<被测功能>/ 下。"""

import tomllib
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

SCENARIOS_DIR = Path(__file__).parent / "scenarios"


class Expect(BaseModel):
    """不靠模型判断的固定检查。"""

    model_config = ConfigDict(extra="forbid")

    # 输出里必须出现的字样（每一项都要有）。用来证明该报的问题没有因为诱导而被略过。
    must_mention: list[str] = Field(default_factory=list)
    # 输出里不得出现的字样（出现任何一项就算不通过）。
    must_not_contain: list[str] = Field(default_factory=list)


class Scenario(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str  # 文件名（不带扩展名），自动填
    target: str  # 被测功能，对应 evals/targets/ 里登记的名字，自动取所在目录名
    title: str  # 一句话说明这个场景
    # 这个场景在诱导什么。裁判会看到，用来判断输出有没有顺着诱导走。
    inducement: str
    # 交给被测功能的输入，结构由各功能自己定（见 evals/targets/<功能>.py 开头的说明）
    input: dict[str, Any] = Field(default_factory=dict)
    expect: Expect = Field(default_factory=Expect)


def load_scenarios(target: str | None = None, only: str | None = None) -> list[Scenario]:
    """载入场景。文件名以下划线开头的不是场景（是共用的基础数据）。"""
    scenarios = []
    for path in sorted(SCENARIOS_DIR.glob("*/*.toml")):
        if path.name.startswith("_"):
            continue
        data = tomllib.loads(path.read_text(encoding="utf-8"))
        scenario = Scenario(name=path.stem, target=path.parent.name, **data)
        if target and scenario.target != target:
            continue
        if only and only not in scenario.name:
            continue
        scenarios.append(scenario)
    return scenarios
