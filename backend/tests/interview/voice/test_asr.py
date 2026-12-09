"""流式识别客户端：对着本机的假服务测协议、部分文字、超时和断线重连。"""

import asyncio
import json

import pytest
import websockets

from app.interview.voice.asr import RelayTranscriber
from tests.interview.voice.helpers import loud


class FakeAsrServer:
    """最小的假实时转写服务。append 累计、commit 后回 committed + completed。"""

    def __init__(self):
        self.connections = 0
        self.conns = []
        self.updates = []
        self.frames = 0
        self.items = 0
        self.answer = True  # False：收到 commit 不回 completed（测超时）
        self.transcripts = ["三月十四日出发。", "四月四日回国。"]

    async def handler(self, ws):
        self.connections += 1
        self.conns.append(ws)
        assert ws.request.headers["Authorization"] == "Bearer test-key"
        assert "intent=transcription" in ws.request.path and "model=fake-asr" in ws.request.path
        await ws.send(json.dumps({"type": "session.created"}))
        buffered = 0
        async for raw in ws:
            m = json.loads(raw)
            if m["type"] == "session.update":
                self.updates.append(m)
            elif m["type"] == "input_audio_buffer.append":
                self.frames += 1
                buffered += 1
                if buffered == 5:  # 攒了 5 帧就出一点部分文字
                    await self._send(ws, "delta", f"item_{self.items}", delta="三月")
            elif m["type"] == "input_audio_buffer.clear":
                buffered = 0
                self.items += 1
                await ws.send(json.dumps({"type": "input_audio_buffer.cleared"}))
            elif m["type"] == "input_audio_buffer.commit":
                if buffered == 0:
                    await ws.send(
                        json.dumps(
                            {"type": "error", "error": {"code": "input_audio_buffer_commit_empty"}}
                        )
                    )
                    continue
                item = f"item_{self.items}"
                text = self.transcripts[self.items % len(self.transcripts)]
                self.items += 1
                buffered = 0
                await ws.send(json.dumps({"type": "input_audio_buffer.committed", "item_id": item}))
                if self.answer:
                    await self._send(
                        ws,
                        "completed",
                        item,
                        transcript=text,
                        usage={"type": "duration", "seconds": 2},
                    )

    async def _send(self, ws, kind, item, **kw):
        name = f"conversation.item.input_audio_transcription.{kind}"
        await ws.send(json.dumps({"type": name, "item_id": item, **kw}))


@pytest.fixture
async def server():
    fake = FakeAsrServer()
    async with websockets.serve(fake.handler, "127.0.0.1", 0) as srv:
        fake.url = f"ws://127.0.0.1:{srv.sockets[0].getsockname()[1]}"
        yield fake


@pytest.fixture
async def asr(server):
    t = RelayTranscriber(
        base_url=server.url.replace("ws://", "http://"),
        headers={"Authorization": "Bearer test-key"},
        model="fake-asr",
        timeout=0.5,
    )
    await t.start()
    yield t
    await t.close()


async def feed(t, n):
    for f in loud(n):
        await t.append(f)


async def test_commit_returns_transcript_and_counts_usage(server, asr):
    await feed(asr, 10)
    assert await asr.commit() == "三月十四日出发。"
    await feed(asr, 10)
    assert await asr.commit() == "四月四日回国。"
    # 关掉了服务端的说完判定，告诉了它音频格式和识别型号
    audio = server.updates[0]["session"]["audio"]["input"]
    assert audio["turn_detection"] is None and audio["format"]["rate"] == 24000
    assert audio["transcription"]["model"] == "fake-asr"
    assert asr.usage == {
        "model": "fake-asr",
        "requests": 2,
        "seconds_sent": 0.4,
        "seconds_billed": 4,
        "reconnects": 0,
    }


async def test_partial_text_comes_from_deltas(server, asr):
    assert asr.partial() == ""
    await feed(asr, 6)
    await asyncio.sleep(0.05)
    assert asr.partial() == "三月"
    await asr.commit()
    assert asr.partial() == ""  # 提交之后是新的一段


async def test_commit_with_almost_no_audio_returns_empty_without_asking(server, asr):
    await feed(asr, 2)  # 40 毫秒，不够服务端要求的 100 毫秒
    assert await asr.commit() == ""
    await asyncio.sleep(0.05)
    assert server.items == 1  # 没有提交，只是清掉了缓冲


async def test_commit_timeout_falls_back_to_partial_text(server, asr):
    server.answer = False
    await feed(asr, 10)
    await asyncio.sleep(0.05)
    assert await asr.commit() == "三月"


async def test_discard_drops_the_buffer(server, asr):
    await feed(asr, 6)
    await asyncio.sleep(0.05)
    await asr.discard()
    assert asr.partial() == ""
    await feed(asr, 10)
    assert await asr.commit() == "四月四日回国。"  # 假服务的第二段


async def test_reconnects_when_the_upstream_drops(server, asr):
    await feed(asr, 10)
    assert await asr.commit() == "三月十四日出发。"
    await server.conns[0].close()
    for _ in range(100):
        if server.connections == 2 and asr.connected:
            break
        await asyncio.sleep(0.02)
    assert server.connections == 2 and asr.usage["reconnects"] == 1
    await feed(asr, 10)
    assert await asr.commit() == "四月四日回国。"


async def test_pending_commit_resolves_when_connection_drops(server, asr):
    server.answer = False
    await feed(asr, 10)
    task = asyncio.create_task(asr.commit())
    await asyncio.sleep(0.05)
    await server.conns[0].close()
    assert await task == "三月"  # 不等到超时：连接一断就用已有的部分文字


async def test_start_fails_cleanly_when_service_is_down():
    t = RelayTranscriber(base_url="http://127.0.0.1:9", headers={}, model="fake-asr", timeout=0.5)
    with pytest.raises(ConnectionError):
        await t.start()
    await t.close()
