"""把"实时会话被中转站以 1008 usage_incomplete 关闭"的问题测清楚。

不经过浏览器，直接对实时接口回放合成音频（clips/en01.wav 去掉首尾静音后的那句话）。
场景：
  pause   说一句 → 停顿 gap 毫秒 → 接着说一句（模拟句中停顿），看会话是否被关
  barge   让模型说一句长话，开口 delay 毫秒后申请人插话，看会话是否被关
  early   模型刚被要求开口（还没出声）时申请人就开口
  conc    同时开 5 个会话
应答方式 mode：
  auto          服务端自动应答 + 自动打断（默认配置）
  no_interrupt  服务端自动应答，不自动打断
  manual        关掉自动应答和自动打断，由中转在"说完"事件后手动触发应答；申请人再开口时不取消
  manual_cancel 同上，但申请人再开口时由中转发 response.cancel
结果写 results/realtime-close-probe.json
用法：uv run python probe_realtime_close.py safe|barge      （full 是首次探测的计划，会触发账号封禁，不要再跑）
"""
import asyncio
import base64
import json
import pathlib
import time
import wave

import websockets

from common import WS_BASE, auth, describe, rms

HERE = pathlib.Path(__file__).parent
URL = WS_BASE + "/v1/realtime?model=gpt-realtime-2.1"
LONG = "Say exactly: Thank you for coming in today. Before we begin, please make sure that all of your documents are ready, and answer each question clearly and briefly."


def speech() -> bytes:
    pcm = wave.open(str(HERE / "clips" / "en01.wav")).readframes(10 ** 9)
    frames = [pcm[i:i + 960] for i in range(0, len(pcm), 960)]
    loud = [i for i, f in enumerate(frames) if rms(f) > 400]
    return b"".join(frames[loud[0]:loud[-1] + 1])


SP = speech()
SIL = lambda ms: b"\0" * (48 * ms)  # noqa: E731


def session(mode: str, silence_ms: int) -> dict:
    auto = mode in ("auto", "no_interrupt")
    return {"type": "session.update", "session": {
        "type": "realtime", "instructions": "You only listen. When the user finishes speaking, call next_step with the transcript.",
        "output_modalities": ["audio"],
        "audio": {"input": {"format": {"type": "audio/pcm", "rate": 24000},
                            "turn_detection": {"type": "server_vad", "threshold": 0.5, "prefix_padding_ms": 300, "silence_duration_ms": silence_ms,
                                               "create_response": auto, "interrupt_response": mode == "auto"}},
                  "output": {"format": {"type": "audio/pcm", "rate": 24000}, "voice": "marin"}},
        "tools": [{"type": "function", "name": "next_step", "description": "report transcript",
                   "parameters": {"type": "object", "properties": {"transcript": {"type": "string"}}, "required": ["transcript"]}}],
        "tool_choice": "required"}}


async def run(scenario: str, mode: str, gap_ms: int = 0, silence_ms: int = 500, delay_ms: int = 1000) -> dict:
    res = {"scenario": scenario, "mode": mode, "gap_ms": gap_ms, "silence_ms": silence_ms, "delay_ms": delay_ms,
           "closed": False, "timeline": [], "responses": []}
    try:
        ws = await websockets.connect(URL, additional_headers=auth(), max_size=None, open_timeout=20)
    except Exception as e:  # noqa: BLE001
        res["connect_error"] = describe(e)
        return res
    await ws.recv()
    await ws.send(json.dumps(session(mode, silence_ms)))
    t0 = time.time()
    active = False
    first_audio = asyncio.Event()

    async def send_audio(pcm: bytes):
        for i in range(0, len(pcm), 960):
            await ws.send(json.dumps({"type": "input_audio_buffer.append", "audio": base64.b64encode(pcm[i:i + 960]).decode()}))
            await asyncio.sleep(0.02)

    async def feed():
        try:
            if scenario == "pause":
                await send_audio(SP + SIL(gap_ms) + SP + SIL(9000))
            else:
                await send_audio(SIL(300))
                await ws.send(json.dumps({"type": "response.create", "response": {"tool_choice": "none", "instructions": LONG}}))
                if scenario == "barge":
                    await asyncio.wait_for(first_audio.wait(), 15)
                    await send_audio(SIL(delay_ms))
                res["timeline"].append([round(time.time() - t0, 2), "(申请人开口)"])
                await send_audio(SP + SIL(9000))
        except Exception:  # noqa: BLE001  会话被关后发送会失败
            pass

    f = asyncio.create_task(feed())
    try:
        while True:
            m = json.loads(await asyncio.wait_for(ws.recv(), 10))
            t = m["type"]
            if t == "response.output_audio.delta":
                first_audio.set()
                continue
            if "delta" in t or t.startswith(("conversation.item", "response.output_item", "response.content_part", "rate_limits")):
                continue
            note = ""
            if t == "response.created":
                active = True
            elif t == "response.done":
                active = False
                r = m["response"]
                note = f"{r['status']} {(r.get('status_details') or {}).get('reason', '')} usage={'有' if r.get('usage') else '无'}"
                res["responses"].append({"status": r["status"], "reason": (r.get("status_details") or {}).get("reason"), "has_usage": bool(r.get("usage"))})
            elif t == "error":
                note = f"{m['error'].get('code')}: {m['error'].get('message', '')[:120]}"
            elif t == "input_audio_buffer.speech_stopped" and mode in ("manual", "manual_cancel"):
                await ws.send(json.dumps({"type": "response.create"}))
            elif t == "input_audio_buffer.speech_started" and active:
                note = "(应答进行中)"
                if mode == "manual_cancel" or (mode == "no_interrupt" and scenario != "pause"):
                    await ws.send(json.dumps({"type": "response.cancel"}))
                    note += " 中转发 response.cancel"
            elif t == "response.function_call_arguments.done":
                await ws.send(json.dumps({"type": "conversation.item.create", "item": {"type": "function_call_output", "call_id": m["call_id"], "output": "{\"text\":\"ok\"}"}}))
            res["timeline"].append([round(time.time() - t0, 2), t, note])
    except websockets.ConnectionClosed as e:
        res["closed"] = True
        res["close"] = f"{e.rcvd.code if e.rcvd else None} {e.rcvd.reason if e.rcvd else ''}"
        res["timeline"].append([round(time.time() - t0, 2), "(连接被关闭)", res["close"]])
    except asyncio.TimeoutError:
        pass
    f.cancel()
    try:
        await ws.close()
    except Exception:  # noqa: BLE001
        pass
    return res


PLANS = {
    # 首次探测用的全量计划（2026-12-07 19:52 跑的就是它，跑到一半账号被封）。不要再整份跑。
    "full": ([("pause", "auto", g, 500) for g in (550, 650, 800, 1000, 1500, 2500) for _ in range(3)]),
    # 不会取消任何应答的做法，没有被关的风险
    "safe": [("pause", "no_interrupt", 650, 500)] * 3 + [("pause", "manual", 650, 500)] * 3,
    # 打断时是否同样触发：有风险，每种只试很少几次，一旦被关就停
    "barge": [("barge", "auto", 0, 500)] * 2 + [("barge", "no_interrupt", 0, 500)] * 1,
}


async def main():
    import sys
    name = sys.argv[1] if len(sys.argv) > 1 else "safe"
    runs = []
    for p in PLANS[name]:           # 一个一个来；出现一次关闭或连不上就停，免得再次触发账号封禁
        r = await run(*p)
        runs.append(r)
        print(p, "被关" if r["closed"] else "正常", r.get("close", ""), r.get("connect_error", ""), [x["status"] for x in r["responses"]], flush=True)
        if r["closed"] or "connect_error" in r:
            print("出现关闭或连接失败，停止这份计划")
            break
        await asyncio.sleep(2)
    summary = {}
    for r in runs:
        k = f"{r['scenario']} mode={r['mode']} gap={r['gap_ms']} silence={r['silence_ms']}"
        s = summary.setdefault(k, {"runs": 0, "closed": 0, "connect_error": 0})
        s["runs"] += 1
        s["closed"] += r["closed"]
        s["connect_error"] += "connect_error" in r
    out = {"time": time.strftime("%Y-%m-%d %H:%M:%S"), "plan": name, "说明": __doc__, "summary": summary, "runs": runs}
    f = HERE / "results" / f"realtime-close-probe-{time.strftime('%Y%m%d-%H%M')}-{name}.json"
    f.write_text(json.dumps(out, ensure_ascii=False, indent=1))
    print("已写入", f.name)
    for k, v in summary.items():
        print(k, v)


asyncio.run(main())
