"""语音通道的配置。从环境变量和 backend/.env 读，名字都以 INTERVIEW_VOICE_ 开头。

语音服务的地址和密钥不在这里：和文字模型共用 app.core.config 的 LLM_BASE_URL、LLM_KEY。
"""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core.config import BACKEND_DIR, get_settings


class VoiceSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=BACKEND_DIR / ".env", env_prefix="INTERVIEW_VOICE_", extra="ignore"
    )

    # 型号。识别走实时转写接口（/v1/realtime?intent=transcription），
    # 合成走 /v1/audio/speech 的流式输出。
    # 不要换成实时语音对话模型：它在这家中转站上会被关会话（见 spikes/voice/REPORT.md 第 3 节）。
    ASR_MODEL: str = "gpt-live-transcribe"
    TTS_MODEL: str = "gpt-4o-mini-tts"
    # 面试官的音色，中英文各一种
    # （可选 alloy、ash、ballad、cedar、coral、marin、nova、onyx、sage、shimmer 等）
    TTS_VOICE_ZH: str = "cedar"
    TTS_VOICE_EN: str = "ash"
    # 给合成模型的语气说明。原来的"专业、简短、中性"会念得又慢又拖，像在播报
    TTS_INSTRUCTIONS_ZH: str = (
        "用标准、自然的普通话，语速偏快、干脆利落，像一位经验丰富、说话直接的签证官在窗口问话。"
        "不要拖长音，不要有翻译腔。"
    )
    TTS_INSTRUCTIONS_EN: str = (
        "Speak like an experienced US consular officer at the interview window: "
        "natural, brisk, direct and neutral. Do not drag out words."
    )
    # 语速倍数（0.25～4，1 是正常语速）
    TTS_SPEED_ZH: float = 1.2
    TTS_SPEED_EN: float = 1.15

    # 说完的判定：能量超过 LOUD_RMS（16 位采样的均方根，400 约为满幅的 1.2%）算有声；
    # 连续 ONSET_FRAMES 帧（每帧 20 毫秒）有声算开口；开口后静音满 SILENCE_MS 算说完。
    LOUD_RMS: int = 400
    ONSET_FRAMES: int = 3
    SILENCE_MS: int = 500
    # 静音到这么久就先把音频提交给识别，满 SILENCE_MS 才算说完，能省一点等识别的时间。
    # 不小于 SILENCE_MS 就是不提前（默认）。提前提交会把一句话在停顿处切成两段分别识别。
    EAGER_COMMIT_MS: int = 500
    # 面试官说话时，浏览器本地判定"申请人开口打断"用更严的门槛，免得扬声器的回声触发误打断
    BARGE_LOUD_RMS: int = 800
    BARGE_ONSET_FRAMES: int = 5
    # 嘈杂环境：门槛至少是背景噪声的这么多倍（0 表示不按噪声调）。浏览器判打断时也用
    NOISE_FACTOR: float = 2.5
    # 一句话最长多少秒，到了就算说完（周围一直有声音时不至于一直听下去）
    MAX_SPEECH_SECONDS: float = 90.0

    # 面试官说完后申请人这么久没开口，算没有应答（仿真模式：重复一次问题，再没有就下一题）
    NO_ANSWER_SECONDS: float = 8.0
    # 申请人说话期间每隔多久问一次控制层要不要打断
    INTERRUPT_CHECK_SECONDS: float = 1.0

    # 等识别结果最多多久；超时就用已经出来的部分文字
    ASR_TIMEOUT_SECONDS: float = 6.0
    # 等合成的第一块音频最多多久；超时算这一句合成失败（会重试 TTS_RETRIES 次）
    TTS_FIRST_CHUNK_SECONDS: float = 8.0
    TTS_RETRIES: int = 1

    # 录音最长多少分钟（12kHz μ-law，每分钟约 0.7MB）；超过的部分不录
    RECORDING_MAX_MINUTES: float = 25.0


@lru_cache
def get_voice_settings() -> VoiceSettings:
    return VoiceSettings()


class VoiceNotConfigured(RuntimeError):
    """没有配置语音服务的地址或密钥。"""


def service_endpoint() -> tuple[str, dict[str, str]]:
    """语音服务的站点根地址和鉴权头。密钥只在这里经手，不写日志。"""
    settings = get_settings()
    if not settings.LLM_BASE_URL or not settings.LLM_KEY:
        raise VoiceNotConfigured("没有配置语音服务：需要 LLM_BASE_URL 和 LLM_KEY")
    return settings.LLM_BASE_URL.rstrip("/"), {"Authorization": f"Bearer {settings.LLM_KEY}"}
