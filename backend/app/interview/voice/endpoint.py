"""判定申请人开口和说完。

对收到的音频帧做能量检测：连续几帧有声算开口，开口后静音满一段时间算说完。
时间按帧数算（一帧 20 毫秒），不看墙上的时钟：浏览器无声时也持续送帧，网络抖动不影响判定，
测试也不用等。
浏览器里的本地检测（frontend 的 voice/vad.ts）用的是同一套规则和参数。

嘈杂环境：周围一直有声音（空调、键盘、人声）时，固定门槛会把噪声也当成说话，一直判不出说完。
所以同时估计背景噪声（最近几秒里最安静的那部分帧的音量），门槛取"配置的门槛"和"噪声 × noise_factor"
里较大的一个。噪声停了，门槛几秒内回到配置值。另外一句话最长 max_speech_ms，到了强制算说完。
"""

from collections import deque

from app.interview.voice.audio import FRAME_MS, rms

_NOISE_WINDOW = 250  # 估计噪声看最近多少帧（5 秒）
_NOISE_MIN_FRAMES = 50  # 攒够这么多帧（1 秒）才开始估计
_NOISE_QUANTILE = 0.05  # 取最安静的 5% 那一档：说话时字和字之间也有空隙，取到的仍是背景
_NOISE_EVERY = 5  # 每隔几帧重算一次


class Endpointer:
    def __init__(
        self,
        *,
        loud_rms: float,
        onset_frames: int,
        silence_ms: int,
        eager_ms: int | None = None,
        noise_factor: float = 0.0,
        noise_max_rms: float = 3000.0,
        max_speech_ms: int | None = None,
    ) -> None:
        self.loud_rms = loud_rms
        self.noise_factor = noise_factor  # 0 表示不按噪声抬门槛
        self.noise_max_rms = noise_max_rms  # 门槛最高抬到这么多，免得把正常说话也压下去
        self.threshold = float(loud_rms)  # 当前实际用的门槛
        self._levels: deque[float] = deque(maxlen=_NOISE_WINDOW)
        self._since_noise = 0
        self.max_speech_frames = (
            None if max_speech_ms is None else max(1, max_speech_ms // FRAME_MS)
        )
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
        level = self.observe(frame)
        self.last_loud = level > self.threshold
        self._loud_run = self._loud_run + 1 if self.last_loud else 0
        if not self.in_speech:
            if self._loud_run >= self.onset_frames:
                self._begin(self._n - self._loud_run)
                return ["start"]
            return []
        if self.max_speech_frames is not None and self._n - self._onset >= self.max_speech_frames:
            return self._end()  # 说得太久（多半是周围的声音一直没停）：强制算说完
        if self.last_loud:
            self._quiet_run = 0
            return []
        self._quiet_run += 1
        if self._quiet_run >= self.silence_frames:
            return self._end()
        if self._quiet_run == self.eager_frames:
            return ["eager"]
        return []

    def observe(self, frame: bytes) -> float:
        """只记音量、更新噪声估计，不做判定（面试官说话时也调，让噪声估计跟得上）。返回这一帧的音量。"""
        level = rms(frame)
        if self.noise_factor <= 0:
            return level
        self._levels.append(level)
        self._since_noise += 1
        if self._since_noise >= _NOISE_EVERY and len(self._levels) >= _NOISE_MIN_FRAMES:
            self._since_noise = 0
            ordered = sorted(self._levels)
            noise = ordered[int(len(ordered) * _NOISE_QUANTILE)]
            raised = min(noise * self.noise_factor, self.noise_max_rms)
            self.threshold = max(float(self.loud_rms), raised)
        return level

    def _end(self) -> list[str]:
        self.in_speech = False
        self._loud_run = 0
        return ["end"]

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
