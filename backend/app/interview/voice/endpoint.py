"""判定申请人开口和说完。

对收到的音频帧做能量检测：连续几帧有声算开口，开口后静音满一段时间算说完。
时间按帧数算（一帧 20 毫秒），不看墙上的时钟：浏览器无声时也持续送帧，网络抖动不影响判定，
测试也不用等。
浏览器里的本地检测（frontend 的 voice/vad.ts）用的是同一套规则和参数。
"""

from app.interview.voice.audio import FRAME_MS, rms


class Endpointer:
    def __init__(
        self,
        *,
        loud_rms: float,
        onset_frames: int,
        silence_ms: int,
        eager_ms: int | None = None,
    ) -> None:
        self.loud_rms = loud_rms
        self.onset_frames = onset_frames
        self.silence_frames = max(1, silence_ms // FRAME_MS)
        # 静音到这么久就先发一个 eager 事件（用来提前提交识别）；不小于说完的门槛时等于没有
        eager = self.silence_frames if eager_ms is None else max(1, eager_ms // FRAME_MS)
        self.eager_frames = eager if eager < self.silence_frames else None
        self.in_speech = False
        self.last_loud = False  # 最近一帧是不是有声
        self._n = 0  # 已经收到的帧数
        self._loud_run = 0
        self._quiet_run = 0
        self._onset = 0  # 这句话从第几帧开始
        self._previous_onset = 0

    def feed(self, frame: bytes) -> list[str]:
        """喂一帧，返回这一帧触发的事件：start 开口、eager 静了一小会儿、end 说完。"""
        self._n += 1
        self.last_loud = rms(frame) > self.loud_rms
        self._loud_run = self._loud_run + 1 if self.last_loud else 0
        if not self.in_speech:
            if self._loud_run >= self.onset_frames:
                self._begin(self._n - self._loud_run)
                return ["start"]
            return []
        if self.last_loud:
            self._quiet_run = 0
            return []
        self._quiet_run += 1
        if self._quiet_run >= self.silence_frames:
            self.in_speech = False
            self._loud_run = 0
            return ["end"]
        if self._quiet_run == self.eager_frames:
            return ["eager"]
        return []

    def _begin(self, onset: int) -> None:
        self.in_speech = True
        self._quiet_run = 0
        self._previous_onset = self._onset
        self._onset = onset

    def force_start(self) -> None:
        """不等检测，直接当作已经开口（浏览器本地已经检测到并打断了面试官）。"""
        if not self.in_speech:
            self._begin(self._n)

    def continue_previous(self) -> None:
        """这次开口是上一句的续说（合并续说）：时长从上一句的起点接着算。"""
        self._onset = self._previous_onset

    def reset(self) -> None:
        """丢掉进行中的这句话，回到没人说话的状态。"""
        self.in_speech = False
        self._loud_run = 0
        self._quiet_run = 0

    @property
    def speech_seconds(self) -> float:
        """这句话从开口到现在有多久（含中间的停顿）。"""
        return (self._n - self._onset) * FRAME_MS / 1000
