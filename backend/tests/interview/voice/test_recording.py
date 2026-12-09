"""录音：两路混成一路，时间轴以麦克风为准。"""

from app.interview.voice.audio import RECORD_RATE, mulaw_decode
from app.interview.voice.recording import Recorder
from tests.interview.voice.helpers import loud, quiet


def energy(data: bytes, start: float, end: float) -> float:
    samples = mulaw_decode(data)[int(start * RECORD_RATE) : int(end * RECORD_RATE)]
    return (sum(x * x for x in samples) / max(1, len(samples))) ** 0.5


def test_voice_is_placed_at_the_current_time_and_queued():
    rec = Recorder(max_seconds=60)
    for f in quiet(50):  # 第 1 秒：没人说话
        rec.add_mic(f)
    one_second = b"".join(loud(50))
    rec.add_voice(one_second)  # 面试官的两块音频一下子都到了：排队播放，占第 2、3 秒
    rec.add_voice(one_second)
    for f in quiet(100) + loud(50):  # 第 2、3 秒申请人在听，第 4 秒回答
        rec.add_mic(f)
    data = rec.render()
    assert rec.seconds == 4.0 and len(data) == 4 * RECORD_RATE
    assert energy(data, 0, 1) < 50
    assert energy(data, 1, 3) > 3000  # 面试官
    assert energy(data, 3, 4) > 3000  # 申请人


def test_cut_voice_drops_what_was_not_played_yet():
    rec = Recorder(max_seconds=60)
    rec.add_voice(b"".join(loud(150)))  # 3 秒的话
    for f in quiet(50):  # 播了 1 秒就被打断
        rec.add_mic(f)
    rec.cut_voice()
    for f in quiet(100):
        rec.add_mic(f)
    data = rec.render()
    assert energy(data, 0, 1) > 3000 and energy(data, 1, 3) < 50
    # 打断之后面试官再说话，从现在开始
    rec.add_voice(b"".join(loud(50)))
    assert energy(rec.render(), 3, 4) > 3000


def test_stops_at_the_limit():
    rec = Recorder(max_seconds=1)
    for f in loud(100):
        rec.add_mic(f)
    rec.add_voice(b"".join(loud(50)))
    assert rec.full and len(rec.render()) == RECORD_RATE
