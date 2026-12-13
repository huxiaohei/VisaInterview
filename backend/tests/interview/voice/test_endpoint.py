"""开口 / 说完的判定。按帧数计时：一帧 20 毫秒。"""

import pytest

from app.interview.voice.endpoint import Endpointer
from tests.interview.voice.helpers import loud, quiet


def feed(ep: Endpointer, frames: list[bytes]) -> list[str]:
    events: list[str] = []
    for f in frames:
        events += ep.feed(f)
    return events


def make(**kw) -> Endpointer:
    return Endpointer(loud_rms=400, onset_frames=3, silence_ms=500, **kw)


def test_onset_needs_consecutive_loud_frames():
    ep = make()
    assert feed(ep, loud(2) + quiet(1) + loud(2)) == []  # 两帧就断了：不算开口
    assert not ep.in_speech
    assert feed(ep, loud(1)) == ["start"]
    assert ep.in_speech


def test_end_after_silence():
    ep = make()
    feed(ep, loud(10))
    assert feed(ep, quiet(24)) == []  # 480 毫秒：还不算说完
    assert feed(ep, quiet(1)) == ["end"]  # 满 500 毫秒
    assert not ep.in_speech
    assert feed(ep, quiet(50)) == []


def test_pause_inside_a_sentence_does_not_end_it():
    ep = make()
    events = feed(ep, loud(10) + quiet(20) + loud(5) + quiet(25))
    assert events == ["start", "end"]


def test_speech_seconds_counts_from_onset_and_survives_merge():
    ep = make()
    feed(ep, quiet(5) + loud(50))  # 开口后 1 秒
    assert ep.speech_seconds == 1.0
    feed(ep, quiet(25))  # 说完
    feed(ep, quiet(10) + loud(3))  # 又开口
    # 新的一句：从这次开口算
    assert ep.speech_seconds == pytest.approx(0.06)
    # 合并续说：把起点恢复成上一句的起点，时长接着算
    ep = make()
    feed(ep, loud(50) + quiet(25))
    feed(ep, quiet(10) + loud(3))
    ep.continue_previous()
    assert ep.speech_seconds == pytest.approx(1.76)


def test_eager_fires_once_before_end():
    ep = make(eager_ms=200)
    events = feed(ep, loud(10) + quiet(10))
    assert events == ["start", "eager"]
    assert feed(ep, quiet(5)) == []
    assert feed(ep, loud(2) + quiet(10)) == ["eager"]  # 又说了两帧：再静下来重新算
    assert feed(ep, quiet(15)) == ["end"]


def test_force_start_and_reset():
    ep = make()
    feed(ep, loud(1))
    ep.force_start()  # 浏览器说申请人已经开口（打断）
    assert ep.in_speech
    assert feed(ep, quiet(25)) == ["end"]
    feed(ep, loud(5))
    ep.reset()
    assert not ep.in_speech and feed(ep, quiet(30)) == []


# ---------- 嘈杂环境 ----------


def test_steady_noise_raises_the_bar_so_speech_still_ends():
    """周围一直有噪声（比门槛还响）：过一会儿门槛自动抬到噪声之上，说完照样能判出来。"""
    ep = make(noise_factor=2.5)
    noise = loud(1, amplitude=1500)  # 均方根约 1060，比 400 的门槛响
    events = feed(ep, noise * 250)  # 5 秒噪声：门槛抬上去之后就不再算有声
    assert not ep.in_speech
    assert ep.threshold > 1060
    assert feed(ep, loud(20, amplitude=12000)) == ["start"]
    assert feed(ep, noise * 25) == ["end"]  # 说完后只剩噪声：照常判定说完
    assert events.count("end") == events.count("start")


def test_quiet_room_keeps_the_configured_bar():
    ep = make(noise_factor=2.5)
    feed(ep, quiet(100))
    assert ep.threshold == 400


def test_bar_comes_back_down_when_the_noise_stops():
    ep = make(noise_factor=2.5)
    feed(ep, loud(1, amplitude=1500) * 250)
    feed(ep, quiet(200))  # 噪声停了 4 秒
    assert ep.threshold == 400


def test_endless_sound_is_cut_after_the_longest_answer():
    ep = make(max_speech_ms=2000)
    events = feed(ep, loud(99))
    assert events == ["start"]
    assert feed(ep, loud(1)) == ["end"]  # 2 秒到了
