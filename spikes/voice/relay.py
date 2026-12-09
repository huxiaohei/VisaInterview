"""中转服务：浏览器 ⇄ 本机中转 ⇄ aihubmix。代表将来的"浏览器 → 内网后端 → 海外服务"。

启动：uv run uvicorn relay:app --port 8765
端点：
  /ws/realtime?vendor=gpt-realtime-2.1&lang=en|zh[&silence_ms=..&max_answer_s=..&sid=..]
  /ws/pipeline?asr=live|whisper-large-v3|whisper-1&tts=gpt-4o-mini-tts&lang=en|zh[&silence_ms=..&eager_ms=..&max_answer_s=..&sid=..]
  /ws/free?lang=en|zh[&silence_ms=..&max_answer_s=..]      配置三：实时模型自己提问 + 旁路监督
  /netrtt    本机到中转站的网络往返时间（TCP 建连耗时）
浏览器发来：二进制 = 24kHz 16 位单声道 PCM，每帧 20 毫秒；文本 = JSON 控制消息。
"""
import asyncio
import json
import pathlib
import socket
import statistics
import time
import uuid
from urllib.parse import urlparse

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.staticfiles import StaticFiles

from common import BASE, now_ms
from pipeline_adapter import PipelineSession
from realtime_adapter import RealtimeSession

HERE = pathlib.Path(__file__).parent
app = FastAPI()
SESS: dict[str, dict] = {}     # sid -> {"history": [...]}，断线后凭 sid 接着来


@app.get("/netrtt")
async def netrtt():
    host = urlparse(BASE).hostname

    def probe():
        ms = []
        for _ in range(5):
            t = time.time()
            s = socket.create_connection((host, 443), timeout=5)
            ms.append((time.time() - t) * 1000)
            s.close()
        return ms
    ms = await asyncio.to_thread(probe)
    return {"host": host, "tcp_connect_ms": [round(x, 1) for x in ms], "median_ms": round(statistics.median(ms), 1)}


@app.websocket("/ws/{config}")
async def ws_endpoint(ws: WebSocket, config: str):
    p = dict(ws.query_params)
    await ws.accept()
    sid = p.get("sid") or uuid.uuid4().hex[:12]
    state = SESS.setdefault(sid, {"history": []})
    resumed = bool(state["history"])
    lock = asyncio.Lock()

    async def out(x):
        try:
            async with lock:
                if isinstance(x, (bytes, bytearray)):
                    await ws.send_bytes(bytes(x))
                else:
                    await ws.send_text(json.dumps(x, ensure_ascii=False))
        except Exception:  # noqa: BLE001  浏览器已断开
            pass

    if config == "free":            # 配置三：与配置一共用同一个适配器，模式不同
        p["mode"] = "free"
    sess = (RealtimeSession if config in ("realtime", "free") else PipelineSession)(out, p, state)
    try:
        await sess.start(resumed)
        await out({"type": "ready", "sid": sid, "resumed": resumed, "history_len": len(state["history"]), "t": now_ms()})
        while True:
            m = await ws.receive()
            if m["type"] == "websocket.disconnect":
                break
            if m.get("bytes") is not None:
                await sess.on_audio(m["bytes"])
            elif m.get("text"):
                d = json.loads(m["text"])
                if d.get("type") == "ping":
                    await out({"type": "pong", "id": d.get("id"), "t": now_ms()})
                else:
                    await sess.on_msg(d)
    except WebSocketDisconnect:
        pass
    except Exception as e:  # noqa: BLE001
        await out({"type": "error", "where": "relay", "detail": type(e).__name__})
    finally:
        await sess.close()


app.mount("/clips", StaticFiles(directory=HERE / "clips"), name="clips")
app.mount("/", StaticFiles(directory=HERE / "web", html=True), name="web")
