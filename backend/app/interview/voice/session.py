"""语音管线本体。一条 WebSocket 连接对应一个 VoiceSession。

    浏览器的音频帧 → on_audio → 判定说完 → 识别 → 控制层决定 → 逐句合成 → 音频发回浏览器

说什么全部由控制层（service.decide 等）决定，这里只管听和说，以及几件语音特有的事：

- 合并续说：判定"说完"之后、面试官的第一块音频发出之前，申请人又开口——刚才那一轮作废，
  续说完后用合并的整句重新决定（控制层已经决定过就带 replace_last=True）。
- 申请人打断面试官：浏览器本地检测到开口，自己先停播，再发 barge 过来；这里取消合成，
  把这次开口当作新的一句。面试官说话期间不在后端判定开口——什么时候算打断由浏览器说了算
  （它知道实际在不在播，也开着回声消除）。
- 面试官打断过长的回答：申请人说话期间定时拿已经识别出的部分文字问控制层，要打断就照做；
  这段话不可被打断。
- 沉默：面试官说完后申请人迟迟不开口，按"没有应答"交给控制层（仿真模式）。

对话状态在数据库里，这个对象只管一条连接；连接断了再连，新建一个 VoiceSession 接着来。

这里用 asyncio.create_task 起的都是随连接生灭的实时任务（说话、等识别、计时），连接关闭时全部收掉；
它们不是 CLAUDE.md 第 6 条说的"后台任务"，那一类仍然只走 app.core.jobs。
"""

import asyncio
import logging
import time
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Protocol

from app.core.db import utcnow
from app.core.enums import InterviewMode
from app.core.errors import AppError, log_exception
from app.interview.controller import split_sentences
from app.interview.schemas import ABORTED, FINISHED, IN_PROGRESS, READY, Decision
from app.interview.voice.asr import Transcriber
from app.interview.voice.audio import FRAME_MS, RATE
from app.interview.voice.config import VoiceSettings
from app.interview.voice.control import ServiceControl
from app.interview.voice.endpoint import Endpointer
from app.interview.voice.recording import Recorder
from app.interview.voice.stats import VoiceStats, merged_usage
from app.interview.voice.tts import SynthesisError, Synthesizer

logger = logging.getLogger(__name__)

_PREROLL_FRAMES = 15  # 开口之前的 300 毫秒也送去识别，免得第一个字被切掉
_PARTIAL_EVERY = 5  # 说话期间每隔几帧（100 毫秒）看一次识别出来的部分文字
_BYTES_PER_SECOND = RATE * 2

NOT_READY = "这场面试还没有准备好，请返回后重新开始。"
ASR_DOWN = "连不上语音识别服务，请稍后再试；仍不行请联系系统负责人。"
TTS_FAILED = "面试官的声音暂时出不来。请点“重新连接”；仍不行可以改用文字版。"
INTERNAL = "语音通道出了点问题，请点“重新连接”；仍不行请联系系统负责人。"
NOTHING_HEARD = "还没听到你说话。请靠近麦克风再说一遍，说完再点“我说完了”。"


class Transport(Protocol):
    async def send_json(self, message: dict) -> None: ...

    async def send_bytes(self, data: bytes) -> None: ...


@dataclass(eq=False)
class _Turn:
    """申请人说完一句（或一直没说）之后的一轮：等识别 → 控制层决定 → 开始说。"""

    utt: int  # 属于第几句话
    segments: list[asyncio.Future[str]]  # 这一段音频的识别结果（提前提交时不止一个）
    prev: "_Turn | None"  # 合并续说：被这一轮接着说下去的上一轮
    silent: bool = False  # 不是说了话，而是沉默到点
    t_last_loud: float = 0.0  # 最后一帧有声音的时刻
    t_end: float = 0.0  # 判定说完的时刻
    t_text: float = 0.0  # 拿到识别结果的时刻
    t_decided: float = 0.0  # 控制层给出决定（或先交出要说的话）的时刻
    t_decided_full: float = 0.0  # 控制层的决定落定（模型写完、落库）的时刻
    texts: list[str] = field(default_factory=list)  # 这句话到这一轮为止的全部文字
    decided: bool = False  # 控制层已经按 decided_text 决定过（状态里有可以作废的上一轮）
    decided_text: str = ""
    decision: Decision | None = None
    superseded: bool = False  # 面试官还没出声申请人又开口了：这一轮不说
    void: bool = False  # 这句话被面试官打断或被按钮操作取代了：整个不算
    task: asyncio.Task | None = None
    early: "_Speech | None" = None  # 控制层先交出来、已经开始合成的那段话
    ahead: "_Synthesis | None" = None  # 判断回来之前先合成着的下一题（还没决定说不说）
    ahead_outcome: str | None = None  # used 用上了 / dropped 丢掉了


@dataclass(eq=False)
class _Synthesis:
    """一段话正在逐句合成：每句一个队列，合成出来的音频先放在队列里，发不发由说话的那一步决定。"""

    text: str
    sentences: list[str]
    queues: list[asyncio.Queue]
    producers: list[asyncio.Task]

    def cancel(self) -> None:
        for producer in self.producers:
            producer.cancel()


@dataclass(eq=False)
class _Speech:
    """面试官要说的一段话。"""

    rid: int
    kind: str  # start / answer / silence / interrupt / resume / command:…
    text: str
    sentences: list[str]
    decision: Decision | None
    turn: _Turn | None
    no_barge: bool  # 这段话不允许申请人打断（面试官打断申请人时说的话、结束语）
    awaiting_answer: bool  # 说完之后等申请人回答
    t_decided: float
    started: bool = False  # 第一块音频已经发出
    sent_bytes: int = 0
    t_first: float = 0.0
    entry: dict | None = None  # 这段话在逐轮记录里的那一条
    synthesis: _Synthesis | None = None  # 已经先合成着的（提前合成的下一题正好用上）


def _ms(seconds: float) -> int:
    return max(0, round(seconds * 1000))


class VoiceSession:
    def __init__(
        self,
        *,
        control: ServiceControl,
        transcriber: Transcriber,
        synthesizer: Synthesizer,
        transport: Transport,
        settings: VoiceSettings,
        recorder: Recorder,
        stats: VoiceStats,
        persist: Callable[[], Awaitable[str | None]],
    ) -> None:
        self.control = control
        self.asr = transcriber
        self.tts = synthesizer
        self.transport = transport
        self.settings = settings
        self.recorder = recorder
        self.stats = stats
        self._persist = persist
        self.ep = Endpointer(
            loud_rms=settings.LOUD_RMS,
            onset_frames=settings.ONSET_FRAMES,
            silence_ms=settings.SILENCE_MS,
            eager_ms=settings.EAGER_COMMIT_MS,
            noise_factor=settings.NOISE_FACTOR,
            max_speech_ms=round(settings.MAX_SPEECH_SECONDS * 1000),
        )
        self.language = "zh"
        self._simulation = True
        self._started = False
        self._ended = False  # 面试已经结束（或正在说结束语）：不再听
        self._finished = False  # 结束语发完、录音已存：之后断开不再截录音
        self._lock = asyncio.Lock()  # 对控制层的调用一个一个来
        self._preroll: deque[bytes] = deque(maxlen=_PREROLL_FRAMES)
        self._utt = 0  # 当前是第几句话
        self._segments: list[asyncio.Future[str]] = []  # 当前这句话已经提交的各段
        self._loud_pending = False  # 上次提交之后又送了有声音的音频
        self._merge_base: _Turn | None = None  # 正在续说的是哪一轮
        self._open_turn: _Turn | None = None  # 还可以作废的那一轮（面试官还没出声）
        self._held: _Turn | None = None  # 点了"我说完了"的那一轮：它处理完之前不再听
        self._since_partial = 0
        self._partial_sent = ""
        self._speaking: _Speech | None = None  # 面试官正在说（第一块音频已发，浏览器还没播完）
        self._interrupting = False  # 面试官正在打断申请人：到这段话播完之前不听
        self._awaiting_answer = False  # 面试官说完了，在等申请人开口
        self._t_last_loud = 0.0
        self._since_check = 0
        self._check_frames = max(1, round(settings.INTERRUPT_CHECK_SECONDS * 1000 / FRAME_MS))
        self._rid = 0
        self._speak_task: asyncio.Task | None = None
        self._silence_task: asyncio.Task | None = None
        self._check_task: asyncio.Task | None = None
        self._playback_task: asyncio.Task | None = None
        self._tasks: set[asyncio.Task] = set()  # 各轮的任务和按钮操作

    # ---------- 开始和结束 ----------

    async def start(self) -> bool:
        """连接建好后调。返回 False 表示这条连接没有事可做（调用方可以关掉它）。"""
        snap = await self.control.snapshot()
        self.language = snap.language
        self._simulation = snap.mode == InterviewMode.simulation
        ready = {
            "type": "ready",
            "status": snap.status,
            "mode": snap.mode.value,
            "language": snap.language,
            "resumed": snap.status == IN_PROGRESS,
            "awaiting": snap.awaiting,
            "vad": {
                "loud_rms": self.settings.LOUD_RMS,
                "onset_frames": self.settings.ONSET_FRAMES,
                "barge_loud_rms": self.settings.BARGE_LOUD_RMS,
                "barge_onset_frames": self.settings.BARGE_ONSET_FRAMES,
                "noise_factor": self.settings.NOISE_FACTOR,
            },
        }
        if snap.status not in (READY, IN_PROGRESS):
            await self._send(ready)
            if snap.status in (FINISHED, ABORTED):
                await self._send(self._ended_message(snap.status, snap.verdict, None))
            else:
                await self._error(NOT_READY)
            return False
        try:
            await self.asr.start()
        except ConnectionError as exc:
            logger.warning("开始语音面试失败：%s", exc)
            await self._error(ASR_DOWN)
            return False
        self.stats.connections += 1
        self._started = True
        await self._send(ready)
        if snap.status == READY:
            try:
                async with self._lock:
                    decision = await self.control.start()
            except AppError as exc:
                await self._error(exc.message)
                return False
            await self._deliver(decision, kind="start")
            return True
        # 断线后接着来：把正在等回答的那一问再说一遍
        if snap.coach is not None and not self._simulation:
            await self._send(
                {
                    "type": "coach",
                    "kind": snap.coach[0],
                    "text": snap.coach[1],
                    "awaiting": snap.awaiting,
                }
            )
        if snap.open_question:
            speech = _Speech(
                rid=self._next_rid(),
                kind="resume",
                text=snap.open_question,
                sentences=split_sentences(snap.open_question) or [snap.open_question],
                decision=None,
                turn=None,
                no_barge=False,
                awaiting_answer=True,
                t_decided=time.monotonic(),
            )
            self._begin_speech(speech)
        return True

    async def close(self) -> None:
        """连接断了。把手头的事收掉；正在进行的决定等它落定（状态要完整地留在数据库里）。"""
        self._ended = True
        for task in (self._speak_task, self._silence_task, self._check_task, self._playback_task):
            _cancel(task)
        for turn in (self._open_turn, self._merge_base):
            if turn is not None:
                turn.superseded = True
        pending = [t for t in self._tasks if not t.done()]
        if pending:
            await asyncio.wait(pending, timeout=60)
        _cancel(self._speak_task)  # 等待期间可能又起了一段话
        if not self._finished:
            # 面试官的话没播完就断了：没播到的部分不算。正常结束时不截——结束后麦克风不再录，
            # 按麦克风的长度截会把结束语截掉，还会让已经告诉浏览器的录音文件被重存替换掉
            self.recorder.cut_voice()
        await self.asr.close()

    def usage(self) -> dict:
        """这场面试到目前为止的语音用量（含之前各次连接的）。"""
        return merged_usage(self.stats.usage, self.asr.usage, self.tts.usage)

    async def settled(self) -> None:
        """等手头的事做完（不含计时器）。测试用。"""
        while True:
            tasks = [
                t
                for t in (*self._tasks, self._speak_task, self._check_task)
                if t is not None and not t.done()
            ]
            if not tasks:
                return
            await asyncio.wait(tasks)

    # ---------- 浏览器发来的 ----------

    async def on_audio(self, frame: bytes) -> None:
        """一帧麦克风音频（20 毫秒）。浏览器无声时也持续送。"""
        if self._ended or not self._started:
            return
        self.recorder.add_mic(frame)
        if self._speaking is not None or self._interrupting or self._holding():
            self.ep.observe(frame)  # 不判定，只让噪声估计跟上
            self._preroll.append(frame)
            return
        events = self.ep.feed(frame)
        if "start" in events:
            await self._on_speech_start()
        if self.ep.in_speech or "end" in events:
            await self.asr.append(frame)
            if self.ep.last_loud:
                self._loud_pending = True
                self._t_last_loud = time.monotonic()
            self._since_check += 1
            if self._since_check >= self._check_frames:
                self._since_check = 0
                self._maybe_check_interrupt()
            self._since_partial += 1
            if self._since_partial >= _PARTIAL_EVERY:
                self._since_partial = 0
                await self._send_partial()
        else:
            self._preroll.append(frame)
        if "eager" in events:
            self._commit_segment()
        if "end" in events:
            await self._on_speech_end()

    async def on_message(self, message: dict) -> None:
        kind = message.get("type")
        if kind == "ping":
            await self._send({"type": "pong", "id": message.get("id")})
        elif kind == "barge":
            await self._on_barge(message)
        elif kind == "playback_start":
            self._on_playback_start(message)
        elif kind == "playback_end":
            self._playback_ended(message.get("rid"))
        elif kind == "command" and not self._ended and self._started:
            self._spawn(self._on_command(str(message.get("name"))))
        elif kind == "done" and not self._ended and self._started:
            await self._on_done()

    # ---------- 申请人开口、说完 ----------

    async def _on_speech_start(self) -> None:
        _cancel(self._silence_task)
        self._since_check = 0
        turn = self._open_turn
        if turn is not None:
            # 刚才判定的"说完"其实是句中停顿：面试官还没出声，申请人接着说。那一轮作废。
            turn.superseded = True
            _cancel(self._speak_task)
            self.ep.continue_previous()
            self._merge_base = turn
            self._open_turn = None
            await self._send({"type": "state", "value": "listening"})
        else:
            self._utt += 1
            self._merge_base = None
        self._segments = []
        self._loud_pending = True
        self._since_partial = 0
        self._partial_sent = ""
        for frame in self._preroll:
            await self.asr.append(frame)
        self._preroll.clear()

    async def _on_done(self) -> None:
        """申请人点了"我说完了"：不等静音，这句话到此为止。之后到面试官回应之前，麦克风里的声音不算续说。"""
        if self._speaking is not None or self._interrupting or self._holding():
            return
        if self.ep.in_speech:
            self.ep.reset()
            await self._on_speech_end()
            self._held = self._open_turn
            return
        if self._open_turn is not None:
            self._held = self._open_turn  # 已经判定说完、正在想：别再被续说打断
            return
        await self._error(NOTHING_HEARD, code="nothing_heard")

    def _holding(self) -> bool:
        held = self._held
        return held is not None and held.task is not None and not held.task.done()

    async def _send_partial(self) -> None:
        """把申请人正在说的话（已经识别出来的部分）发给浏览器当字幕。没变就不发。"""
        parts = list(self._merge_base.texts) if self._merge_base is not None else []
        parts += [s.result() for s in self._segments if s.done() and not s.cancelled()]
        parts.append(self.asr.partial())
        text = " ".join(p for p in parts if p)
        if text and text != self._partial_sent:
            self._partial_sent = text
            await self._send({"type": "partial", "text": text})

    def _commit_segment(self) -> None:
        if self._loud_pending:
            self._segments.append(asyncio.ensure_future(self.asr.commit()))
            self._loud_pending = False

    async def _on_speech_end(self) -> None:
        self._commit_segment()
        turn = _Turn(
            utt=self._utt,
            segments=self._segments,
            prev=self._merge_base,
            t_last_loud=self._t_last_loud,
            t_end=time.monotonic(),
        )
        self._segments = []
        self._merge_base = None
        self._open_turn = turn
        turn.task = self._spawn(self._run_turn(turn))
        await self._send({"type": "state", "value": "thinking"})

    async def _run_turn(self, turn: _Turn) -> None:
        try:
            await self._turn(turn)
        except AppError as exc:
            self._drop(turn)
            await self._error(exc.message)
        except Exception as exc:
            self._drop(turn)
            log_exception(logger, "语音面试的一轮处理出错", exc)
            await self._error(INTERNAL)
        finally:
            self._take_ahead(turn, None)  # 先合成着的下一题到最后也没用上：丢掉

    async def _turn(self, turn: _Turn) -> None:
        base = turn.prev
        if base is not None and base.task is not None:
            await asyncio.wait({base.task})  # 上一轮正在决定的话，等它落定
        parts = [await segment for segment in turn.segments]
        own = " ".join(p for p in parts if p)
        turn.t_text = time.monotonic()
        turn.texts = (base.texts if base else []) + ([own] if own else [])
        text = " ".join(turn.texts)
        based = base is not None and base.decided  # 控制层的状态里有可以作废的上一轮
        if turn.void:
            return
        if turn.superseded:
            # 又被续说了：这一轮不找控制层，文字和"已经决定过"的状态留给下一轮
            if based:
                assert base is not None
                turn.decided, turn.decided_text, turn.decision = (
                    True,
                    base.decided_text,
                    base.decision,
                )
            return
        if not text and not based and not turn.silent:
            # 只有噪声，没有识别出话：不算回答，继续听
            self._drop(turn)
            await self._send({"type": "state", "value": "listening"})
            if self._awaiting_answer:
                self._arm_silence()
            return
        if text:
            await self._send({"type": "heard", "text": text})
        async with self._lock:
            if turn.void:
                return
            if based and base is not None and text == base.decided_text:
                decision = base.decision  # 续说的只是噪声：原来的决定照用
                assert decision is not None
            else:
                decision = await self.control.decide(
                    text,
                    replace_last=based,
                    early=None if turn.silent else (lambda t: self._speak_early(turn, t)),
                    ahead=None if turn.silent else (lambda t: self._synthesize_ahead(turn, t)),
                )
        turn.decided, turn.decided_text, turn.decision = True, text, decision
        turn.t_decided_full = time.monotonic()
        if not turn.t_decided:
            turn.t_decided = turn.t_decided_full
        if turn.superseded or turn.void:
            return
        sp = turn.early
        if sp is not None and sp.text == decision.text and self._speak_task is not None:
            # 先交出来的话已经在说了（或在合成）：补上决定本身，不重说
            sp.decision = decision
            sp.awaiting_answer = decision.awaiting == "answer"
            if sp.entry is not None:
                self._fill_entry(sp.entry, decision, turn)
            return
        if sp is not None and sp.started:
            # 先说出口的和最后的决定对不上（不该发生）：停掉已经在播的，改说最后的决定
            logger.warning("先交出的话和控制层最后的决定不一致，改说最后的决定")
            await self._send({"type": "clear"})
            self.recorder.cut_voice()
            self._speaking = None
        self._awaiting_answer = False
        await self._deliver(decision, kind="silence" if turn.silent else "answer", turn=turn)

    def _speak_early(self, turn: _Turn, text: str) -> None:
        """控制层的判断一出来、面试官要说的话已经确定（还没落库）：马上开始合成。
        仿真模式才会有；要结束面试时控制层不会提前给（结束语要等结论）。"""
        if turn.superseded or turn.void or self._ended:
            return
        turn.t_decided = time.monotonic()
        self._awaiting_answer = False
        sp = _Speech(
            rid=self._next_rid(),
            kind="answer",
            text=text,
            sentences=split_sentences(text) or [text],
            decision=None,
            turn=turn,
            no_barge=False,
            awaiting_answer=True,
            t_decided=turn.t_decided,
            synthesis=self._take_ahead(turn, text),
        )
        turn.early = sp
        self._begin_speech(sp)

    def _synthesize_ahead(self, turn: _Turn, text: str) -> None:
        """控制层预告了答得清楚时要问的下一题（判断还没回来）：先合成着，音频留在手里不发。
        判断回来、确实说这句时直接拿来用（_take_ahead）；说别的就丢掉。"""
        self._take_ahead(turn, None)
        if turn.superseded or turn.void or self._ended:
            return
        turn.ahead = self._start_synthesis(text, split_sentences(text) or [text])

    def _take_ahead(self, turn: _Turn | None, text: str | None) -> _Synthesis | None:
        """要说 text 了：先合成着的正好是这句就交出来；不是就丢掉（停止合成，音频不发不录）。"""
        ahead = turn.ahead if turn is not None else None
        if ahead is None:
            return None
        assert turn is not None
        turn.ahead = None
        if text is not None and ahead.text == text:
            turn.ahead_outcome = "used"
            return ahead
        ahead.cancel()
        turn.ahead_outcome = "dropped"
        return None

    def _drop(self, turn: _Turn) -> None:
        if self._open_turn is turn:
            self._open_turn = None

    # ---------- 面试官说话 ----------

    async def _deliver(
        self, decision: Decision, *, kind: str, turn: _Turn | None = None, no_barge: bool = False
    ) -> None:
        """把控制层的决定变成动作：面试官的话说出来；教练的话（训练模式）只显示文字。"""
        ended = decision.session_status in (FINISHED, ABORTED)
        if ended:
            self._ended = True
        now = time.monotonic()
        if decision.speaker == "coach":
            if turn is not None:
                self._drop(turn)
            self.stats.turns.append(self._entry(kind, decision, turn, None, now, now))
            await self._send(
                {
                    "type": "coach",
                    "kind": decision.action,
                    "text": decision.text,
                    "awaiting": decision.awaiting,
                }
            )
            return
        self._begin_speech(
            _Speech(
                rid=self._next_rid(),
                kind=kind,
                text=decision.text,
                sentences=decision.sentences or [decision.text],
                decision=decision,
                turn=turn,
                no_barge=no_barge or ended,
                awaiting_answer=decision.awaiting == "answer",
                t_decided=now,
                synthesis=self._take_ahead(turn, decision.text),
            )
        )

    def _begin_speech(self, speech: _Speech) -> None:
        _cancel(self._speak_task)
        self._speak_task = asyncio.create_task(self._speak(speech))

    async def _speak(self, sp: _Speech) -> None:
        """逐句合成，按顺序把音频发给浏览器。各句同时开始合成，免得句子之间有停顿。"""
        synthesis = sp.synthesis or self._start_synthesis(sp.text, sp.sentences)
        try:
            for queue in synthesis.queues:
                while (chunk := await queue.get()) is not None:
                    if isinstance(chunk, Exception):
                        raise chunk
                    if not sp.started:
                        await self._speech_started(sp)
                    await self.transport.send_bytes(chunk)
                    self.recorder.add_voice(chunk)
                    sp.sent_bytes += len(chunk)
            await self._send({"type": "audio_end", "rid": sp.rid})
            self._expect_playback_end(sp)
        except SynthesisError:
            await self._error(TTS_FAILED, code="tts_failed")
            if sp.started:
                await self._send({"type": "audio_end", "rid": sp.rid})
                self._playback_ended(sp.rid)
            elif sp.turn is not None:
                self._drop(sp.turn)  # 决定已经做了，只是没说出来；重连后会把这一问再说一遍
        finally:
            synthesis.cancel()
        if sp.decision is not None and sp.decision.session_status in (FINISHED, ABORTED):
            await self._finish(sp.decision)

    def _start_synthesis(self, text: str, sentences: list[str]) -> _Synthesis:
        queues: list[asyncio.Queue] = [asyncio.Queue() for _ in sentences]
        producers = [
            asyncio.create_task(self._synthesize(sentence, queue))
            for sentence, queue in zip(sentences, queues, strict=True)
        ]
        return _Synthesis(text, sentences, queues, producers)

    async def _synthesize(self, text: str, queue: asyncio.Queue) -> None:
        try:
            async for chunk in self.tts.stream(text, self.language):
                await queue.put(chunk)
            await queue.put(None)
        except SynthesisError as exc:
            await queue.put(exc)
        except Exception as exc:  # 合成客户端没预料到的错误：当作这句没合成出来
            log_exception(logger, "语音合成出错", exc)
            await queue.put(SynthesisError("语音合成出错"))

    async def _speech_started(self, sp: _Speech) -> None:
        """第一块音频要发出去了。从这一刻起，申请人再开口就是打断，不再是续说。"""
        sp.started = True
        sp.t_first = time.monotonic()
        self._speaking = sp
        self._awaiting_answer = False
        if sp.turn is not None:
            self._drop(sp.turn)
        sp.entry = self._entry(sp.kind, sp.decision, sp.turn, sp.rid, sp.t_decided, sp.t_first)
        self.stats.turns.append(sp.entry)
        message: dict = {
            "type": "audio_start",
            "rid": sp.rid,
            "speaker": "interviewer",
            "no_barge": sp.no_barge,
            # 面试官这段话的文字，页面上当字幕。判断和理由不在这里
            "text": sp.text,
            "awaiting": sp.decision.awaiting if sp.decision else "answer",
        }
        await self._send(message)

    def _entry(
        self,
        kind: str,
        decision: Decision | None,
        turn: _Turn | None,
        rid: int | None,
        t_decided: float,
        now: float,
    ) -> dict:
        """逐轮记录里的一条。各段耗时的单位是毫秒。"""
        entry: dict = {
            "seq": len(self.stats.turns) + 1,
            "kind": kind,
            "rid": rid,
            "at": utcnow().isoformat(),
            "action": decision.action if decision else "repeat",
            "speaker": decision.speaker if decision else "interviewer",
            "fallback": bool(decision and decision.fallback),
            # 从拿到决定到第一块音频（合成首包）
            "tts_first_ms": _ms(now - t_decided),
        }
        if turn is not None and not turn.silent:
            entry.update(
                merged=turn.prev is not None,
                endpoint_ms=_ms(turn.t_end - turn.t_last_loud),  # 等静音判定
                asr_ms=_ms(turn.t_text - turn.t_end),  # 提交后等识别结果
                # 控制层决定（含排队）；先交出要说的话时，到交出的那一刻
                decide_ms=_ms(turn.t_decided - turn.t_text),
                total_ms=_ms(now - turn.t_last_loud),  # 最后一帧有声 → 第一块音频发出
            )
            if turn.early is not None:
                entry["early"] = True  # 没等控制层落库就开口
            if turn.ahead_outcome is not None:
                entry["ahead"] = turn.ahead_outcome  # 先合成着的下一题用上了没有
        if decision is not None:
            self._fill_entry(entry, decision, turn)
        return entry

    @staticmethod
    def _fill_entry(entry: dict, decision: Decision, turn: _Turn | None) -> None:
        """逐轮记录里跟控制层的决定有关的几项。先开口、后落定时，落定后再补上。"""
        entry["action"] = decision.action
        entry["speaker"] = decision.speaker
        entry["fallback"] = decision.fallback
        entry["controller_ms"] = decision.latency_ms  # 控制层自己记的这次决定的耗时
        if turn is not None and not turn.silent:
            entry["chars"] = len(turn.decided_text)
            if turn.early is not None:
                # 控制层完整做完（模型写完、落库）用了多久
                entry["decide_full_ms"] = _ms(turn.t_decided_full - turn.t_text)

    def _expect_playback_end(self, sp: _Speech) -> None:
        """浏览器播完会报 playback_end；万一没报，按音频长度估一个时间兜底。"""
        remaining = sp.sent_bytes / _BYTES_PER_SECOND - (time.monotonic() - sp.t_first)

        async def fallback() -> None:
            await asyncio.sleep(max(0.0, remaining) + 1.5)
            self._playback_ended(sp.rid)

        _cancel(self._playback_task)
        self._playback_task = asyncio.create_task(fallback())

    def _on_playback_start(self, message: dict) -> None:
        """浏览器开始播放一段话，顺带报来它量到的响应延迟（申请人语音结束 → 开始播放）。"""
        sp = self._speaking
        n1 = message.get("n1_ms")
        if sp is not None and sp.entry is not None and sp.rid == message.get("rid"):
            if isinstance(n1, int | float):
                sp.entry["client_n1_ms"] = round(n1)

    def _playback_ended(self, rid: object) -> None:
        sp = self._speaking
        if sp is None or sp.rid != rid:
            return
        self._speaking = None
        self._interrupting = False
        _cancel(self._playback_task)
        self.ep.reset()
        if sp.awaiting_answer and not self._ended:
            self._awaiting_answer = True
            self._arm_silence()

    async def _finish(self, decision: Decision) -> None:
        """面试结束：存录音和用量，告诉浏览器。"""
        self._finished = True
        file_id = None
        try:
            file_id = await self._persist()
        except Exception as exc:
            log_exception(logger, "保存面试录音出错", exc)
        await self._send(self._ended_message(decision.session_status, decision.verdict, file_id))

    @staticmethod
    def _ended_message(status: str, verdict: str | None, file_id: str | None) -> dict:
        return {"type": "ended", "status": status, "verdict": verdict, "recording_file_id": file_id}

    # ---------- 申请人打断面试官 ----------

    async def _on_barge(self, message: dict) -> None:
        sp = self._speaking
        if sp is None or sp.no_barge or self._ended:
            return
        _cancel(self._speak_task)
        _cancel(self._playback_task)
        self.recorder.cut_voice()
        self._speaking = None
        if sp.entry is not None:
            sp.entry["barged"] = True
            if isinstance(message.get("stop_ms"), int | float):
                sp.entry["client_barge_ms"] = round(message["stop_ms"])
        # 浏览器已经判定开口：不再等后端自己的检测，直接当作新的一句开始
        self.ep.reset()
        self.ep.force_start()
        await self._on_speech_start()

    # ---------- 面试官打断过长的回答 ----------

    def _maybe_check_interrupt(self) -> None:
        if not self._simulation or (self._check_task and not self._check_task.done()):
            return
        base = self._merge_base
        if base is not None and (base.task is None or not base.task.done()):
            # 续说、前半句正在交给控制层决定：等它落定再问（下一次检查时）
            return
        self._check_task = asyncio.create_task(self._check_interrupt(self._utt, base))

    async def _check_interrupt(self, utt: int, base: _Turn | None) -> None:
        try:
            parts = list(base.texts) if base else []
            parts += [s.result() for s in self._segments if s.done() and not s.cancelled()]
            parts.append(self.asr.partial())
            partial = " ".join(p for p in parts if p)
            async with self._lock:
                if (
                    utt != self._utt
                    or not self.ep.in_speech
                    or self._ended
                    or self._merge_base is not base
                ):
                    return
                if base is not None and base.decided:
                    # 前半句已经决定过（控制层的状态已经往前走了）：按作废那次决定之后的状态问
                    decision = await self.control.check_interrupt_replacing_last(
                        partial, self.ep.speech_seconds
                    )
                else:
                    decision = await self.control.check_interrupt(partial, self.ep.speech_seconds)
                if decision is None:
                    return
                if base is not None:
                    base.void = True  # 前半句的决定作废了，不再拿它合并
                # 打断：这句话到此为止（已经说出的部分控制层记下了），后面说的不听
                self._interrupting = True
                self.ep.reset()
                self._segments = []
                self._merge_base = None
                self._loud_pending = False
            await self.asr.discard()
            await self._deliver(decision, kind="interrupt", no_barge=True)
        except AppError as exc:
            logger.warning("问控制层要不要打断时出错：%s", exc.message)
        except Exception as exc:
            log_exception(logger, "问控制层要不要打断时出错", exc)

    # ---------- 沉默 ----------

    def _arm_silence(self) -> None:
        _cancel(self._silence_task)
        if self._simulation and not self._ended:
            self._silence_task = asyncio.create_task(self._silence())

    async def _silence(self) -> None:
        await asyncio.sleep(self.settings.NO_ANSWER_SECONDS)
        if self._ended or self.ep.in_speech or self._open_turn or self._speaking:
            return
        self._utt += 1
        now = time.monotonic()
        turn = _Turn(utt=self._utt, segments=[], prev=None, silent=True, t_end=now, t_text=now)
        self._open_turn = turn
        turn.task = self._spawn(self._run_turn(turn))

    # ---------- 按钮（提示、重答、下一题、结束） ----------

    async def _on_command(self, name: str) -> None:
        _cancel(self._silence_task)
        if self._speaking is not None or (self._speak_task and not self._speak_task.done()):
            _cancel(self._speak_task)
            _cancel(self._playback_task)
            self.recorder.cut_voice()
            self._speaking = None
            await self._send({"type": "clear"})
        for turn in (self._open_turn, self._merge_base):
            if turn is not None:
                turn.void = True
        self._open_turn = self._merge_base = None
        self._interrupting = False
        if self.ep.in_speech or self._loud_pending:
            self.ep.reset()
            self._segments = []
            self._loud_pending = False
            await self.asr.discard()
        try:
            async with self._lock:
                decision = await self.control.command(name)
        except AppError as exc:
            await self._error(exc.message)
            return
        except Exception as exc:
            log_exception(logger, "处理按钮操作出错", exc)
            await self._error(INTERNAL)
            return
        await self._deliver(decision, kind=f"command:{name}")

    # ---------- 小工具 ----------

    def _next_rid(self) -> int:
        self._rid += 1
        return self._rid

    def _spawn(self, coro) -> asyncio.Task:
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def _send(self, message: dict) -> None:
        await self.transport.send_json(message)

    async def _error(self, message: str, *, code: str = "error") -> None:
        await self._send({"type": "error", "code": code, "message": message})


def _cancel(task: asyncio.Task | None) -> None:
    if task is not None and not task.done():
        task.cancel()
