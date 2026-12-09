"""在测试的事件循环里直接驱动应用的 WebSocket 接口（httpx 不支持 WebSocket）。"""

import asyncio
import json


class Ws:
    def __init__(self, app, path: str) -> None:
        self._in: asyncio.Queue = asyncio.Queue()
        self._out: asyncio.Queue = asyncio.Queue()
        self.close_code: int | None = None
        scope = {
            "type": "websocket",
            "asgi": {"version": "3.0"},
            "scheme": "ws",
            "path": path,
            "raw_path": path.encode(),
            "root_path": "",
            "query_string": b"",
            "headers": [],
            "subprotocols": [],
            "client": ("test", 1),
            "server": ("test", 80),
        }
        self._task = asyncio.create_task(app(scope, self._in.get, self._out.put))

    async def connect(self) -> "Ws":
        await self._in.put({"type": "websocket.connect"})
        assert (await self._next())["type"] == "websocket.accept"
        return self

    async def _next(self, timeout: float = 5.0) -> dict:
        return await asyncio.wait_for(self._out.get(), timeout)

    async def receive(self) -> dict | bytes | None:
        """下一条：JSON 消息、二进制音频，或 None（连接被后端关了）。"""
        message = await self._next()
        if message["type"] == "websocket.close":
            self.close_code = message.get("code", 1000)
            return None
        if message.get("bytes") is not None:
            return message["bytes"]
        return json.loads(message["text"])

    async def receive_json(self, kind: str) -> dict:
        """跳过别的，等到指定类型的 JSON 消息。"""
        while True:
            message = await self.receive()
            assert message is not None, f"连接关了也没等到 {kind}"
            if isinstance(message, dict) and message["type"] == kind:
                return message

    async def send_json(self, message: dict) -> None:
        await self._in.put({"type": "websocket.receive", "text": json.dumps(message)})

    async def send_bytes(self, data: bytes) -> None:
        await self._in.put({"type": "websocket.receive", "bytes": data})

    async def disconnect(self) -> None:
        """浏览器断开，等后端这边收尾完。"""
        await self._in.put({"type": "websocket.disconnect", "code": 1006})
        await asyncio.wait_for(self._task, 10)
