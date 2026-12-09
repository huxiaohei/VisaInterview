"""录音文件和语音记录的存取。"""

import uuid

from app.core import files
from app.core.models import File
from app.interview.voice.audio import wav_payload, wav_seconds
from app.interview.voice.recording import Recorder
from app.interview.voice.stats import VoiceStats
from app.interview.voice.store import VoiceStore
from tests.interview.helpers import add_fact_sheet, new_session
from tests.interview.voice.helpers import loud

USAGE = {"asr": {"model": "a", "requests": 2}, "tts": {"model": "t", "requests": 3}}


def recorded(frames: int) -> Recorder:
    recorder = Recorder(max_seconds=600)
    for frame in loud(frames):
        recorder.add_mic(frame)
    return recorder


async def make_session(db, make_case):
    case = await make_case()
    await add_fact_sheet(db, case)
    return await new_session(db, case, started=False)


async def test_nothing_saved_yet(db, make_case):
    session = await make_session(db, make_case)
    store = VoiceStore(session.id, 600)
    stats = await store.load()
    assert (stats.usage, stats.turns, stats.connections) == ({}, [], 0)
    assert store.seconds_left == 600


async def test_save_writes_recording_and_stats(db, make_case):
    session = await make_session(db, make_case)
    store = VoiceStore(session.id, 600)
    stats = await store.load()
    stats.connections = 1
    stats.turns.append({"seq": 1, "kind": "opening"})

    file_id = await store.save(recorded(50), stats, USAGE)

    await db.refresh(session)
    assert str(session.recording_file_id) == file_id
    file, data = await files.read_file(db, session.recording_file_id)
    assert file.content_type == "audio/wav"
    assert file.case_id == session.case_id
    assert file.filename.endswith(".wav")
    assert wav_seconds(data) == 1.0

    again = VoiceStore(session.id, 600)
    loaded = await again.load()
    assert loaded.usage == USAGE
    assert loaded.turns == [{"seq": 1, "kind": "opening"}]
    assert loaded.connections == 1
    assert again.seconds_left == 599


async def test_reconnect_appends_to_the_recording_and_drops_the_old_file(db, make_case):
    session = await make_session(db, make_case)
    first = VoiceStore(session.id, 600)
    await first.load()
    await first.save(recorded(50), VoiceStats(connections=1), USAGE)
    await db.refresh(session)
    old_id = session.recording_file_id
    _, old = await files.read_file(db, old_id)

    second = VoiceStore(session.id, 600)
    stats = await second.load()
    await second.save(recorded(100), stats, USAGE)

    await db.refresh(session)
    assert session.recording_file_id != old_id
    _, data = await files.read_file(db, session.recording_file_id)
    assert wav_seconds(data) == 3.0
    assert wav_payload(data).startswith(wav_payload(old))  # 前一段原样在前面
    db.expire_all()
    assert await db.get(File, old_id) is None


async def test_saving_twice_without_new_audio_keeps_the_file(db, make_case):
    session = await make_session(db, make_case)
    store = VoiceStore(session.id, 600)
    stats = await store.load()
    recorder = recorded(50)
    first = await store.save(recorder, stats, USAGE)
    stats.turns.append({"seq": 1})
    assert await store.save(recorder, stats, USAGE) == first
    assert (await VoiceStore(session.id, 600).load()).turns == [{"seq": 1}]


async def test_no_audio_means_no_file(db, make_case):
    session = await make_session(db, make_case)
    store = VoiceStore(session.id, 600)
    stats = await store.load()
    assert await store.save(Recorder(max_seconds=600), stats, USAGE) is None
    await db.refresh(session)
    assert session.recording_file_id is None
    assert (await VoiceStore(session.id, 600).load()).usage == USAGE


async def test_recording_is_capped(db, make_case):
    session = await make_session(db, make_case)
    first = VoiceStore(session.id, 1.5)
    await first.load()
    await first.save(recorded(50), VoiceStats(), USAGE)
    second = VoiceStore(session.id, 1.5)
    await second.load()
    assert second.seconds_left == 0.5
    await second.save(recorded(100), VoiceStats(), USAGE)
    await db.refresh(session)
    _, data = await files.read_file(db, session.recording_file_id)
    assert wav_seconds(data) == 1.5


async def test_unknown_session_saves_nothing(db):
    store = VoiceStore(uuid.uuid4(), 600)
    assert (await store.load()).connections == 0
    assert await store.save(recorded(50), VoiceStats(), USAGE) is None
