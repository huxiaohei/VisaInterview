"""语音通道的 WebSocket 接口和它的几个 HTTP 接口：假的识别和合成，真的应用。"""

import uuid

import pytest
from sqlalchemy import select

from app.core import files
from app.interview.voice import router as voice_router
from app.interview.voice.audio import wav_seconds
from app.interview.voice.config import VoiceNotConfigured
from app.interview.voice.models import InterviewVoice
from app.interview.voice.router import REPLACED, summarize_latency
from app.main import create_app
from tests.interview.helpers import add_fact_sheet, new_session
from tests.interview.voice.fakes import FakeSynthesizer, FakeTranscriber
from tests.interview.voice.helpers import loud, quiet
from tests.interview.voice.ws import Ws


@pytest.fixture
def fakes(monkeypatch):
    made = {"asr": [], "tts": []}

    def transcriber(settings):
        made["asr"].append(FakeTranscriber())
        return made["asr"][-1]

    def synthesizer(settings):
        made["tts"].append(FakeSynthesizer())
        return made["tts"][-1]

    monkeypatch.setattr(voice_router, "make_transcriber", transcriber)
    monkeypatch.setattr(voice_router, "make_synthesizer", synthesizer)
    return made


@pytest.fixture
async def session(db, make_case, fake_provider):
    case = await make_case(applicant_name="赵一宁")
    await add_fact_sheet(db, case)
    return await new_session(db, case, started=False)


@pytest.fixture
def app():
    return create_app()


def path(session_id) -> str:
    return f"/api/interview/sessions/{session_id}/voice"


async def hum(ws: Ws) -> None:
    """麦克风送来半秒没人说话的声音（录音的时间轴跟着麦克风走）。"""
    for frame in quiet(25):
        await ws.send_bytes(frame)
    await ws.send_json({"type": "ping", "id": 0})
    await ws.receive_json("pong")


async def voice_row(db, session_id) -> InterviewVoice | None:
    db.expire_all()
    stmt = select(InterviewVoice).where(InterviewVoice.session_id == session_id)
    return (await db.scalars(stmt)).first()


async def test_connect_hear_the_first_question_then_disconnect_saves(db, app, fakes, session):
    ws = await Ws(app, path(session.id)).connect()
    ready = await ws.receive_json("ready")
    assert ready["mode"] == "simulation" and ready["resumed"] is False
    assert ready["vad"]["loud_rms"] > 0
    start = await ws.receive_json("audio_start")
    assert start["text"]  # 面试官的话当字幕发给页面
    assert isinstance(await ws.receive(), bytes)
    await ws.receive_json("audio_end")
    for frame in loud(10) + quiet(10):
        await ws.send_bytes(frame)
    await ws.send_bytes(b"\x00" * 100)  # 长度不对的帧直接丢掉
    await ws.send_json({"type": "ping", "id": 7})
    assert (await ws.receive_json("pong"))["id"] == 7

    await ws.disconnect()

    row = await voice_row(db, session.id)
    assert row.connections == 1
    assert row.usage["tts"]["requests"] >= 1
    assert row.turns[0]["kind"] == "start"
    await db.refresh(session)
    _, data = await files.read_file(db, session.recording_file_id)
    assert wav_seconds(data) > 0.3  # 面试官的话和麦克风都录进去了
    assert fakes["asr"][0].closed is True


async def test_reconnect_continues_the_same_recording(db, app, fakes, session):
    first = await Ws(app, path(session.id)).connect()
    await first.receive_json("audio_end")
    await hum(first)
    await first.disconnect()
    await db.refresh(session)
    _, before = await files.read_file(db, session.recording_file_id)

    second = await Ws(app, path(session.id)).connect()
    assert (await second.receive_json("ready"))["resumed"] is True
    await second.receive_json("audio_end")
    await hum(second)
    await second.disconnect()

    assert (await voice_row(db, session.id)).connections == 2
    await db.refresh(session)
    _, after = await files.read_file(db, session.recording_file_id)
    assert wav_seconds(after) > wav_seconds(before)


async def test_a_second_connection_replaces_the_first(db, app, fakes, session):
    first = await Ws(app, path(session.id)).connect()
    await first.receive_json("audio_end")

    second = await Ws(app, path(session.id)).connect()
    while await first.receive() is not None:
        pass
    assert first.close_code == REPLACED
    await first.disconnect()

    assert (await second.receive_json("ready"))["resumed"] is True
    await second.disconnect()
    assert (await voice_row(db, session.id)).connections == 2


async def test_unknown_session(app, fakes):
    ws = await Ws(app, path(uuid.uuid4())).connect()
    error = await ws.receive_json("error")
    assert error["code"] == "not_found"
    assert await ws.receive() is None


async def test_voice_service_not_configured(app, session, monkeypatch):
    def refuse(settings):
        raise VoiceNotConfigured

    monkeypatch.setattr(voice_router, "make_transcriber", refuse)
    ws = await Ws(app, path(session.id)).connect()
    error = await ws.receive_json("error")
    assert error["code"] == "not_configured" and "文字版" in error["message"]
    assert await ws.receive() is None


async def test_ping(client):
    assert (await client.get("/api/interview/voice/ping")).json() == {"ok": True}


async def test_check_reports_not_configured(client):
    resp = await client.get("/api/interview/voice/check")
    assert resp.json() == {"configured": False, "upstream_ms": None}


async def test_check_measures_the_way_to_the_voice_service(client, monkeypatch):
    async def fake_connect(host, port):
        assert (host, port) == ("voice.example", 443)
        return 12.34

    monkeypatch.setattr(voice_router, "service_endpoint", lambda: ("https://voice.example", {}))
    monkeypatch.setattr(voice_router, "_tcp_connect_ms", fake_connect)
    resp = await client.get("/api/interview/voice/check")
    assert resp.json() == {"configured": True, "upstream_ms": 12.3}


async def test_check_when_the_voice_service_is_unreachable(client, monkeypatch):
    async def fail(host, port):
        raise OSError("连不上")

    monkeypatch.setattr(voice_router, "service_endpoint", lambda: ("https://voice.example", {}))
    monkeypatch.setattr(voice_router, "_tcp_connect_ms", fail)
    resp = await client.get("/api/interview/voice/check")
    assert resp.json() == {"configured": True, "upstream_ms": None}


async def test_voice_info(db, client, session):
    resp = await client.get(f"/api/interview/sessions/{session.id}/voice")
    assert resp.json() == {
        "recording_file_id": None,
        "recording_seconds": None,
        "connections": 0,
        "usage": {},
        "response_latency": None,
        "fallbacks": 0,
    }

    db.add(
        InterviewVoice(
            session_id=session.id,
            usage={"asr": {"requests": 3}},
            connections=2,
            recording_seconds=61.5,
            turns=[
                {"kind": "start", "client_n1_ms": 9999},
                {"kind": "answer", "client_n1_ms": 2000, "fallback": True},
                {"kind": "answer", "client_n1_ms": 3000},
                {"kind": "answer", "client_n1_ms": 4000},
                {"kind": "answer"},
            ],
        )
    )
    await db.flush()
    body = (await client.get(f"/api/interview/sessions/{session.id}/voice")).json()
    assert body["response_latency"] == {
        "count": 3,
        "median_ms": 3000,
        "p95_ms": 4000,
        "max_ms": 4000,
    }
    assert body["fallbacks"] == 1
    assert body["connections"] == 2 and body["recording_seconds"] == 61.5


async def test_voice_info_unknown_session(client):
    resp = await client.get(f"/api/interview/sessions/{uuid.uuid4()}/voice")
    assert resp.status_code == 404


def test_summarize_latency():
    assert summarize_latency([]) is None
    values = [float(v) for v in range(100, 2100, 100)]  # 20 个
    summary = summarize_latency(values)
    assert (summary.median_ms, summary.p95_ms, summary.max_ms) == (1050, 1900, 2000)


async def test_closing_after_the_browser_is_gone_is_quiet():
    """浏览器已经断了再关连接：不能把异常抛出去（否则日志里是一条"应用出错"）。"""
    from starlette.websockets import WebSocketDisconnect

    from app.interview.voice.router import _WsTransport

    class Gone:
        async def close(self, code=1000):
            raise WebSocketDisconnect(code=1006)

        async def send_text(self, text):
            raise WebSocketDisconnect(code=1006)

    transport = _WsTransport(Gone())
    await transport.send_json({"type": "pong"})
    assert transport.open is False
    transport.open = True
    await transport.close()
    assert transport.open is False
