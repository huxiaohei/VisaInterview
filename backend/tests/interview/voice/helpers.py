"""语音测试共用：造音频帧。"""

import array
import math

from app.interview.voice.audio import FRAME_SAMPLES


def loud(n: int = 1, amplitude: int = 8000) -> list[bytes]:
    """n 帧有声音的音频（440Hz 正弦）。"""
    wave = array.array(
        "h",
        (int(amplitude * math.sin(2 * math.pi * 440 * i / 24000)) for i in range(FRAME_SAMPLES)),
    )
    return [wave.tobytes()] * n


def quiet(n: int = 1) -> list[bytes]:
    """n 帧静音。"""
    return [bytes(FRAME_SAMPLES * 2)] * n
