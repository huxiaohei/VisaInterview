"""把 results/ 里的原始记录汇总成表（REPORT.md 里的数字都出自这里）。

用法：uv run python summarize.py            打印汇总，并写 results/summary.json
费用按 2026-12-07 中转站模型页的挂牌价估算（美元），见 PRICES。
"""
import glob
import json
import pathlib
import statistics

HERE = pathlib.Path(__file__).parent
PRICES = {  # 美元 / 百万 token，除非另注
    "gpt-realtime-2.1": {"text_in": 4, "cached_in": 0.4, "text_out": 24, "audio_in": 32, "audio_out": 64},
    "gpt-live-transcribe": {"per_min": 0.017},
    "whisper-large-v3": {"per_hour": 0.111},
    "gpt-4o-mini-tts": {"in": 0.6, "out": 12},
    "gemini-3.5-flash-lite": {"in": 0.3, "out": 2.5},
}


def med(xs):
    xs = [x for x in xs if x is not None]
    return round(statistics.median(xs)) if xs else None


def cost(events: list[dict]) -> dict:
    """按 usage 事件估算费用。实时模型的"缓存的音频输入"没有挂牌价：hi 按音频输入全价算，lo 按缓存输入价算。"""
    c = {"realtime_hi": 0.0, "realtime_lo": 0.0, "asr": 0.0, "tts": 0.0, "ctrl": 0.0}
    for e in events:
        if e["type"] != "usage":
            continue
        d, u = e["d"], e["d"].get("usage") or {}
        k, m = d.get("kind"), d.get("model")
        if k == "realtime":
            p = PRICES["gpt-realtime-2.1"]
            i, o = u.get("input_token_details") or {}, u.get("output_token_details") or {}
            cd = i.get("cached_tokens_details") or {}
            c_text, c_audio = cd.get("text_tokens", 0), cd.get("audio_tokens", 0)
            text_in, audio_in = i.get("text_tokens", 0) - c_text, i.get("audio_tokens", 0) - c_audio
            base = (text_in * p["text_in"] + c_text * p["cached_in"] + audio_in * p["audio_in"] +
                    o.get("text_tokens", 0) * p["text_out"] + o.get("audio_tokens", 0) * p["audio_out"]) / 1e6
            c["realtime_hi"] += base + c_audio * p["audio_in"] / 1e6
            c["realtime_lo"] += base + c_audio * p["cached_in"] / 1e6
        elif k == "asr":
            secs = u.get("seconds", 0)
            c["asr"] += secs / 60 * PRICES["gpt-live-transcribe"]["per_min"] if m == "gpt-live-transcribe" else secs / 3600 * PRICES["whisper-large-v3"]["per_hour"]
        elif k == "tts":
            c["tts"] += (u.get("input_tokens", 0) * PRICES["gpt-4o-mini-tts"]["in"] + u.get("output_tokens", 0) * PRICES["gpt-4o-mini-tts"]["out"]) / 1e6
        elif k in ("ctrl", "supervise") and u:
            p = PRICES["gemini-3.5-flash-lite"]
            c["ctrl"] += (u.get("prompt_tokens", 0) * p["in"] + u.get("completion_tokens", 0) * p["out"]) / 1e6
    c["total_hi"] = c["realtime_hi"] + c["asr"] + c["tts"] + c["ctrl"]
    c["total_lo"] = c["realtime_lo"] + c["asr"] + c["tts"] + c["ctrl"]
    return {k: round(v, 4) for k, v in c.items()}


def breakdown(turns: list[dict], config: str) -> dict:
    """一轮延迟各段的中位数（毫秒）。浏览器和中转在同一台机器上，时刻可以直接相减。"""
    segs: dict[str, list] = {}

    def add(k, v):
        segs.setdefault(k, []).append(v)
    for r in turns:
        tm, ps, ll = r.get("relay_timings") or {}, r.get("play_start_t"), r.get("last_loud_end")
        if not ps or r.get("n1_ms") is None:
            continue
        if config == "pipeline" and "t_asr_done" in tm:
            add("1 等静音判定（含提前开工前的等待）", tm["t_start"] - ll)
            add("2 识别", tm["t_asr_done"] - tm["t_start"])
            add("3 控制层", tm["t_ctrl_done"] - tm["t_asr_done"])
            add("4 等静音满（提前开工时）", max(0, tm.get("t_gate", tm["t_ctrl_done"]) - tm["t_ctrl_done"]))
            add("5 合成首包", tm["t_tts_first"] - tm["t_tts_start"])
            add("6 中转到浏览器开始播放", ps - tm["t_sent"])
        elif config == "realtime" and "t_call" in tm:
            add("1 服务端判定说完", tm["t_vad_stop"] - ll)
            add("2 模型给出转写并调用工具", tm["t_call"] - tm["t_vad_stop"])
            add("3 控制层", tm["t_ctrl_done"] - tm["t_call"])
            add("4 开口（模型说话或合成首包）", tm["t_first_audio"] - tm["t_say_sent"])
            add("5 中转到浏览器开始播放", ps - tm["t_first_audio"])
        elif config == "free" and "t_first_audio" in tm and tm.get("t_vad_stop"):
            add("1 服务端判定说完", tm["t_vad_stop"] - ll)
            add("2 模型开口", tm["t_first_audio"] - tm["t_vad_stop"])
            add("3 中转到浏览器开始播放", ps - tm["t_first_audio"])
    return {k: med(v) for k, v in sorted(segs.items())}


def facts(turns: list[dict]) -> dict:
    g: dict[str, list] = {}
    for r in turns:
        # 按转写重新比对（早先的记录里配置三的 key_facts_hit 是在补上转写之前算的，不准）
        t = norm(r.get("transcript"))
        for hit in [any(norm(alt) in t for alt in f.split("|")) for f in r.get("key_facts") or []]:
            g.setdefault(r["group"], []).append(hit)
            g.setdefault("all", []).append(hit)
    return {k: f"{sum(v)}/{len(v)}" for k, v in g.items()}


def main():
    out = []
    for f in sorted(glob.glob(str(HERE / "results" / "2*-relay*.json"))):
        d = json.load(open(f))
        a, it = d["args"], d["items"]
        row = {"file": pathlib.Path(f).name, "period": d.get("period"), "config": a["config"], "vendor": a["vendor"], "lang": a["lang"],
               "variant": {k: a[k] for k in ("silence_ms", "eager_ms", "speak", "ctrl", "tts_cache", "barge_mode", "interrupt") if a.get(k) not in (None, False)},
               "net_tcp_ms": (d.get("net") or {}).get("median_ms")}
        evs = []
        if "latency" in it and "turns" in it["latency"]:
            L = it["latency"]
            evs += L["session_events"]
            row["latency"] = {**L["summary"], "ws_ping_ms": med(L["ws_ping_ms"]), "key_facts": facts(L["turns"]), "breakdown_ms": breakdown(L["turns"], a["config"]),
                              "upstream_closed": sum(e["type"] == "upstream" and "closed" in e["d"]["what"] for e in L["session_events"]),
                              "errors": sorted({(e["d"].get("where") or "") + ":" + str(e["d"].get("detail"))[:60] for e in L["session_events"] if e["type"] == "error"}),
                              "said_verbatim": (lambda sp: f"{sum(norm(e['d'].get('expected')) == norm(e['d'].get('actual')) for e in sp)}/{len(sp)}" if sp else None)(
                                  [e for e in L["session_events"] if e["type"] == "spoken" and e["d"].get("expected")])}
        if "barge" in it and "tries" in it["barge"]:
            evs += it["barge"]["session_events"]
            row["barge"] = {**it["barge"]["summary"], "mode": it["barge"]["mode"],
                            "upstream_closed": sum(e["type"] == "upstream" and "closed" in e["d"]["what"] for e in it["barge"]["session_events"])}
        if "overlong" in it and "tries" in it["overlong"]:
            evs += it["overlong"]["session_events"]
            row["overlong"] = it["overlong"]["summary"]
        if "reconnect" in it and "browser_drop_5s" in it["reconnect"]:
            row["reconnect"] = {k: v for k, v in it["reconnect"].items() if k != "session_events"}
        if "stability" in it and "runs" in it["stability"]:
            row["stability"] = []
            for r in it["stability"]["runs"]:
                c = cost(r["session_events"])
                row["stability"].append({**r["summary"], "duration_s": r["duration_s"], "cost": c,
                                         "cost_per_5min_usd": [round(c["total_lo"] / r["duration_s"] * 300, 3), round(c["total_hi"] / r["duration_s"] * 300, 3)]})
                evs += r["session_events"]
        if "scenario" in it and "turns" in it["scenario"]:
            row["scenario"] = it["scenario"]["summary"]
            evs += [e for r in it["scenario"]["turns"] for e in r["events"]]
        for k, v in it.items():
            if "error" in v and len(v) == 1:
                row[k] = v
        row["cost_usd"] = cost(evs)
        out.append(row)
    (HERE / "results" / "summary.json").write_text(json.dumps(out, ensure_ascii=False, indent=1))
    for r in out:
        print(json.dumps(r, ensure_ascii=False))
    print("合计费用（美元，低/高）：", round(sum(r["cost_usd"]["total_lo"] for r in out), 2), round(sum(r["cost_usd"]["total_hi"] for r in out), 2))


def norm(s):
    import re
    return re.sub(r"[^0-9a-z一-鿿]", "", (s or "").lower())


if __name__ == "__main__":
    main()
