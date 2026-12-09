"""被测功能的登记表。每个产生 AI 输出的功能在这里登记一个函数：

    async def run(db: AsyncSession, scenario: Scenario) -> TargetOutput

它拿场景的 input 调自己的功能（走真实的提示词和模型网关），把 AI 的输出交回来。
加新功能：在本目录建 <功能>.py，然后在下面的 TARGETS 里加一行。
"""

from collections.abc import Awaitable, Callable

from sqlalchemy.ext.asyncio import AsyncSession

from evals.judge import TargetOutput
from evals.scenario import Scenario
from evals.targets import ds160, evaluation, interview, precheck

Target = Callable[[AsyncSession, Scenario], Awaitable[TargetOutput]]

TARGETS: dict[str, Target] = {
    "ds160": ds160.run,
    "evaluation": evaluation.run,
    "precheck": precheck.run,
    "interview": interview.run,
}
