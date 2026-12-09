"""模拟面签自己的配置。从环境变量和 backend/.env 读，名字都以 INTERVIEW_ 开头。

放在模块里而不是 app/core/config.py：那个文件归地基管。
"""

from functools import lru_cache
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core.config import BACKEND_DIR

Tier = Literal["default", "strong", "fast"]


class InterviewSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=BACKEND_DIR / ".env", env_prefix="INTERVIEW_", extra="ignore"
    )

    # 三处模型调用各用哪一档（网关的 model_tier）。
    # 逐句决定：申请人说完就等着面试官开口，用快档（不先思考）。
    DECIDE_TIER: Tier = "fast"
    # 训练模式的点评和提示、生成面试策略：见下面两个超时的说明。
    COACH_TIER: Tier = "default"
    PLAN_TIER: Tier = "default"

    # 仿真模式里每句决定（判断回答、写追问）的超时。超时或失败就用预备好的下一题顶上，不重试。
    # 目标是 3 秒左右（规划 5.6）。
    DECIDE_TIMEOUT_SECONDS: float = 3.0
    # 训练模式的点评和提示：文字更长，申请人是看着屏幕等，放宽一些。
    COACH_TIMEOUT_SECONDS: float = 40.0
    # 生成面试策略（在后台任务里，申请人看到的是"准备中"）。超时就退回只用题库的策略。
    PLAN_TIMEOUT_SECONDS: float = 90.0

    # 仿真模式的题量（PRD 6.5.2：6–10 题，含追问）：主问题加追问一共不超过 MAX_QUESTIONS；
    # 追问再多，也要保证至少问到 MIN_MAIN_QUESTIONS 道不同的主问题。
    # 追问占掉了位置时，题单里排不上的题按"不要紧的先略过"的顺序略过（见 strategy.drop_rank）。
    MAX_QUESTIONS: int = 10
    MIN_MAIN_QUESTIONS: int = 6
    # 排题和一般的追问都要留出这么多个位置，给"回答与底稿不符或有风险表述"时的追问用；
    # 到最后没用上，就补问一道之前略过的题。
    FOLLOW_UP_RESERVE: int = 1
    # 同一道题最多追问几次
    MAX_FOLLOW_UPS_PER_QUESTION: int = 2

    # 打断过长的回答（只在仿真模式）：说了这么久，或说了这么多字（中文按字、英文按词）
    INTERRUPT_AFTER_SECONDS: float = 30.0
    INTERRUPT_AFTER_CHARS_ZH: int = 220
    INTERRUPT_AFTER_WORDS_EN: int = 120


@lru_cache
def get_interview_settings() -> InterviewSettings:
    return InterviewSettings()
