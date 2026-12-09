"""全局配置。从环境变量和 backend/.env 读取。"""

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=BACKEND_DIR / ".env", extra="ignore")

    DATABASE_URL: str = (
        "postgresql+asyncpg://visainterview:visainterview@localhost:54321/visainterview"
    )
    STORAGE_DIR: str = "./var/storage"
    MAX_UPLOAD_MB: int = 20

    # 用哪种接口格式调模型：
    #   fake       不联网的假模型
    #   anthropic  Anthropic Messages 格式（Anthropic 官方，或支持这种格式的中转站）
    #   openai     OpenAI Chat Completions 格式（各家通用：OpenAI 官方、DeepSeek、中转站等）
    LLM_PROVIDER: str = "fake"
    # 模型服务的地址和密钥。地址是站点根地址，不带 /v1。用真实模型时两个都必须有值。
    LLM_BASE_URL: str = ""
    LLM_KEY: str = ""
    # 用哪个模型。换模型只改这几项；pricing.py 里没有价格的模型费用记 0。
    LLM_DEFAULT_MODEL: str = "claude-opus-5-5"
    LLM_STRONG_MODEL: str = "claude-fable-5-2"
    # 快档：给对话里要人等着的调用用。网关对这一档关掉思考（模型不让关的，把推理强度调到最低）。
    LLM_FAST_MODEL: str = "claude-haiku-5-5"


@lru_cache
def get_settings() -> Settings:
    return Settings()
