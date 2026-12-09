"""音频小工具：帧能量、降采样、μ-law、WAV 封装。"""

import array

from app.interview.voice import audio
from tests.interview.voice.helpers import loud, quiet


def test_rms():
    assert audio.rms(quiet()[0]) == 0
    assert 5000 < audio.rms(loud()[0]) < 6000  # 幅度 8000 的正弦，均方根约 5657
    assert audio.rms(b"") == 0
    assert audio.rms(b"\x01") == 0  # 不足一个采样


def test_downsample_halves_the_rate():
    samples = array.array("h", [100, 300, -200, -400, 7, 9])
    assert list(audio.downsample(samples.tobytes())) == [200, -300, 8]
    # 奇数个采样：最后落单的那个丢掉
    assert list(audio.downsample(samples.tobytes()[:10])) == [200, -300]


def test_mulaw_roundtrip_is_close():
    samples = array.array("h", [0, 100, -100, 1000, -1000, 12000, -12000, 32767, -32768])
    decoded = audio.mulaw_decode(audio.mulaw_encode(samples))
    for original, back in zip(samples, decoded, strict=True):
        assert abs(original - back) <= max(16, abs(original) * 0.07)


def test_wav_wraps_and_unwraps():
    data = audio.mulaw_encode(array.array("h", [0, 500, -500] * 100))
    wav = audio.wav_mulaw(data)
    assert wav[:4] == b"RIFF" and wav[8:12] == b"WAVE"
    assert audio.wav_payload(wav) == data
    assert audio.wav_seconds(wav) == len(data) / audio.RECORD_RATE


def test_mix_clips_instead_of_wrapping():
    a = array.array("h", [1000, 30000, -30000, 5])
    b = array.array("h", [2000, 30000, -30000])
    assert list(audio.mix(a, b)) == [3000, 32767, -32768, 5]
