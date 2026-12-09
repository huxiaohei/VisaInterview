"""单独测控制层替身的耗时：20 组历史，每个候选文字模型各调一次。

用法：uv run python bench_controller.py [模型名 ...]
结果写到 results/controller.json（已有文件时把本次结果追加进 runs 列表）
"""
import asyncio
import json
import pathlib
import statistics
import sys
import time

import controller

QA = [
    ("What is the purpose of your trip to the United States?", "I'm going to attend the Pacific Game Expo in Seattle."),
    ("Where will you go and how long will you stay?", "Seattle. I will arrive on March ninth and leave on March fifteenth."),
    ("Who invited you, and what does that company do?", "I was invited by Northgate Publishing, our distribution partner."),
    ("Who is paying for this trip?", "My company, Starwave Interactive, pays for everything."),
    ("What is your position and how long have you worked there?", "I'm a senior product manager. I joined in April twenty twenty-one."),
    ("What will you do after you return to China?", "I will fly back on March sixteenth for a product launch in April."),
]
VAGUE = ["Um, just some business things.", "I think maybe two months, not sure.", "A friend of mine invited me.",
         "我还没想好谁出钱。", "我去年才入职的。", "我去旧金山开会。"]


def histories():
    hs = []
    for n in range(1, 7):   # 6 组：正常回答，长度递增
        h = []
        for q, a in QA[:n]:
            h += [{"role": "interviewer", "text": q}, {"role": "applicant", "text": a}]
        hs.append(h)
    for n in range(6):      # 6 组：最后一个回答含糊或与底稿不符
        h = []
        for q, a in QA[:n]:
            h += [{"role": "interviewer", "text": q}, {"role": "applicant", "text": a}]
        h += [{"role": "interviewer", "text": QA[n][0]}, {"role": "applicant", "text": VAGUE[n]}]
        hs.append(h)
    for n in range(4):      # 4 组：回答过长被标记
        h = [{"role": "interviewer", "text": QA[n][0]},
             {"role": "applicant", "text": controller.OVERLONG + " Well, that is a long story. Our company started working on this game about three years ago and"}]
        hs.append(h)
    hs.append([])           # 开场
    for n in (2, 4, 5):     # 3 组：中文回答
        h = []
        for q, _ in QA[:n]:
            h += [{"role": "interviewer", "text": q}, {"role": "applicant", "text": "我去西雅图参加太平洋游戏展，三月九号到十五号。"}]
        hs.append(h)
    return hs[:20]


async def main():
    models = sys.argv[1:] or ["claude-haiku-5-5", "gemini-3.5-flash-lite", "gpt-5.4-mini"]
    hs = histories()
    await controller.next_utterance([], "en", models[0])   # 预热连接，不计入
    run = {"time": time.strftime("%Y-%m-%d %H:%M:%S"), "n_histories": len(hs), "models": {}}
    for m in models:
        rows = []
        for i, h in enumerate(hs):
            controller.CALLS.clear()
            t = time.time()
            d = await controller.next_utterance(h, "zh" if i >= 17 else "en", m)
            c = controller.CALLS[-1]
            rows.append({"i": i, "history_len": len(h), "ms": round((time.time() - t) * 1000), "ok": c["ok"], "usage": c["usage"], "decision": d})
        ms = [r["ms"] for r in rows]
        run["models"][m] = {"median_ms": statistics.median(ms), "max_ms": max(ms), "min_ms": min(ms),
                            "failed": sum(not r["ok"] for r in rows), "rows": rows}
        print(m, "中位数", statistics.median(ms), "最大", max(ms), "失败", run["models"][m]["failed"])
    f = pathlib.Path(__file__).parent / "results" / "controller.json"
    data = json.loads(f.read_text()) if f.exists() else {"说明": "控制层替身单独耗时；每个 run 是一次运行", "runs": []}
    data["runs"].append(run)
    f.write_text(json.dumps(data, ensure_ascii=False, indent=1))


asyncio.run(main())
