"""整场录音：申请人（麦克风）和面试官（合成的音频）混成一路。

时间轴以麦克风为准：浏览器无声时也持续送帧，所以麦克风收到多少帧，面试就过了多久。
面试官的音频合成得比播放快，收到一块就接在"现在"和上一块的末尾两者中靠后的位置；
被申请人打断时，把还没播到的部分截掉。存盘格式是 12kHz μ-law 的 WAV，每分钟约 0.7MB。
"""

import array

from app.interview.voice.audio import RECORD_RATE, downsample, mix, mulaw_encode


class Recorder:
    def __init__(self, max_seconds: float) -> None:
        self._max = int(max_seconds * RECORD_RATE)
        self._mic = array.array("h")
        self._voice = array.array("h")  # 面试官那一路，和 _mic 同一条时间轴
        self._cursor = 0  # 面试官的下一块音频最早从哪里开始

    @property
    def seconds(self) -> float:
        return max(len(self._mic), len(self._voice)) / RECORD_RATE

    @property
    def full(self) -> bool:
        return len(self._mic) >= self._max

    def add_mic(self, frame: bytes) -> None:
        if not self.full:
            self._mic.extend(downsample(frame))

    def add_voice(self, pcm: bytes) -> None:
        """面试官的一块音频（已经发给浏览器，会接着上一块播放）。"""
        if self.full:
            return
        start = max(len(self._mic), self._cursor)
        if start > len(self._voice):
            self._voice.extend([0] * (start - len(self._voice)))
        self._voice.extend(downsample(pcm))
        self._cursor = len(self._voice)

    def cut_voice(self) -> None:
        """面试官的话被打断（或连接断了）：还没播到的部分不算。"""
        del self._voice[len(self._mic) :]
        self._cursor = 0

    def render(self) -> bytes:
        """到目前为止的录音，μ-law 数据（不含 WAV 头）。"""
        return mulaw_encode(mix(self._mic, self._voice)[: self._max])
