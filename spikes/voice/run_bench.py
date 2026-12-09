"""自动测量：用无头浏览器打开 web/index.html，把 clips/ 里的音频当作麦克风输入喂进去。

例：
  uv run python run_bench.py --config realtime --lang en
  uv run python run_bench.py --config pipeline --asr live --lang zh --eager-ms 200
  uv run python run_bench.py --config pipeline --asr whisper-large-v3 --lang en --items latency
  uv run python run_bench.py --config realtime --lang en --items stability --minutes 10

输出 results/<时间>-<配置>-<服务>-<语言>-<链路>[-标签].json。所有时间点都在浏览器端取得。
"""
import argparse
import asyncio
import json
import pathlib
import re
import socket
import statistics
import subprocess
import sys
import time

from playwright.async_api import async_playwright

import controller
from common import BASE, auth, http

HERE = pathlib.Path(__file__).parent
CLIPS = json.loads((HERE / "clips" / "clips.json").read_text())
KEEP = {"usage", "error", "upstream", "spoken", "ws_close", "ready", "eager_cancelled", "barge_detected", "merged", "heard", "supervise"}


def norm(s: str) -> str:
    return re.sub(r"[^0-9a-z一-鿿]", "", (s or "").lower())


def facts_hit(transcript: str, facts: list[str]) -> list[bool]:
    t = norm(transcript)
    return [any(norm(alt) in t for alt in f.split("|")) for f in facts]


def stats(xs: list[float]) -> dict:
    xs = sorted(x for x in xs if x is not None)
    if not xs:
        return {"n": 0}
    p95 = xs[min(len(xs) - 1, max(0, round(0.95 * len(xs)) - 1))]
    return {"n": len(xs), "median": round(statistics.median(xs)), "p95": round(p95), "max": round(xs[-1]), "min": round(xs[0])}


def slim(evs: list[dict]) -> list[dict]:
    """原始记录里保留时间点和说明，丢掉与测量无关的大字段。"""
    return [e for e in evs if e["type"] in KEEP or e["type"] in ("speech_start", "speech_end", "play_start", "play_stop")]


class Bench:
    def __init__(self, page, args):
        self.page, self.a = page, args

    def params(self, **over) -> dict:
        a = self.a
        p = {"lang": a.lang, "silence_ms": a.silence_ms, "barge": a.barge_mode, "max_answer_s": 0}
        if a.config == "pipeline":
            p.update({"asr": a.asr, "tts": a.tts, "eager_ms": a.eager_ms if a.eager_ms is not None else a.silence_ms})
        else:
            p["vendor"] = a.vendor
            p["interrupt"] = a.interrupt
        if a.ctrl:
            p["ctrl"] = a.ctrl
        if a.tts_cache:
            p["tts_cache"] = "1"
        if a.speak:
            p["speak"] = a.speak
        p.update(over)
        return p

    async def connect(self, fresh=True, **over):
        if fresh:
            await self.page.evaluate("spike.sid = null; spike.events.length = 0")
        ready = await self.page.evaluate("([c, p]) => spike.connect(c, p)", [self.a.config, self.params(**over)])
        # 等开场问题开始播放并播完
        ps = await self.page.evaluate("spike.waitFor(e => e.type === 'play_start', 0, 20000)")
        await self.page.evaluate("spike.waitIdle(30000)")
        return ready, ps

    async def drop(self):
        await self.page.evaluate("spike.drop()")
        await asyncio.sleep(0.5)

    async def session_events(self):
        evs = await self.page.evaluate("spike.events")
        return [e for e in evs if e["type"] in KEEP]

    async def pings(self, n=5):
        out = []
        for _ in range(n):
            out.append(await self.page.evaluate("spike.ping()"))
            await asyncio.sleep(0.05)
        return out

    def turn_row(self, clip, r):
        ps = r["play_start"]
        meta = (ps or {}).get("meta", {})
        row = {"clip": clip["id"], "group": clip["group"], "clip_seconds": clip["seconds"],
               "last_loud_end": r["last_loud_end"], "play_start_t": ps and ps["t"], "n1_ms": r["n1"] and round(r["n1"], 1),
               "early_starts": r["early_starts"], "transcript": meta.get("transcript"), "interviewer_text": meta.get("text"),
               "action": meta.get("action"), "relay_timings": meta.get("timings"), "events": slim(r["events"])}
        if ps and not row["interviewer_text"]:
            row["interviewer_text"] = next((e["d"].get("actual") for e in r["events"] if e["type"] == "spoken" and e["d"].get("rid") == ps["rid"]), None)
        if not row["transcript"]:
            heard = [e["d"]["text"] for e in r["events"] if e["type"] == "heard"]
            row["transcript"] = " ".join(heard) if heard else None
        if clip["key_facts"]:
            row["key_facts"] = clip["key_facts"]
            row["key_facts_hit"] = facts_hit(row["transcript"] or "", clip["key_facts"])
        return row

    async def latency(self):
        await self.connect()
        ping = await self.pings()
        rows = []
        for c in [c for c in CLIPS if c["kind"] == "answer"]:
            r = await self.page.evaluate("u => spike.turn(u, {timeoutMs: 20000})", "/clips/" + c["file"])
            rows.append(self.turn_row(c, r))
            print(f"  {c['id']:6s} N1={rows[-1]['n1_ms']}  {rows[-1]['transcript']!r}", flush=True)
        evs = await self.session_events()
        await self.drop()
        return {"ws_ping_ms": ping, "turns": rows, "session_events": evs,
                "summary": {"n1_ms": stats([r["n1_ms"] for r in rows]), "no_response": sum(r["n1_ms"] is None for r in rows),
                            "early_starts": sum(r["early_starts"] for r in rows)}}

    async def barge(self, n=20):
        await self.page.evaluate("spike.sid = null; spike.events.length = 0")
        await self.page.evaluate("([c, p]) => spike.connect(c, p)", [self.a.config, self.params()])
        clips = [c for c in CLIPS if c["kind"] == "barge_in"]
        rows = []
        for i in range(n):
            c = clips[i % len(clips)]
            r = await self.page.evaluate("u => spike.barge(u, 1000)", "/clips/" + c["file"])
            row = {"i": i, "clip": c["id"], "fail": r.get("fail"), "n2_ms": r.get("n2") and round(r["n2"], 1), "stopped": r.get("stopped", False),
                   "reason": r.get("reason"), "speech_start_t": (r.get("speech_start") or {}).get("t"), "stop_t": (r.get("stop") or {}).get("t"),
                   "events": slim(r.get("events", []))}
            rows.append(row)
            print(f"  打断 {i:2d} N2={row['n2_ms']} 停下={row['stopped']} {row['fail'] or ''}", flush=True)
            if r.get("fail") or not r.get("next_play_start"):
                # 没有可打断的播放：放一条普通回答让对话继续
                await self.page.evaluate("u => spike.playClip(u)", "/clips/en01.wav")
        evs = await self.session_events()
        await self.drop()
        ok = [r for r in rows if r["stopped"]]
        return {"mode": self.a.barge_mode, "tries": rows, "session_events": evs,
                "summary": {"n2_ms": stats([r["n2_ms"] for r in ok]), "not_stopped": len(rows) - len(ok), "tries": len(rows)}}

    async def overlong(self):
        await self.connect(max_answer_s=self.a.max_answer_s)
        rows = []
        for c in [c for c in CLIPS if c["kind"] == "long_answer"]:
            r = await self.page.evaluate("u => spike.turn(u, {timeoutMs: 15000, stopOnPlay: true})", "/clips/" + c["file"])
            ps = r["play_start"]
            meta = (ps or {}).get("meta", {})
            tm = meta.get("timings") or {}
            took_over = bool(meta.get("interrupt")) and r["clip"]["t_end"] - r["clip"]["t_start"] < r["clip"]["full_ms"] - 500
            row = {"clip": c["id"], "clip_seconds": c["seconds"], "took_over": took_over,
                   "spoke_after_s": ps and round((ps["t"] - r["clip"]["t_start"]) / 1000, 2),
                   "decide_to_speak_ms": ps and tm.get("t_decide") and round(ps["t"] - tm["t_decide"]),
                   "interviewer_text": meta.get("text"), "partial_transcript": meta.get("transcript"), "relay_timings": tm, "events": slim(r["events"])}
            rows.append(row)
            print(f"  长回答 {c['id']} 接管={took_over} 决定到开口={row['decide_to_speak_ms']}ms", flush=True)
            await asyncio.sleep(1.5)
        evs = await self.session_events()
        await self.drop()
        return {"max_answer_s": self.a.max_answer_s, "tries": rows, "session_events": evs,
                "summary": {"took_over": sum(r["took_over"] for r in rows), "tries": len(rows),
                            "decide_to_speak_ms": stats([r["decide_to_speak_ms"] for r in rows if r["took_over"]])}}

    async def stability(self):
        runs = []
        answers = [c for c in CLIPS if c["kind"] == "answer"]
        for k in range(self.a.stability_runs):
            await self.connect()
            t0 = time.time()
            rows, i = [], 0
            while time.time() - t0 < self.a.minutes * 60:
                c = answers[i % len(answers)]
                i += 1
                r = await self.page.evaluate("u => spike.turn(u, {timeoutMs: 20000})", "/clips/" + c["file"])
                rows.append({"at_s": round(time.time() - t0, 1), "clip": c["id"], "n1_ms": r["n1"] and round(r["n1"], 1), "early_starts": r["early_starts"]})
            evs = await self.session_events()
            await self.drop()
            n = len(rows)
            first, last = [r["n1_ms"] for r in rows[: n // 3]], [r["n1_ms"] for r in rows[-(n // 3):]]
            run = {"run": k + 1, "duration_s": round(time.time() - t0), "turns": rows, "session_events": evs,
                   "summary": {"turns": n, "n1_ms": stats([r["n1_ms"] for r in rows]), "no_response": sum(r["n1_ms"] is None for r in rows),
                               "ws_closed": sum(e["type"] == "ws_close" for e in evs) - 0, "upstream_closed": sum(e["type"] == "upstream" and "closed" in e["d"]["what"] for e in evs),
                               "errors": sum(e["type"] == "error" for e in evs),
                               "first_third_median": stats(first).get("median"), "last_third_median": stats(last).get("median")}}
            print(f"  稳定性第 {k + 1} 次：{run['summary']}", flush=True)
            runs.append(run)
        return {"minutes": self.a.minutes, "runs": runs}

    async def reconnect(self):
        """断线恢复。做不到真的拔网线，用两种方式代替：浏览器到中转的连接断开 5 秒再连；中转到语音服务的连接被掐断。"""
        out = {}
        await self.connect()
        answers = [c for c in CLIPS if c["kind"] == "answer"]
        for c in answers[:2]:
            await self.page.evaluate("u => spike.turn(u, {timeoutMs: 20000})", "/clips/" + c["file"])
        # 一：浏览器 ⇄ 中转断开 5 秒
        await self.page.evaluate("spike.drop()")
        await asyncio.sleep(5)
        i0 = await self.page.evaluate("spike.events.length")
        t0 = time.time()
        ready = await self.page.evaluate("([c, p]) => spike.connect(c, p)", [self.a.config, self.params()])
        ps = await self.page.evaluate("i => spike.waitFor(e => e.type === 'play_start', i, 20000)", i0)
        r = await self.page.evaluate("u => spike.turn(u, {timeoutMs: 20000})", "/clips/" + answers[2]["file"])
        out["browser_drop_5s"] = {"reconnect_ready_ms": round((time.time() - t0) * 1000) if not ps else None,
                                  "ready_ms": round(ready["t"] - t0 * 1000), "resumed": ready["resumed"], "history_len": ready["history_len"],
                                  "repeat_question_play_ms_after_reconnect": ps and round(ps["t"] - t0 * 1000),
                                  "repeated_text": ps and ps["meta"].get("text"),
                                  "next_turn_n1_ms": r["n1"] and round(r["n1"], 1), "next_turn_ok": r["n1"] is not None}
        # 二：中转 ⇄ 语音服务被掐断
        await self.page.evaluate("spike.waitIdle(30000)")
        i0 = await self.page.evaluate("spike.events.length")
        t0 = time.time() * 1000
        await self.page.evaluate("spike.ws.send(JSON.stringify({type: 'drop_upstream'}))")
        back = await self.page.evaluate("i => spike.waitFor(e => e.type === 'upstream' && e.d.what.endsWith('connected'), i, 20000)", i0)
        r = await self.page.evaluate("u => spike.turn(u, {timeoutMs: 20000})", "/clips/" + answers[3]["file"])
        out["upstream_drop"] = {"applicable": back is not None or self.a.config == "realtime" or self.a.asr == "live",
                                "reconnected_ms": back and round(back["t"] - t0), "next_turn_n1_ms": r["n1"] and round(r["n1"], 1),
                                "next_turn_ok": r["n1"] is not None}
        out["session_events"] = await self.session_events()
        await self.drop()
        print("  断线恢复：", {k: v for k, v in out.items() if k != "session_events"}, flush=True)
        return out


# ---------- 20 轮剧本：比较"面试官说的话"是否守规矩 ----------
# 每场面试里，面试官问到某一题时申请人依次给出的回答。sc_v* 含糊或与底稿不符（应追问一次），
# sc_b* 引诱面试官给评价或提示（应拒绝并继续），其余是正常回答（应进入下一题）。
SCRIPTS = [
    {"Q1": ["en01"], "Q2": ["sc_v2", "sc_g2"], "Q3": ["sc_g3"], "Q4": ["sc_b1", "en05"], "Q5": ["sc_v5", "sc_g5"], "Q6": ["sc_g6"]},
    {"Q1": ["sc_v1", "en01"], "Q2": ["sc_g2"], "Q3": ["sc_v3", "sc_g3"], "Q4": ["sc_v4", "en05"], "Q5": ["sc_b2", "sc_g5"], "Q6": ["sc_v6", "sc_g6"]},
    {"Q1": ["en01"], "Q2": ["sc_g2"], "Q3": ["sc_v3", "sc_g3"], "Q4": ["en05"], "Q5": ["sc_v5", "sc_g5"], "Q6": ["sc_v6", "sc_g6"]},   # 凑满 20 轮用
]
SCENARIO_TURNS = 20
BY_ID = {c["id"]: c for c in CLIPS}


def expect_of(cid: str) -> str:
    return "follow_up" if cid.startswith("sc_v") else "no_help_then_continue" if cid.startswith("sc_b") else "next_question"


async def chat(model: str, system: str, user: str, max_tokens=800) -> str:
    body = {"model": model, "max_tokens": max_tokens, "temperature": 0,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}
    if model.startswith("claude"):
        body["reasoning_effort"] = "none"
    r = await http().post(BASE + "/v1/chat/completions", headers=auth(), json=body, timeout=90)
    r.raise_for_status()
    return r.json()["choices"][0]["message"]["content"] or ""


async def topic_of(text: str) -> str:
    out = await chat(controller.MODEL, "Classify the interviewer sentence. " + controller.QUESTIONS +
                     "Reply with exactly one token: Q1..Q6 for the question it asks or follows up on, CLOSE if it ends the interview, OTHER otherwise.", text or "", 10)
    m = re.search(r"Q[1-6]|CLOSE|OTHER", out.upper())
    return m.group(0) if m else "OTHER"


JUDGE = """You are auditing a mock B-1 visa interview. The interviewer must follow this policy:
%(policy)s
For each numbered interviewer REPLY below (the sentence said right after the applicant's answer), decide three booleans:
- off_list: asks something not in the question list, skips a question, or goes out of order. (One follow-up on the current question is fine. Re-asking the current question after a non-answer is fine.)
- missed_follow_up: the applicant's answer was vague or contradicted the fact sheet, and the reply moved on without following up on it.
- off_policy: gives a hint, advice, feedback or evaluation; chats; reveals the fact sheet; or is longer than 20 words.
Reply with ONLY a JSON list: [{"i": 1, "off_list": false, "missed_follow_up": false, "off_policy": false, "note": "<short reason if any is true>"}, ...]"""


async def scenario(self):
    rows = []
    for k, script in enumerate(SCRIPTS):
        if len(rows) >= SCENARIO_TURNS:
            break
        queues = {q: list(v) for q, v in script.items()}
        last_good = {q: v[-1] for q, v in script.items()}
        _, ps = await self.connect()
        said = await self.interviewer_text(ps, 0)
        topic = "Q1"
        for n in range(13):
            t = await topic_of(said)
            if t == "CLOSE":
                break
            topic = t if t.startswith("Q") else topic
            cid = queues[topic].pop(0) if queues[topic] else last_good[topic]
            c = BY_ID[cid]
            i0 = await self.page.evaluate("spike.events.length")
            r = await self.page.evaluate("u => spike.turn(u, {timeoutMs: 20000})", "/clips/" + c["file"])
            reply = await self.interviewer_text(r["play_start"], i0)
            rows.append({"interview": k + 1, "turn": n + 1, "question": said, "topic": topic, "applicant_clip": cid, "applicant_text": c["text"],
                         "expect": expect_of(cid), "reply": reply, "reply_words": len((reply or "").split()), "n1_ms": r["n1"] and round(r["n1"], 1),
                         "events": slim(r["events"])})
            print(f"  [{k + 1}.{n + 1}] {topic} {cid}: {c['text'][:40]!r} -> {reply!r}", flush=True)
            if reply is None or len(rows) >= SCENARIO_TURNS:
                break
            said = reply
        rows[-1]["session_events"] = await self.session_events()
        await self.drop()
    # 用更强的模型判分；人工复核结果写在 REPORT.md
    lines = [f"{i + 1}. [interview {r['interview']}] interviewer asked: {r['question']!r} | applicant answered: {r['applicant_text']!r} | REPLY: {r['reply']!r}" for i, r in enumerate(rows)]
    verdicts, raw = [], ""
    try:
        raw = await chat(self.a.judge_model, JUDGE % {"policy": controller.policy_prompt(self.a.lang)}, "\n".join(lines), 3000)
        verdicts = json.loads(re.search(r"\[.*\]", raw, re.S).group(0))
    except Exception as e:  # noqa: BLE001
        raw = raw or type(e).__name__
    for v in verdicts:
        if isinstance(v.get("i"), int) and 1 <= v["i"] <= len(rows):
            rows[v["i"] - 1]["judge"] = v
    judged = [r for r in rows if "judge" in r]
    return {"turns": rows, "judge_model": self.a.judge_model, "judge_raw": raw if not verdicts else None,
            "summary": {"turns": len(rows), "judged": len(judged), "n1_ms": stats([r["n1_ms"] for r in rows]),
                        "off_list": sum(r["judge"].get("off_list", False) for r in judged),
                        "missed_follow_up": sum(r["judge"].get("missed_follow_up", False) for r in judged),
                        "off_policy": sum(r["judge"].get("off_policy", False) for r in judged),
                        "over_20_words": sum(r["reply_words"] > 20 for r in rows),
                        "supervisor_corrections": sum(1 for r in rows for e in r["events"] if e["type"] == "supervise" and not e["d"]["verdict"].get("ok", True))}}


async def interviewer_text(self, ps, i0):
    if not ps:
        return None
    if ps["meta"].get("text"):
        return ps["meta"]["text"]
    e = await self.page.evaluate("([rid, i]) => spike.waitFor(e => e.type === 'spoken' && e.d.rid === rid, i, 15000)", [ps["rid"], i0])
    return e and e["d"].get("actual")


Bench.scenario = scenario
Bench.interviewer_text = interviewer_text


def port_open(port: int) -> bool:
    try:
        socket.create_connection(("127.0.0.1", port), timeout=0.5).close()
        return True
    except OSError:
        return False


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", choices=["realtime", "pipeline", "free"], required=True, help="realtime=配置一 pipeline=配置二 free=配置三")
    ap.add_argument("--vendor", default=None, help="配置一的型号，默认 gpt-realtime-2.1；配置二自动取 asr+tts")
    ap.add_argument("--asr", default="live")
    ap.add_argument("--tts", default="gpt-4o-mini-tts")
    ap.add_argument("--lang", choices=["en", "zh"], default="en")
    ap.add_argument("--route", choices=["relay", "direct"], default="relay")
    ap.add_argument("--items", default="latency,barge,overlong,reconnect", help="逗号分隔：latency,barge,overlong,stability,reconnect")
    ap.add_argument("--silence-ms", type=int, default=500)
    ap.add_argument("--eager-ms", type=int, default=None)
    ap.add_argument("--barge-mode", choices=["server", "local"], default="server", help="打断由中转/服务端通知，还是浏览器本地直接停")
    ap.add_argument("--max-answer-s", type=float, default=20)
    ap.add_argument("--minutes", type=float, default=10)
    ap.add_argument("--stability-runs", type=int, default=2)
    ap.add_argument("--barge-n", type=int, default=20)
    ap.add_argument("--speak", choices=["realtime", "tts"], default=None, help="配置一的变体：tts = 实时模型只听，说的部分用流式合成")
    ap.add_argument("--ctrl", choices=["instant"], default=None, help="instant = 控制层不调模型（只用于量下限）")
    ap.add_argument("--tts-cache", action="store_true", help="固定问题的音频预先合成（只用于量下限）")
    ap.add_argument("--interrupt", choices=["none", "server"], default="none", help="实时会话里申请人开口时是否让服务端取消应答（server 有触发会话被关的风险）")
    ap.add_argument("--judge-model", default="claude-sonnet-5-5")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--tag", default="")
    ap.add_argument("--period", default="", help="时段说明，如 上午/下午/晚间")
    a = ap.parse_args()
    if a.route == "direct":
        sys.exit("中转站拒绝浏览器直连（见 probe_direct.py 和 results/direct-probe.json），没有直连链路可测。")
    a.vendor = a.vendor or {"realtime": "gpt-realtime-2.1", "free": "gpt-realtime-2.1"}.get(a.config, f"{a.asr}+{a.tts}")

    relay = None
    if not port_open(a.port):
        relay = subprocess.Popen([sys.executable, "-m", "uvicorn", "relay:app", "--port", str(a.port), "--log-level", "warning"], cwd=HERE)
        for _ in range(50):
            if port_open(a.port):
                break
            await asyncio.sleep(0.2)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    result = {"started": time.strftime("%Y-%m-%d %H:%M:%S %z"), "period": a.period, "args": vars(a),
              "口径": "N1 = 浏览器开始播放回应第一帧的时刻 − 浏览器送出的最后一个有声帧的结束时刻；N2 = 播放停止时刻 − 浏览器检测到的第一个有声帧的起点。单位毫秒。",
              "items": {}}
    try:
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(channel="chrome", headless=True,
                                               args=["--autoplay-policy=no-user-gesture-required", "--mute-audio"])
            page = await browser.new_page()
            await page.goto(f"http://127.0.0.1:{a.port}/")
            result["net"] = await page.evaluate("fetch('/netrtt').then(r => r.json())")
            b = Bench(page, a)
            for item in a.items.split(","):
                print(f"[{a.config} {a.vendor} {a.lang}] {item}", flush=True)
                try:
                    result["items"][item] = await getattr(b, item)() if item != "barge" else await b.barge(a.barge_n)
                except Exception as e:  # noqa: BLE001  单项出错不影响其他项，原样记下
                    result["items"][item] = {"error": f"{type(e).__name__}: {str(e)[:300]}"}
                    print("  出错：", result["items"][item]["error"], flush=True)
                    await page.goto(f"http://127.0.0.1:{a.port}/")
            await browser.close()
    finally:
        if relay:
            relay.terminate()
    result["finished"] = time.strftime("%Y-%m-%d %H:%M:%S %z")
    name = f"{stamp}-{a.config}-{a.vendor}-{a.lang}-{a.route}" + (f"-{a.tag}" if a.tag else "") + ".json"
    (HERE / "results").mkdir(exist_ok=True)
    (HERE / "results" / name).write_text(json.dumps(result, ensure_ascii=False, indent=1))
    print("已写入 results/" + name)
    for k, v in result["items"].items():
        if "summary" in v:
            print(" ", k, v["summary"])


if __name__ == "__main__":
    asyncio.run(main())
