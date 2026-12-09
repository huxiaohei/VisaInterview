"""音频小工具。

全链路的实时音频是 24kHz 单声道 16 位 PCM，每帧 20 毫秒；录音存成 12kHz μ-law 的 WAV。

都是纯函数，不碰网络和磁盘。不用标准库的 audioop（3.13 起没有了）。
"""

import array
import math
import struct
from functools import cache

RATE = 24000
FRAME_MS = 20
FRAME_SAMPLES = RATE * FRAME_MS // 1000
FRAME_BYTES = FRAME_SAMPLES * 2
RECORD_RATE = RATE // 2


def samples_of(pcm: bytes) -> array.array:
    """把 16 位 PCM 字节读成采样数组；末尾不足一个采样的字节丢掉。"""
    out = array.array("h")
    out.frombytes(pcm[: len(pcm) // 2 * 2])
    return out


def rms(frame: bytes) -> float:
    """一帧的能量（16 位采样的均方根）。"""
    samples = samples_of(frame)
    if not samples:
        return 0.0
    return math.sqrt(sum(x * x for x in samples) / len(samples))


def downsample(pcm: bytes) -> array.array:
    """24kHz → 12kHz：相邻两个采样取平均。录音用，够听清人声。"""
    samples = samples_of(pcm)
    return array.array(
        "h", ((samples[i] + samples[i + 1]) // 2 for i in range(0, len(samples) - 1, 2))
    )


def mix(a: array.array, b: array.array) -> array.array:
    """两路叠在一起，超出范围的削平；长短不一时短的那路后面当作静音。"""
    if len(a) < len(b):
        a, b = b, a
    out = array.array("h", a)
    for i, x in enumerate(b):
        out[i] = max(-32768, min(32767, out[i] + x))
    return out


# ---------- μ-law（G.711）：一个采样压成一个字节 ----------

_BIAS = 0x84
_CLIP = 32635


def _encode_one(sample: int) -> int:
    sign = 0x80 if sample < 0 else 0
    sample = min(abs(sample), _CLIP) + _BIAS
    exponent, mask = 7, 0x4000
    while exponent > 0 and not sample & mask:
        exponent -= 1
        mask >>= 1
    mantissa = (sample >> (exponent + 3)) & 0x0F
    return ~(sign | (exponent << 4) | mantissa) & 0xFF


def _decode_one(code: int) -> int:
    code = ~code & 0xFF
    sample = (((code & 0x0F) << 3) + _BIAS << ((code >> 4) & 7)) - _BIAS
    return -sample if code & 0x80 else sample


@cache
def _encode_table() -> bytes:
    """下标是把采样当作无符号 16 位数时的值。"""
    return bytes(_encode_one(i if i < 32768 else i - 65536) for i in range(65536))


@cache
def _decode_table() -> list[int]:
    return [_decode_one(i) for i in range(256)]


def mulaw_encode(samples: array.array) -> bytes:
    unsigned = array.array("H")
    unsigned.frombytes(samples.tobytes())
    return bytes(map(_encode_table().__getitem__, unsigned))


def mulaw_decode(data: bytes) -> array.array:
    return array.array("h", map(_decode_table().__getitem__, data))


# ---------- WAV ----------


def wav_mulaw(data: bytes, rate: int = RECORD_RATE) -> bytes:
    """把 μ-law 数据包成 WAV 文件（单声道）。Chrome、Edge 的 <audio> 可以直接播放。"""
    fmt = struct.pack("<HHIIHHH", 7, 1, rate, rate, 1, 8, 0)
    chunks = (
        b"WAVE"
        + b"fmt "
        + struct.pack("<I", len(fmt))
        + fmt
        + b"fact"
        + struct.pack("<II", 4, len(data))
        + b"data"
        + struct.pack("<I", len(data))
        + data
    )
    return b"RIFF" + struct.pack("<I", len(chunks)) + chunks


def wav_payload(wav: bytes) -> bytes:
    """取出 WAV 文件里的音频数据（data 块）。不是 WAV 或没有 data 块时返回空。"""
    if wav[:4] != b"RIFF" or wav[8:12] != b"WAVE":
        return b""
    pos = 12
    while pos + 8 <= len(wav):
        name, size = wav[pos : pos + 4], struct.unpack("<I", wav[pos + 4 : pos + 8])[0]
        if name == b"data":
            return wav[pos + 8 : pos + 8 + size]
        pos += 8 + size + (size & 1)
    return b""


def wav_seconds(wav: bytes, rate: int = RECORD_RATE) -> float:
    return len(wav_payload(wav)) / rate
