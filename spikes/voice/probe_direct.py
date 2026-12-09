"""验证浏览器能否直连中转站的实时接口，以及实时对话会话当前是否可用。

浏览器发起的 WebSocket 一定带 Origin 头，而且不能自定义 Authorization 头。这里用同一把密钥，
分别带和不带 Origin 头去连，看网关怎么答。每次运行把结果追加到 results/direct-probe.json。
用法：uv run python probe_direct.py
"""
import asyncio
import json
import pathlib
import time

import websockets

from common import WS_BASE, auth, describe

F = pathlib.Path(__file__).parent / "results" / "direct-probe.json"


async def main():
    out = {"time": time.strftime("%Y-%m-%d %H:%M:%S"), "tries": []}
    for name, q, extra in [
        ("流式识别，不带 Origin", "intent=transcription&model=gpt-live-transcribe", {}),
        ("流式识别，带 Origin（模拟浏览器）", "intent=transcription&model=gpt-live-transcribe", {"Origin": "http://localhost:8765"}),
        ("实时对话，不带 Origin", "model=gpt-realtime-2.1", {}),
        ("实时对话，带 Origin（模拟浏览器）", "model=gpt-realtime-2.1", {"Origin": "http://localhost:8765"}),
    ]:
        try:
            ws = await websockets.connect(WS_BASE + "/v1/realtime?" + q, additional_headers={**auth(), **extra}, open_timeout=20)
            m = json.loads(await ws.recv())
            await ws.close()
            r = {"case": name, "ok": True, "first_event": m["type"]}
        except Exception as e:  # noqa: BLE001
            r = {"case": name, "ok": False, "error": describe(e)}
        out["tries"].append(r)
        print(r)
    data = json.loads(F.read_text()) if F.exists() else {"说明": __doc__, "runs": []}
    data["runs"].append(out)
    F.write_text(json.dumps(data, ensure_ascii=False, indent=1))


asyncio.run(main())
