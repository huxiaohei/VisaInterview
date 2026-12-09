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
