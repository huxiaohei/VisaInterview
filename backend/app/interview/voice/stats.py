"""一场面试的语音用量和逐轮耗时。存在 interview_voice 表里（见 store.py），以后算费用、查延迟用。"""

from dataclasses import dataclass, field

_ASR_SUMS = ("requests", "seconds_sent", "seconds_billed", "reconnects")
_TTS_SUMS = ("requests", "chars", "input_tokens", "output_tokens", "failures")


def _add(base: dict, current: dict, keys: tuple[str, ...]) -> dict:
    out = {"model": current.get("model") or base.get("model", "")}
    for key in keys:
        out[key] = round(base.get(key, 0) + current.get(key, 0), 2)
    return out


@dataclass
class VoiceStats:
    # 之前各次连接累计的用量：{"asr": {...}, "tts": {...}}（不含当前这条连接）
    usage: dict = field(default_factory=dict)
    # 逐轮记录：每次面试官开口记一条（各段耗时、是否兜底、是否合并过续说……）
    turns: list[dict] = field(default_factory=list)
    connections: int = 0


def merged_usage(base: dict, asr: dict, tts: dict) -> dict:
    """之前各次连接的累计（base）加上当前这条连接的用量。

    asr：识别的请求数、送去的音频秒数、服务端计费秒数、重连次数。
    tts：合成的请求数、字符数、服务端报的 token 数、失败次数。
    """
    return {
        "asr": _add(base.get("asr", {}), asr, _ASR_SUMS),
        "tts": _add(base.get("tts", {}), tts, _TTS_SUMS),
    }
