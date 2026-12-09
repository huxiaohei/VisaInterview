"""配置二：识别 + 控制层 + 合成的管线。

说完的判定在中转这一层做（对收到的音频做能量检测），不依赖服务端事件。
参数：
  asr        live（gpt-live-transcribe，流式）| whisper-large-v3 | whisper-1（整段上传）
  tts        语音合成型号，默认 gpt-4o-mini-tts（用 SSE 流式取音频）
  silence_ms 静音多久算说完（默认 500）
  eager_ms   静音多久就先开工（默认等于 silence_ms，即不抢跑）。小于 silence_ms 时：
             识别、控制层、合成提前开始，但音频要等静音满 silence_ms 才放给浏览器；
             其间申请人又开口，这次结果作废。
  max_answer_s 回答连续超过多少秒由控制层打断（默认 0 不打断）
  ctrl=instant 控制层不调模型、立刻给下一题；tts_cache=1 固定问题的音频预先合成好。
             这两个只用来量延迟下限，不是可用的配置。
"""
import asyncio
import base64
import collections
import json

import websockets

from common import BASE, FRAME_MS, WS_BASE, auth, describe, http, now_ms, rms, wav_bytes
from controller import FIXED, OVERLONG, pick
import controller

LOUD = 400            # 16 位采样的均方根阈值，约为满幅的 1.2%
ONSET_FRAMES = 3      # 连续 3 帧（60 毫秒）有声算开口


TTS_CACHE: dict[tuple, bytes] = {}


async def synth(out, text: str, lang: str, voice: str, model: str, q: asyncio.Queue, tm: dict, use_cache: bool = False):
    """流式合成，音频块放进队列；None 表示结束。两种配置共用。"""
    tm["t_tts_start"] = now_ms()
    key = (model, voice, lang, text)
    if use_cache and key in TTS_CACHE:
        tm["t_tts_first"] = now_ms()
        tm["tts_cached"] = True
        await q.put(TTS_CACHE[key])
        await q.put(None)
        return
    instr = ("用标准普通话，语气专业、简短、中性，像签证官。" if lang == "zh"
             else "Speak like a US visa officer: professional, brief, neutral.")
    pcm = b""
    try:
        async with http().stream("POST", BASE + "/v1/audio/speech", headers=auth(), json={
                "model": model, "input": text, "voice": voice, "instructions": instr,
                "response_format": "pcm", "stream_format": "sse"}) as r:
            r.raise_for_status()
            carry = b""
            async for line in r.aiter_lines():
                if not line.startswith("data:") or line.strip() == "data: [DONE]":
                    continue
                d = json.loads(line[5:])
                if d.get("type") == "speech.audio.delta":
                    tm.setdefault("t_tts_first", now_ms())
                    buf = carry + base64.b64decode(d["audio"])
                    carry = buf[len(buf) // 2 * 2:]
                    pcm += buf[: len(buf) // 2 * 2]
                    await q.put(buf[: len(buf) // 2 * 2])
                elif d.get("type") == "speech.audio.done":
                    if use_cache:
                        TTS_CACHE[key] = pcm
                    await out({"type": "usage", "kind": "tts", "model": model, "usage": d.get("usage"), "chars": len(text)})
    except asyncio.CancelledError:
        raise
    except Exception as e:  # noqa: BLE001
        await out({"type": "error", "where": "tts", "detail": type(e).__name__})
    await q.put(None)


async def warm_cache(out, lang: str, voice: str, model: str):
    """把固定问题的音频预先合成好。"""
    async def one(text):
        q: asyncio.Queue = asyncio.Queue()
        await synth(out, text, lang, voice, model, q, {}, use_cache=True)
    await asyncio.gather(*(one(t) for t in FIXED[lang]))


class PipelineSession:
    def __init__(self, out, p: dict, state: dict):
        self.out, self.p, self.state = out, p, state
        self.lang = p.get("lang", "en")
        self.asr = p.get("asr", "live")
        self.tts = p.get("tts", "gpt-4o-mini-tts")
        self.voice = p.get("voice", "ash")
        self.silence_ms = int(p.get("silence_ms", 500))
        self.eager_ms = min(int(p.get("eager_ms", self.silence_ms)), self.silence_ms)
        self.max_answer_s = float(p.get("max_answer_s", 0))
        self.next = pick(p)
        self.cache = p.get("tts_cache") == "1"
        self.pre_audio = False              # 已判定说完、但面试官的音频还没开始发
        self.preroll = collections.deque(maxlen=15)
        self.in_speech = False
        self.loud_run = 0
        self.last_loud = 0.0
        self.onset_t = 0.0
        self.utt: list[bytes] = []          # 当前这句话的全部音频帧
        self.pending: asyncio.Task | None = None   # 抢跑中、还没放行的那一轮
        self.gate = asyncio.Event()
        self.speak_task: asyncio.Task | None = None
        self.speaking = False
        self.interrupting = False           # 面试官正在打断过长的回答
        self.rid = 0
        self.asr_ws = None
        self.asr_reader: asyncio.Task | None = None
        self.seg_futs: list[asyncio.Future] = []   # 流式识别：每次提交对应一个结果
        self.seg_from = 0                   # 当前这句话从第几个结果开始
        self.closed = False

    # ---------- 生命周期 ----------
    async def start(self, resumed: bool):
        if self.asr == "live":
            await self._asr_connect()
        if self.cache:
            await warm_cache(self.out, self.lang, self.voice, self.tts)
        if resumed and self.state["history"]:
            last = next((t["text"] for t in reversed(self.state["history"]) if t["role"] == "interviewer"), None)
            if last:   # 断线恢复：把上一个问题再说一遍
                self.speak_task = asyncio.create_task(self._speak(last, {"resumed": True, "action": "repeat"}))
        else:
            dec = await self.next([], self.lang)
            self.state["history"].append({"role": "interviewer", "text": dec["text"]})
            self.speak_task = asyncio.create_task(self._speak(dec["text"], {"action": dec["action"], "opening": True}))

    async def close(self):
        self.closed = True
        for t in (self.pending, self.speak_task, self.asr_reader):
            if t:
                t.cancel()
        if self.asr_ws:
            await self.asr_ws.close()

    async def on_msg(self, m: dict):
        if m.get("type") == "playback_end":
            self.speaking = False
            self.interrupting = False
        elif m.get("type") == "barge":          # 浏览器本地已经停了播放
            self._stop_speaking(send_clear=False)
        elif m.get("type") == "drop_upstream" and self.asr_ws:   # 测断线恢复用
            await self.asr_ws.close()

    # ---------- 流式识别连接 ----------
    async def _asr_connect(self):
        t0 = now_ms()
        self.asr_ws = await websockets.connect(
            WS_BASE + "/v1/realtime?intent=transcription&model=gpt-live-transcribe",
            additional_headers=auth(), max_size=None, open_timeout=20)
        await self.asr_ws.recv()
        await self.asr_ws.send(json.dumps({"type": "session.update", "session": {"type": "transcription", "audio": {"input": {
            "format": {"type": "audio/pcm", "rate": 24000},
            "transcription": {"model": "gpt-live-transcribe"}, "turn_detection": None}}}}))
        self.asr_reader = asyncio.create_task(self._asr_read())
        await self.out({"type": "upstream", "what": "asr_connected", "ms": round(now_ms() - t0)})

    async def _asr_read(self):
        try:
            async for raw in self.asr_ws:
                m = json.loads(raw)
                if m["type"] == "conversation.item.input_audio_transcription.completed":
                    for f in self.seg_futs:
                        if not f.done():
                            f.set_result(m.get("transcript", ""))
                            break
                    await self.out({"type": "usage", "kind": "asr", "model": "gpt-live-transcribe", "usage": m.get("usage")})
                elif m["type"] == "error":
                    await self.out({"type": "error", "where": "asr", "detail": m.get("error", {}).get("message", "")[:200]})
                    for f in self.seg_futs:
                        if not f.done():
                            f.set_result("")
                            break
        except Exception:  # noqa: BLE001
            pass
        if not self.closed:   # 上游断了：自动重连
            await self.out({"type": "upstream", "what": "asr_closed"})
            for f in self.seg_futs:
                if not f.done():
                    f.set_result("")
            try:
                await self._asr_connect()
            except Exception as e:  # noqa: BLE001
                await self.out({"type": "error", "where": "asr_reconnect", "detail": describe(e)})

    async def _asr_send(self, frame: bytes):
        try:
            await self.asr_ws.send(json.dumps({"type": "input_audio_buffer.append", "audio": base64.b64encode(frame).decode()}))
        except Exception:  # noqa: BLE001  断线期间的音频丢掉
            pass

    async def _transcribe(self) -> str:
        if self.asr == "live":
            fut = asyncio.get_running_loop().create_future()
            self.seg_futs.append(fut)
            await self.asr_ws.send(json.dumps({"type": "input_audio_buffer.commit"}))
            # 必须 shield：这一轮被作废（取消）时，不能把占位也取消掉，否则后面的识别结果会错位
            parts = await asyncio.wait_for(asyncio.gather(*(asyncio.shield(f) for f in self.seg_futs[self.seg_from:])), 20)
            return " ".join(x.strip() for x in parts if x.strip())
        pcm = b"".join(self.utt)
        r = await http().post(BASE + "/v1/audio/transcriptions", headers=auth(),
                              data={"model": self.asr}, files={"file": ("a.wav", wav_bytes(pcm), "audio/wav")})
        r.raise_for_status()
        await self.out({"type": "usage", "kind": "asr", "model": self.asr, "usage": {"seconds": round(len(pcm) / 48000, 2)}})
        return r.json().get("text", "").strip()

    # ---------- 音频进来 ----------
    async def on_audio(self, frame: bytes):
        now = now_ms()
        loud = rms(frame) > LOUD
        self.loud_run = self.loud_run + 1 if loud else 0
        if loud:
            self.last_loud = now
        if self.interrupting:       # 面试官打断期间，申请人还在说的话不处理
            return
        if not self.in_speech:
            self.preroll.append(frame)
            if self.loud_run >= ONSET_FRAMES:
                self.in_speech = True
                if self.pre_audio and self.speak_task and not self.speak_task.done():
                    # 刚才判定"说完"是句中停顿：面试官还没出声，申请人接着说。上一轮作废，两段话合并成一句
                    self.speak_task.cancel()
                    self.pre_audio = False
                    self.utt = self.utt + list(self.preroll)
                    await self.out({"type": "merged", "t": now})
                else:
                    self.onset_t = now - ONSET_FRAMES * FRAME_MS      # 合并续说时不重置：回答时长从第一次开口算起
                    self.utt = list(self.preroll)
                    self.seg_from = len(self.seg_futs)
                self.gate = asyncio.Event()
                if self.speaking or (self.speak_task and not self.speak_task.done()):
                    self._stop_speaking(send_clear=True)     # 申请人打断面试官
                    await self.out({"type": "barge_detected", "t": now})
                if self.asr == "live":
                    for f in self.preroll:
                        await self._asr_send(f)
            return
        self.utt.append(frame)
        if self.asr == "live":
            await self._asr_send(frame)
        if loud and self.pending and not self.gate.is_set():
            self.pending.cancel()       # 抢跑后申请人又开口：作废
            self.pending = None
            await self.out({"type": "eager_cancelled", "t": now})
        sil = now - self.last_loud
        if sil >= self.eager_ms and self.pending is None:
            self.pending = asyncio.create_task(self._turn(self.last_loud, now))
        if sil >= self.silence_ms:
            self.in_speech = False
            self.pre_audio = True
            self.gate.set()
            self.speak_task, self.pending = self.pending, None
            self.preroll.clear()
            return
        if self.max_answer_s and now - self.onset_t > self.max_answer_s * 1000 and self.pending is None:
            self.interrupting = True
            self.in_speech = False
            self.speak_task = asyncio.create_task(self._interrupt(now))

    def _stop_speaking(self, send_clear: bool):
        if self.speak_task and not self.speak_task.done():
            self.speak_task.cancel()
        self.speaking = False
        if send_clear:
            asyncio.create_task(self.out({"type": "clear"}))

    # ---------- 一轮：识别 → 控制层 → 合成 ----------
    async def _turn(self, t_last_loud: float, t_start: float):
        try:
            tm = {"t_last_loud": t_last_loud, "t_start": t_start, "silence_ms": self.silence_ms, "eager_ms": self.eager_ms}
            text = await self._transcribe()
            tm["t_asr_done"] = now_ms()
            hist = self.state["history"] + [{"role": "applicant", "text": text}]
            dec = await self.next(hist, self.lang)
            tm["t_ctrl_done"] = now_ms()
            tm["ctrl_ok"] = controller.CALLS[-1]["ok"]
            await self.out({"type": "usage", "kind": "ctrl", "model": controller.CALLS[-1]["model"], "usage": controller.CALLS[-1]["usage"]})
            q: asyncio.Queue = asyncio.Queue()
            synth = asyncio.create_task(self._synth(dec["text"], q, tm))
            try:
                await self.gate.wait()      # 静音满 silence_ms 才放行
                tm["t_gate"] = now_ms()

                def commit():       # 面试官的音频真的开始发了，这一轮才记入历史
                    self.pre_audio = False
                    self.state["history"] = hist + [{"role": "interviewer", "text": dec["text"]}]
                    if dec["action"] == "end":
                        self.state["history"] = []      # 测量时一场问完就从头再来
                await self._forward(q, {"transcript": text, "text": dec["text"], "action": dec["action"], "timings": tm}, commit)
            finally:
                synth.cancel()
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            await self.out({"type": "error", "where": "turn", "detail": type(e).__name__})

    async def _interrupt(self, t_decide: float):
        """控制层决定打断过长的回答。"""
        try:
            tm = {"t_decide": t_decide}
            partial = await self._transcribe()
            tm["t_asr_done"] = now_ms()
            hist = self.state["history"] + [{"role": "applicant", "text": OVERLONG + " " + partial}]
            dec = await self.next(hist, self.lang)
            tm["t_ctrl_done"] = now_ms()
            self.state["history"] = hist + [{"role": "interviewer", "text": dec["text"]}]
            q: asyncio.Queue = asyncio.Queue()
            synth = asyncio.create_task(self._synth(dec["text"], q, tm))
            try:
                await self._forward(q, {"interrupt": True, "transcript": partial, "text": dec["text"], "action": dec["action"], "timings": tm})
            finally:
                synth.cancel()
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            self.interrupting = False
            await self.out({"type": "error", "where": "interrupt", "detail": type(e).__name__})

    async def _speak(self, text: str, meta: dict):
        q: asyncio.Queue = asyncio.Queue()
        tm: dict = {}
        synth = asyncio.create_task(self._synth(text, q, tm))
        try:
            await self._forward(q, {**meta, "text": text, "timings": tm})
        finally:
            synth.cancel()

    async def _synth(self, text: str, q: asyncio.Queue, tm: dict):
        await synth(self.out, text, self.lang, self.voice, self.tts, q, tm, self.cache)

    async def _forward(self, q: asyncio.Queue, meta: dict, on_first=None):
        self.rid += 1
        first = True
        while True:
            chunk = await q.get()
            if chunk is None:
                break
            if first:
                first = False
                if on_first:
                    on_first()
                self.speaking = True
                meta["timings"]["t_sent"] = now_ms()
                await self.out({"type": "audio_start", "rid": self.rid, **meta})
            await self.out(chunk)
        await self.out({"type": "audio_end", "rid": self.rid})
