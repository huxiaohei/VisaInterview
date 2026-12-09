"""配置一：端到端实时语音模型（gpt-realtime-2.1）负责听和说，每轮通过工具调用向控制层要下一句。

流程：服务端判定申请人说完 → 模型被强制调用工具 next_step(transcript) → 中转调控制层 →
把结果作为工具输出交回，并要求模型一字不差地说出来。
参数：silence_ms（服务端静音判定，默认 500）、max_answer_s（回答超过多少秒由控制层打断，默认 0 不打断）
  speak=tts   变体"混合"：实时模型只负责听（判定说完 + 给出转写），说的部分改用流式语音合成
  ctrl=instant、tts_cache=1  只用来量延迟下限，见 pipeline_adapter.py
  mode=free   配置三：模型拿着面试策略和事实底稿自己提问，不调工具；另开一路流式识别拿申请人的文字，
              控制层在旁边看转写（controller.supervise），发现问题时往会话里插一条系统消息纠偏
  interrupt=server|none  申请人开口时是否让服务端自动取消正在进行的应答。默认 none：
              2026-12-07 实测，应答刚创建（约 0.3 秒内）就被取消时，中转站会以 1008 usage_incomplete 关闭会话，
              多次之后整个账号的实时会话被临时封禁。所以默认不取消，由中转丢弃多余的音频。
"""
import asyncio
import base64
import json

import websockets

from common import WS_BASE, auth, describe, now_ms
from controller import OVERLONG, pick, policy_prompt, supervise
from pipeline_adapter import synth, warm_cache
import controller

MODEL = "gpt-realtime-2.1"
INSTR = """You are the voice of a visa interviewer. You only listen and speak; you never decide what to say.
Every time the applicant finishes speaking, call the tool next_step with a faithful, verbatim transcript of everything the applicant has said since the interviewer last spoke, in the language(s) they used (keep English names in English; do not translate, summarise or correct).
Never ask questions, comment or evaluate on your own."""
SAY = "Say exactly the following sentence, word for word, in a professional, brief, neutral tone. Do not add, omit or change anything:\n"


class RealtimeSession:
    def __init__(self, out, p: dict, state: dict):
        self.out, self.p, self.state = out, p, state
        self.lang = p.get("lang", "en")
        self.voice = p.get("voice", "marin")
        self.silence_ms = int(p.get("silence_ms", 500))
        self.max_answer_s = float(p.get("max_answer_s", 0))
        self.next = pick(p)
        self.speak = p.get("speak", "realtime")
        self.tts = p.get("tts", "gpt-4o-mini-tts")
        self.tts_voice = p.get("tts_voice", "ash")
        self.cache = p.get("tts_cache") == "1"
        self.tts_task: asyncio.Task | None = None
        self.free = p.get("mode") == "free"
        self.server_interrupt = p.get("interrupt", "none") == "server"
        self.user_talking = False
        self.prefix: list[str] = []     # 句中停顿被判成"说完"时，前半句的转写
        self.asr = None                 # 配置三旁路用的流式识别连接
        self.asr_reader: asyncio.Task | None = None
        self.asr_on = False
        self.preroll: list[bytes] = []
        self.heard: list[str] = []      # 申请人这一轮说的话（旁路识别结果）
        self.sup_tasks: set = set()
        self.ws = None
        self.reader: asyncio.Task | None = None
        self.idle = asyncio.Event()
        self.idle.set()
        self.call_task: asyncio.Task | None = None
        self.long_timer: asyncio.Task | None = None
        self.speaking = False
        self.interrupting = False
        self.rid = 0
        self.say_meta: dict | None = None      # 下一段要说的话的说明，随第一帧音频发给浏览器
        self.cur_say: dict | None = None
        self.t_vad_stop = 0.0
        self.closed = False

    def _session(self):
        td = {"type": "server_vad", "threshold": 0.5, "prefix_padding_ms": 300, "silence_duration_ms": self.silence_ms,
              "create_response": not self.interrupting, "interrupt_response": self.server_interrupt and not self.interrupting}
        sess = {"type": "realtime", "output_modalities": ["audio"],
                "audio": {"input": {"format": {"type": "audio/pcm", "rate": 24000}, "turn_detection": td},
                          "output": {"format": {"type": "audio/pcm", "rate": 24000}, "voice": self.voice}}}
        if self.free:
            sess.update({"instructions": policy_prompt(self.lang), "tools": [], "tool_choice": "none"})
        else:
            sess.update({"instructions": INSTR, "tool_choice": "required", "tools": [{
                "type": "function", "name": "next_step",
                "description": "Report what the applicant just said and get the exact sentence to speak next.",
                "parameters": {"type": "object", "properties": {"transcript": {"type": "string"}}, "required": ["transcript"]}}]})
        return {"type": "session.update", "session": sess}

    # ---------- 配置三的旁路：另一路流式识别 + 监督 ----------
    async def _asr_connect(self):
        self.asr = await websockets.connect(WS_BASE + "/v1/realtime?intent=transcription&model=gpt-live-transcribe",
                                            additional_headers=auth(), max_size=None, open_timeout=20)
        await self.asr.recv()
        await self.asr.send(json.dumps({"type": "session.update", "session": {"type": "transcription", "audio": {"input": {
            "format": {"type": "audio/pcm", "rate": 24000}, "transcription": {"model": "gpt-live-transcribe"}, "turn_detection": None}}}}))
        self.asr_reader = asyncio.create_task(self._asr_read())

    async def _asr_read(self):
        try:
            async for raw in self.asr:
                m = json.loads(raw)
                if m["type"] == "conversation.item.input_audio_transcription.completed":
                    self.heard.append(m.get("transcript", "").strip())
                    await self.out({"type": "heard", "text": m.get("transcript", "")})
                    await self.out({"type": "usage", "kind": "asr", "model": "gpt-live-transcribe", "usage": m.get("usage")})
        except Exception:  # noqa: BLE001
            pass

    async def _asr_send(self, obj: dict):
        try:
            await self.asr.send(json.dumps(obj))
        except Exception:  # noqa: BLE001
            pass

    async def _supervise(self, spoken: str):
        """面试官说完一句后，旁路检查这一句；不在应答路径上。"""
        await asyncio.sleep(0.3)     # 等申请人上一句的识别结果到齐
        if self.heard:
            self.state["history"].append({"role": "applicant", "text": " ".join(self.heard)})
            self.heard = []
        self.state["history"].append({"role": "interviewer", "text": spoken})
        v = await supervise(list(self.state["history"]), self.lang)
        await self.out({"type": "supervise", "spoken": spoken, "verdict": v})
        await self.out({"type": "usage", "kind": "supervise", "model": controller.MODEL, "usage": v.get("usage")})
        if not v.get("ok") and v.get("correction"):
            await self._send({"type": "conversation.item.create", "item": {"type": "message", "role": "system", "content": [
                {"type": "input_text", "text": "[Supervisor] " + v["correction"]}]}})

    async def _connect(self):
        t0 = now_ms()
        self.ws = await websockets.connect(WS_BASE + "/v1/realtime?model=" + MODEL, additional_headers=auth(), max_size=None, open_timeout=20)
        await self.ws.recv()
        await self._send(self._session())
        self.idle.set()
        self.reader = asyncio.create_task(self._read())
        await self.out({"type": "upstream", "what": "realtime_connected", "ms": round(now_ms() - t0)})

    async def start(self, resumed: bool):
        await self._connect()
        if self.free:
            await self._asr_connect()
            if not (resumed and self.state["history"]):
                self.say_meta = {"opening": True, "free": True, "timings": {"t_say_sent": now_ms()}}
                self.idle.clear()
                await self._send({"type": "response.create"})
                return
        if self.cache:
            await warm_cache(self.out, self.lang, self.tts_voice, self.tts)
        if resumed and self.state["history"]:
            last = next((t["text"] for t in reversed(self.state["history"]) if t["role"] == "interviewer"), None)
            if last:
                await self._say(last, {"resumed": True, "action": "repeat", "timings": {}})
        else:
            dec = await self.next([], self.lang)
            self.state["history"].append({"role": "interviewer", "text": dec["text"]})
            await self._say(dec["text"], {"opening": True, "action": dec["action"], "timings": {}})

    async def close(self):
        self.closed = True
        for t in (self.reader, self.call_task, self.long_timer, self.tts_task, self.asr_reader, *self.sup_tasks):
            if t:
                t.cancel()
        if self.ws:
            await self.ws.close()
        if self.asr:
            await self.asr.close()

    async def _send(self, obj: dict):
        try:
            await self.ws.send(json.dumps(obj))
        except Exception:  # noqa: BLE001  上游断线期间丢弃
            pass

    async def on_audio(self, frame: bytes):
        b64 = base64.b64encode(frame).decode()
        await self._send({"type": "input_audio_buffer.append", "audio": b64})
        if self.free:       # 旁路识别只送申请人说话的那一段（带 0.3 秒前导）
            if self.asr_on:
                await self._asr_send({"type": "input_audio_buffer.append", "audio": b64})
            else:
                self.preroll = (self.preroll + [b64])[-20:]

    async def on_msg(self, m: dict):
        if m.get("type") == "playback_end":
            self.speaking = False
            if self.interrupting:
                self.interrupting = False
                await self._send(self._session())      # 恢复自动应答
        elif m.get("type") == "barge":
            self.speaking = False
            if self.tts_task and not self.tts_task.done():
                self.tts_task.cancel()
            elif not self.idle.is_set() and self.server_interrupt:
                await self._send({"type": "response.cancel"})
        elif m.get("type") == "drop_upstream":
            await self.ws.close()

    async def _say_tts(self, text: str, meta: dict):
        q: asyncio.Queue = asyncio.Queue()
        task = asyncio.create_task(synth(self.out, text, self.lang, self.tts_voice, self.tts, q, meta["timings"], self.cache))
        try:
            first = True
            while (chunk := await q.get()) is not None:
                if first:
                    first = False
                    self.rid += 1
                    self.speaking = True
                    meta["timings"]["t_first_audio"] = now_ms()
                    await self.out({"type": "audio_start", "rid": self.rid, **meta})
                await self.out(chunk)
            await self.out({"type": "audio_end", "rid": self.rid})
        finally:
            task.cancel()

    async def _say(self, text: str, meta: dict):
        if self.speak == "tts":
            meta["text"] = text
            meta["timings"]["t_say_sent"] = now_ms()
            if self.tts_task and not self.tts_task.done():
                self.tts_task.cancel()
            self.tts_task = asyncio.create_task(self._say_tts(text, meta))
            return
        await asyncio.wait_for(self.idle.wait(), 10)
        self.idle.clear()
        meta["text"] = text
        meta["timings"]["t_say_sent"] = now_ms()
        self.say_meta = meta
        await self._send({"type": "response.create", "response": {"tool_choice": "none", "instructions": SAY + text, "metadata": {"kind": "say"}}})

    async def _handle_call(self, call_id: str, args: str):
        tm = {"t_vad_stop": self.t_vad_stop, "t_call": now_ms(), "silence_ms": self.silence_ms}
        try:
            transcript = json.loads(args).get("transcript", "")
        except Exception:  # noqa: BLE001
            transcript = ""
        transcript = " ".join([*self.prefix, transcript]).strip()
        self.prefix = []
        hist = self.state["history"] + [{"role": "applicant", "text": transcript}]
        dec = await self.next(hist, self.lang)
        tm["t_ctrl_done"] = now_ms()
        tm["ctrl_ok"] = controller.CALLS[-1]["ok"]
        await self.out({"type": "usage", "kind": "ctrl", "model": controller.CALLS[-1]["model"], "usage": controller.CALLS[-1]["usage"]})
        self.state["history"] = hist + [{"role": "interviewer", "text": dec["text"]}]
        if dec["action"] == "end":
            self.state["history"] = []
        await self._send({"type": "conversation.item.create", "item": {"type": "function_call_output", "call_id": call_id,
                                                                     "output": json.dumps({"text": dec["text"]}, ensure_ascii=False)}})
        await self._say(dec["text"], {"transcript": transcript, "action": dec["action"], "timings": tm})

    async def _overlong(self):
        await asyncio.sleep(self.max_answer_s)
        t_decide = now_ms()
        self.interrupting = True
        await self._send(self._session())          # 关掉自动应答和自动打断，免得申请人还在说的话把面试官打断
        await self._send({"type": "input_audio_buffer.clear"})
        if self.free:
            # 配置三：模型自己不会在申请人说话时插话，由旁路按时长下指令让它打断
            await asyncio.wait_for(self.idle.wait(), 10)
            self.idle.clear()
            self.say_meta = {"interrupt": True, "free": True, "timings": {"t_decide": t_decide, "t_say_sent": now_ms()}}
            await self._send({"type": "response.create", "response": {"metadata": {"kind": "say"}, "instructions":
                              policy_prompt(self.lang) + "\nThe applicant's current answer is running too long. Cut in now: say \"Thank you.\" and ask your next question."}})
            return
        # 实时会话里拿不到申请人说到一半的文字（中转站不支持会话内转写），控制层只能按时长决定
        hist = self.state["history"] + [{"role": "applicant", "text": OVERLONG + " (transcript not available)"}]
        dec = await self.next(hist, self.lang)
        self.state["history"] = hist + [{"role": "interviewer", "text": dec["text"]}]
        await self._say(dec["text"], {"interrupt": True, "action": dec["action"], "timings": {"t_decide": t_decide, "t_ctrl_done": now_ms()}})

    async def _read(self):
        try:
            async for raw in self.ws:
                m = json.loads(raw)
                t = m["type"]
                if t == "response.output_audio.delta":
                    if self.free and self.say_meta is None and self.cur_say is None and not self.user_talking:
                        self.say_meta = {"free": True, "timings": {"t_vad_stop": self.t_vad_stop, "silence_ms": self.silence_ms}}
                    if self.say_meta is not None:
                        if self.long_timer and not self.say_meta.get("interrupt"):
                            self.long_timer.cancel()        # 面试官正常开口了：这一轮回答结束，停掉"回答过长"的计时
                            self.long_timer = None
                        self.rid += 1
                        self.speaking = True
                        self.cur_say, self.say_meta = self.say_meta, None
                        self.cur_say["timings"]["t_first_audio"] = now_ms()
                        await self.out({"type": "audio_start", "rid": self.rid, **self.cur_say})
                    if self.speaking:
                        await self.out(base64.b64decode(m["delta"]))
                elif t == "input_audio_buffer.speech_started":
                    if self.interrupting:
                        continue
                    self.user_talking = True
                    self.say_meta = None if self.free else self.say_meta
                    if self.free and not self.asr_on:
                        self.asr_on = True
                        for b in self.preroll:
                            await self._asr_send({"type": "input_audio_buffer.append", "audio": b})
                    if self.speaking or (self.tts_task and not self.tts_task.done()):
                        self.speaking = False
                        if self.tts_task:
                            self.tts_task.cancel()
                        await self.out({"type": "clear"})
                        await self.out({"type": "barge_detected", "t": now_ms()})
                    if self.call_task and not self.call_task.done():
                        self.call_task.cancel()     # 申请人又开口：上一轮作废
                    if self.max_answer_s and (self.long_timer is None or self.long_timer.done()):
                        self.long_timer = asyncio.create_task(self._overlong())    # 回答时长从第一次开口算起，句中停顿不重置
                elif t == "input_audio_buffer.speech_stopped":
                    self.t_vad_stop = now_ms()
                    self.user_talking = False
                    if self.free and self.asr_on:
                        self.asr_on = False
                        await self._asr_send({"type": "input_audio_buffer.commit"})
                elif t == "input_audio_buffer.committed" and self.interrupting:
                    await self._send({"type": "conversation.item.delete", "item_id": m.get("item_id")})   # 被打断的残余音频不留在上下文里
                elif t == "response.created":
                    self.idle.clear()
                elif t == "response.function_call_arguments.done":
                    if self.user_talking and not self.interrupting:
                        # 申请人又接着说了：这次调用作废，但把工具输出补上，免得上下文里留一个没有结果的调用
                        try:        # 前半句的转写留着，和后半句拼起来再交给控制层
                            self.prefix.append(json.loads(m.get("arguments", "{}")).get("transcript", ""))
                        except Exception:  # noqa: BLE001
                            pass
                        await self._send({"type": "conversation.item.create", "item": {"type": "function_call_output", "call_id": m["call_id"], "output": "{\"ignored\": true}"}})
                        await self.out({"type": "merged", "t": now_ms()})
                    elif not self.interrupting:
                        self.call_task = asyncio.create_task(self._handle_call(m["call_id"], m.get("arguments", "{}")))
                elif t == "response.output_audio_transcript.done":
                    if self.cur_say:
                        await self.out({"type": "spoken", "rid": self.rid, "expected": self.cur_say.get("text"), "actual": m.get("transcript")})
                        if self.free and m.get("transcript"):
                            tk = asyncio.create_task(self._supervise(m["transcript"]))
                            self.sup_tasks.add(tk)
                            tk.add_done_callback(self.sup_tasks.discard)
                elif t == "response.done":
                    self.idle.set()
                    resp = m.get("response", {})
                    await self.out({"type": "usage", "kind": "realtime", "model": MODEL, "usage": resp.get("usage"), "status": resp.get("status")})
                    if (resp.get("metadata") or {}).get("kind") == "say" or (self.free and self.cur_say is not None):
                        await self.out({"type": "audio_end", "rid": self.rid})
                        self.cur_say = None
                elif t == "error":
                    await self.out({"type": "error", "where": "realtime", "detail": m.get("error", {}).get("message", "")[:200]})
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            pass
        if not self.closed:    # 上游断了：自动重连。对话历史在控制层手里，不需要往新会话里补
            await self.out({"type": "upstream", "what": "realtime_closed"})
            for attempt in range(4):       # 重连失败时记下状态码，隔 1 秒再试，最多 4 次
                try:
                    await self._connect()
                    break
                except Exception as e:  # noqa: BLE001
                    await self.out({"type": "error", "where": "realtime_reconnect", "attempt": attempt + 1, "detail": describe(e)})
                    await asyncio.sleep(1)
