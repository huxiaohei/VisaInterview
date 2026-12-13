"""语音管线：用假的识别和合成，真的控制层（假模型）和测试库。"""

import asyncio

import pytest

from app.core.enums import InterviewMode
from app.interview import service
from app.interview.config import get_interview_settings
from app.interview.voice.config import VoiceSettings
from app.interview.voice.control import ServiceControl
from app.interview.voice.recording import Recorder
from app.interview.voice.session import ASR_DOWN, TTS_FAILED, VoiceSession
from app.interview.voice.stats import VoiceStats
from app.llm.providers import FakeStream
from tests.interview.helpers import (
    add_fact_sheet,
    coach,
    judgement,
    judgement_stream,
    new_session,
    user_text,
)
from tests.interview.voice.fakes import CHUNK, FakeSynthesizer, FakeTranscriber, FakeTransport
from tests.interview.voice.helpers import loud, quiet

FIRST = "你这次去美国做什么？"


class Rig:
    """一条语音连接和它周围的假件。"""

    def __init__(self, session_id, stats=None, **settings):
        self.session_id = session_id
        self.asr = FakeTranscriber()
        self.tts = FakeSynthesizer()
        self.out = FakeTransport()
        self.stats = stats or VoiceStats()
        self.recorder = Recorder(max_seconds=600)
        self.persisted = 0
        self.vs = VoiceSession(
            control=ServiceControl(session_id),
            transcriber=self.asr,
            synthesizer=self.tts,
            transport=self.out,
            settings=VoiceSettings(NO_ANSWER_SECONDS=60, **settings),
            recorder=self.recorder,
            stats=self.stats,
            persist=self._persist,
        )

    async def _persist(self):
        self.persisted += 1
        return "file-1"

    async def feed(self, frames):
        for frame in frames:
            await self.vs.on_audio(frame)
            await asyncio.sleep(0)

    async def say(self, text, frames=20):
        """申请人说一句话（frames 帧有声 + 静音到判定说完），等这一轮处理完。"""
        self.asr.texts.append(text)
        await self.feed(loud(frames) + quiet(25))
        await self.vs.settled()

    async def heard_out(self):
        """浏览器把面试官最近这段话播完了。"""
        await self.vs.settled()
        rid = self.out.last("audio_start")["rid"]
        await self.vs.on_message({"type": "playback_end", "rid": rid})

    async def start(self):
        assert await self.vs.start() is True
        await self.heard_out()


@pytest.fixture
async def make_rig(db, make_case, fake_provider):
    rigs = []

    async def _make(mode=InterviewMode.simulation, language="zh", start=True, **settings):
        case = await make_case(applicant_name="赵一宁")
        await add_fact_sheet(db, case)
        session = await new_session(db, case, mode=mode, language=language, started=False)
        fake_provider.calls.clear()
        rig = Rig(session.id, **settings)
        rigs.append(rig)
        if start:
            await rig.start()
        return rig

    yield _make
    for rig in rigs:
        await rig.vs.close()


@pytest.fixture
def isettings(monkeypatch):
    def change(**kw):
        for key, value in kw.items():
            monkeypatch.setattr(get_interview_settings(), key, value)

    return change


async def until(condition, timeout=5.0):
    """等到条件成立（别用固定的 sleep：数据库和假模型的耗时不固定）。"""
    deadline = asyncio.get_running_loop().time() + timeout
    while not condition():
        assert asyncio.get_running_loop().time() < deadline, "等了很久条件也没成立"
        await asyncio.sleep(0.01)


async def transcript(db, rig):
    return await service.get_transcript(db, rig.session_id)


# ---------- 开场、一轮问答 ----------


async def test_start_speaks_the_first_question(db, make_rig):
    rig = await make_rig(start=False)
    assert await rig.vs.start() is True
    await rig.vs.settled()
    ready = rig.out.sent[0]
    assert ready["type"] == "ready" and ready["status"] == "ready" and ready["resumed"] is False
    assert ready["mode"] == "simulation" and ready["language"] == "zh"
    assert ready["vad"] == {
        "loud_rms": 400,
        "onset_frames": 3,
        "barge_loud_rms": 800,
        "barge_onset_frames": 5,
        "noise_factor": 2.5,
    }
    # 面试官的话送去合成，音频发给浏览器
    assert rig.tts.spoken == [FIRST]
    start = rig.out.last("audio_start")
    assert start == {
        "type": "audio_start",
        "rid": 1,
        "speaker": "interviewer",
        "no_barge": False,
        "text": FIRST,
        "awaiting": "answer",
    }
    assert rig.out.audio_bytes == 2 * len(CHUNK)
    assert rig.out.last("audio_end") == {"type": "audio_end", "rid": 1}
    assert (await transcript(db, rig)).status == "in_progress"
    assert rig.stats.connections == 1 and rig.stats.turns[0]["kind"] == "start"


async def test_answer_is_transcribed_decided_and_answered(db, make_rig, fake_provider):
    rig = await make_rig()
    fake_provider.queue(judgement("vague", "具体做什么？", "太笼统", "further_review"))
    await rig.say("去出差。")
    assert rig.asr.commits == 1
    # 开口前的那一小段和说话期间的帧都送去识别了（静音到判定为止）
    assert rig.asr.frames == 20 + 25
    assert "去出差。" in user_text(fake_provider.calls[0])
    assert rig.tts.spoken[-1] == "具体做什么？"
    assert rig.out.last("state") == {"type": "state", "value": "thinking"}
    assert rig.out.last("audio_start")["rid"] == 2
    seg = (await transcript(db, rig)).segments[0]
    assert seg.exchanges[0].answer == "去出差。" and seg.exchanges[1].kind == "follow_up"
    turn = rig.stats.turns[-1]
    assert turn["kind"] == "answer" and turn["action"] == "follow_up" and turn["rid"] == 2
    assert turn["merged"] is False and turn["fallback"] is False and turn["chars"] == 4
    for key in ("endpoint_ms", "asr_ms", "decide_ms", "tts_first_ms", "total_ms", "controller_ms"):
        assert isinstance(turn[key], int) and turn[key] >= 0


async def test_simulation_sends_what_is_said_but_never_the_judgement(make_rig, fake_provider):
    """仿真模式也给字幕：面试官的话、听到申请人说的话。判断和理由不出后端。"""
    rig = await make_rig()
    assert rig.out.last("audio_start")["text"] == FIRST
    fake_provider.queue(judgement("vague", "具体做什么？", "内部原因", "further_review"))
    await rig.say("去出差。")
    assert rig.out.last("heard") == {"type": "heard", "text": "去出差。"}
    assert rig.out.last("audio_start")["text"] == "具体做什么？"
    dumped = repr([m for m in rig.out.sent if isinstance(m, dict)])
    for secret in ("内部原因", "follow_up", "vague", "further_review"):
        assert secret not in dumped


async def test_partial_text_is_sent_while_the_applicant_speaks(make_rig, fake_provider):
    rig = await make_rig()
    rig.asr.partial_text = "去出"
    await rig.feed(loud(20))
    assert rig.out.last("partial") == {"type": "partial", "text": "去出"}
    rig.asr.partial_text = "去出差"
    await rig.feed(loud(10))
    assert rig.out.last("partial") == {"type": "partial", "text": "去出差"}
    count = len([m for m in rig.out.sent if isinstance(m, dict) and m["type"] == "partial"])
    await rig.feed(loud(20))  # 文字没变就不重复发
    assert count == len([m for m in rig.out.sent if isinstance(m, dict) and m["type"] == "partial"])


# ---------- "我说完了"按钮 ----------


async def test_done_button_ends_the_answer_without_waiting_for_silence(make_rig, fake_provider):
    rig = await make_rig()
    fake_provider.queue(judgement("vague", "你在公司做什么？", "", "further_review"))
    rig.asr.texts.append("去开会。")
    await rig.feed(loud(20))  # 还在"说"（比如周围一直很吵）
    await rig.vs.on_message({"type": "done"})
    await rig.vs.settled()
    assert rig.asr.commits == 1
    assert "去开会。" in user_text(fake_provider.calls[0])
    assert rig.tts.spoken[-1] == "你在公司做什么？"


async def test_noise_after_done_does_not_reopen_the_answer(make_rig, fake_provider):
    rig = await make_rig()
    gate = asyncio.Event()
    rig.asr.gate = gate  # 识别结果晚点回来
    rig.asr.texts.append("去开会。")
    await rig.feed(loud(20))
    await rig.vs.on_message({"type": "done"})
    await rig.feed(loud(30) + quiet(30) + loud(30))  # 点完之后周围还在响
    gate.set()
    fake_provider.queue(judgement("vague", "你在公司做什么？", "", "further_review"))
    await rig.vs.settled()
    assert rig.asr.commits == 1 and len(fake_provider.calls) == 1
    assert rig.tts.spoken[-1] == "你在公司做什么？"


async def test_done_with_nothing_said_is_a_notice(make_rig, fake_provider):
    rig = await make_rig()
    await rig.vs.on_message({"type": "done"})
    await rig.vs.settled()
    assert rig.out.last("error")["code"] == "nothing_heard"
    assert fake_provider.calls == []


async def test_browser_reported_latency_goes_into_the_turn_log(make_rig, fake_provider):
    rig = await make_rig()
    await rig.say("去开会。")
    await rig.vs.on_message({"type": "playback_start", "rid": 2, "n1_ms": 3210.4})
    assert rig.stats.turns[-1]["client_n1_ms"] == 3210


async def test_long_reply_is_synthesized_sentence_by_sentence(make_rig, fake_provider):
    rig = await make_rig()
    fake_provider.queue(judgement("vague", "你说去出差。具体是做什么？", "", "further_review"))
    await rig.say("去出差。")
    assert rig.tts.spoken[-2:] == ["你说去出差。", "具体是做什么？"]
    assert len(rig.out.of("audio_start")) == 2  # 开场一段、这次一段（两句是同一段）


# ---------- 合并续说 ----------


async def test_pause_before_recognition_finishes_is_merged_into_one_answer(
    db, make_rig, fake_provider
):
    rig = await make_rig()
    rig.asr.gate = asyncio.Event()  # 识别结果先卡着
    rig.asr.texts.extend(["一个星期左右，", "也可能多待一阵。"])
    await rig.feed(loud(20) + quiet(25))  # 说了半句，停顿被判成说完
    await rig.feed(quiet(5) + loud(20) + quiet(25))  # 面试官还没出声，接着说完
    rig.asr.gate.set()
    await rig.vs.settled()
    assert len(fake_provider.calls) == 1  # 控制层只决定了一次
    assert "一个星期左右， 也可能多待一阵。" in user_text(fake_provider.calls[0])
    seg = (await transcript(db, rig)).segments[0]
    assert [e.answer for e in seg.exchanges] == ["一个星期左右， 也可能多待一阵。"]
    assert rig.stats.turns[-1]["merged"] is True
    assert len(rig.out.of("audio_start")) == 2


async def test_pause_after_decision_redoes_it_with_the_whole_sentence(db, make_rig, fake_provider):
    rig = await make_rig()
    rig.tts.gate = asyncio.Event()  # 面试官的声音先卡着：决定做了，还没出声
    fake_provider.queue(
        judgement("vague", "具体多久？", "", "further_review"),
        judgement("risky", "为什么可能多待？", "暗示延期", "further_review"),
    )
    rig.asr.texts.extend(["一个星期左右，", "也可能多待一阵。"])
    await rig.feed(loud(20) + quiet(25))
    await until(lambda: rig.tts.spoken[-1] == "具体多久？")
    assert len(fake_provider.calls) == 1
    await rig.feed(quiet(5) + loud(20) + quiet(25))  # 接着说
    rig.tts.gate.set()
    await rig.vs.settled()
    # 上一轮作废，用合并的整句重新决定；作废的那句话没有说出口
    assert len(fake_provider.calls) == 2
    assert "一个星期左右， 也可能多待一阵。" in user_text(fake_provider.calls[1])
    assert len(rig.out.of("audio_start")) == 2
    assert rig.tts.spoken[-1] == "为什么可能多待？"
    seg = (await transcript(db, rig)).segments[0]
    assert [e.answer for e in seg.exchanges] == ["一个星期左右， 也可能多待一阵。", None]
    assert [e.question for e in seg.exchanges][1] == "为什么可能多待？"
    assert rig.stats.turns[-1]["merged"] is True


async def test_noise_after_decision_keeps_the_decision(make_rig, fake_provider):
    rig = await make_rig()
    rig.tts.gate = asyncio.Event()
    fake_provider.queue(judgement("vague", "具体多久？", "", "further_review"))
    rig.asr.texts.extend(["一个星期左右。", ""])
    await rig.feed(loud(20) + quiet(25))
    await until(lambda: rig.tts.spoken[-1] == "具体多久？")
    await rig.feed(loud(4) + quiet(25))  # 一声咳嗽：识别不出话
    rig.tts.gate.set()
    await rig.vs.settled()
    assert len(fake_provider.calls) == 1  # 没有重新决定
    assert rig.tts.spoken[-1] == "具体多久？" and len(rig.out.of("audio_start")) == 2


async def test_noise_alone_is_not_an_answer(db, make_rig, fake_provider):
    rig = await make_rig()
    await rig.say("")
    assert fake_provider.calls == []
    assert rig.out.last("state") == {"type": "state", "value": "listening"}
    assert (await transcript(db, rig)).segments[0].exchanges[0].answer is None


# ---------- 打断 ----------


async def test_applicant_barges_in(db, make_rig, fake_provider):
    rig = await make_rig()
    rig.tts.mid_gate = asyncio.Event()  # 面试官的话说到一半
    rig.asr.texts.append("去出差。")
    await rig.feed(loud(20) + quiet(25))  # 默认判断：清楚 → 下一题
    await until(lambda: rig.vs._speaking is not None)
    sent_before = rig.out.audio_bytes
    # 浏览器本地检测到开口，自己停了播放，通知后端
    await rig.feed(loud(5))
    await rig.vs.on_message({"type": "barge", "stop_ms": 41})
    rig.tts.mid_gate.set()
    await asyncio.sleep(0.05)  # 给"万一还在发"留出时间
    assert rig.out.audio_bytes == sent_before  # 合成取消了，后半段没有再发
    assert rig.stats.turns[-1]["barged"] is True and rig.stats.turns[-1]["client_barge_ms"] == 41
    # 这次开口就是下一句回答的开头
    rig.tts.mid_gate = None
    rig.asr.texts.append("不好意思，请再说一遍。")
    await rig.feed(loud(20) + quiet(25))
    await rig.vs.settled()
    assert "请再说一遍" in user_text(fake_provider.calls[-1])
    assert rig.asr.frames >= 45 + 5 + 45  # 触发打断的那几帧也送去识别了


async def test_sound_while_interviewer_speaks_is_ignored_without_barge(make_rig, fake_provider):
    rig = await make_rig()
    await rig.say("去出差。")
    calls = len(fake_provider.calls)
    # 面试官在说（浏览器还没报播完）：麦克风里的声音可能是回声，后端不拿它当回答
    await rig.feed(loud(30) + quiet(30))
    await rig.vs.settled()
    assert len(fake_provider.calls) == calls and rig.asr.commits == 1
    # 播完之后才开始听
    await rig.heard_out()
    await rig.say("好的。")
    assert len(fake_provider.calls) == calls + 1


async def test_interviewer_interrupts_a_long_answer(db, make_rig, fake_provider, isettings):
    isettings(INTERRUPT_AFTER_SECONDS=1.0)
    rig = await make_rig(INTERRUPT_CHECK_SECONDS=0.2)
    rig.asr.partial_text = "这个说来话长，我们公司三年前"
    await rig.feed(loud(40))  # 说了 0.8 秒：还不打断
    await rig.vs.settled()
    assert len(rig.out.of("audio_start")) == 1
    # 接着说。测试里喂帧比真实时间快得多，每 0.2 秒的量喂完等一下，让"要不要打断"的检查跑完
    for _ in range(4):
        await rig.feed(loud(10))
        await rig.vs.settled()
    start = rig.out.last("audio_start")
    assert start["no_barge"] is True  # 面试官打断时说的话不让申请人再打断
    assert rig.tts.spoken[-2] == "谢谢。"
    assert rig.asr.discards == 1 and fake_provider.calls == []  # 纯规则，没调模型
    seg = (await transcript(db, rig)).segments[0]
    assert seg.exchanges[0].interrupted and seg.exchanges[0].answer == rig.asr.partial_text
    assert rig.stats.turns[-1]["kind"] == "interrupt"
    # 申请人还在说：不听，也不能打断
    await rig.feed(loud(30) + quiet(30))
    await rig.vs.on_message({"type": "barge"})
    await rig.vs.settled()
    assert rig.asr.commits == 0 and rig.vs._speaking is not None
    # 这段话播完之后恢复正常
    await rig.heard_out()
    await rig.say("好的。")
    assert len(fake_provider.calls) == 1


async def test_long_answer_with_pauses_is_still_interrupted(db, make_rig, fake_provider, isettings):
    """说长回答时句间停顿超过说完判定、前半句已经决定过：照样会被面试官打断。"""
    isettings(INTERRUPT_AFTER_SECONDS=1.0)
    rig = await make_rig(INTERRUPT_CHECK_SECONDS=0.2)
    rig.tts.gate = asyncio.Event()  # 面试官的声音先卡着：前半句决定了，还没出声
    fake_provider.queue(judgement("vague", "具体做什么？", "", "further_review"))
    rig.asr.texts.append("我们公司成立于二零一五年，")
    await rig.feed(loud(20) + quiet(25))
    await until(lambda: len(fake_provider.calls) == 1 and rig.vs._open_turn.decided)
    rig.asr.partial_text = "最早是做端游的，后来转做手游"
    await rig.feed(quiet(5) + loud(10))  # 接着说（续说）
    assert rig.out.last("state")["value"] == "listening"  # 界面回到"聆听中"
    rig.tts.gate.set()  # 前半句那段话已经随续说取消了，放开合成
    for _ in range(6):
        await rig.feed(loud(10))
        await rig.vs.settled()
    start = rig.out.last("audio_start")
    assert start["no_barge"] is True
    assert rig.tts.spoken[-2] == "谢谢。"
    assert len(rig.out.of("audio_start")) == 2  # 开场和打断；前半句的决定（追问）没说出口
    seg = (await transcript(db, rig)).segments[0]
    assert [(e.answer, e.interrupted) for e in seg.exchanges] == [
        ("我们公司成立于二零一五年， 最早是做端游的，后来转做手游", True)
    ]
    assert rig.stats.turns[-1]["kind"] == "interrupt"
    assert len(fake_provider.calls) == 1


# ---------- 沉默 ----------


async def test_silence_repeats_the_question_then_moves_on(db, make_rig, fake_provider):
    rig = await make_rig(start=False)
    rig.vs.settings.NO_ANSWER_SECONDS = 0.05
    await rig.start()
    await until(lambda: len(rig.out.of("audio_end")) == 2)
    assert rig.tts.spoken == [FIRST, FIRST]  # 重复一次
    assert rig.stats.turns[-1]["kind"] == "silence"
    await rig.heard_out()
    await until(lambda: len(rig.out.of("audio_end")) == 3)
    assert len(rig.tts.spoken) == 3 and rig.tts.spoken[-1] != FIRST  # 再没有就下一题
    segs = (await transcript(db, rig)).segments
    assert [e.assessment for e in segs[0].exchanges] == ["silent", "silent"]
    assert fake_provider.calls == []


async def test_speaking_cancels_the_silence_timer(make_rig, fake_provider):
    rig = await make_rig(start=False)
    rig.vs.settings.NO_ANSWER_SECONDS = 0.1
    await rig.start()
    await rig.feed(loud(10))  # 开口了
    await asyncio.sleep(0.2)
    assert rig.tts.spoken == [FIRST]


# ---------- 训练模式、按钮 ----------


async def test_training_shows_text_and_does_not_speak_the_coach(make_rig, fake_provider):
    rig = await make_rig(mode=InterviewMode.training)
    assert rig.out.last("audio_start")["text"] == FIRST  # 训练模式可以显示面试官的话
    fake_provider.queue(coach("feedback", "说得太笼统，补上去哪里、见谁。"))
    await rig.say("去出差。")
    assert rig.out.last("heard") == {"type": "heard", "text": "去出差。"}
    assert rig.out.last("coach") == {
        "type": "coach",
        "kind": "feedback",
        "text": "说得太笼统，补上去哪里、见谁。",
        "awaiting": "review",
    }
    assert rig.tts.spoken == [FIRST]  # 教练的话不念出来
    await rig.vs.on_message({"type": "command", "name": "next"})
    await rig.vs.settled()
    assert len(rig.tts.spoken) == 2 and rig.out.last("audio_start")["text"] == rig.tts.spoken[-1]
    assert rig.stats.turns[-1]["kind"] == "command:next"


async def test_command_error_is_reported_in_chinese(make_rig):
    rig = await make_rig()
    await rig.vs.on_message({"type": "command", "name": "hint"})
    await rig.vs.settled()
    assert rig.out.last("error")["message"] == "仿真模式下没有提示、重答和跳题"


async def test_end_command_stops_the_interviewer_and_ends(db, make_rig):
    rig = await make_rig()
    await rig.vs.on_message({"type": "command", "name": "end"})
    await rig.vs.settled()
    assert rig.tts.spoken[-1] == "本次模拟面签已提前结束，没有结论。"
    assert rig.out.last("audio_start")["no_barge"] is True
    assert rig.out.last("ended") == {
        "type": "ended",
        "status": "aborted",
        "verdict": None,
        "recording_file_id": "file-1",
    }
    assert rig.persisted == 1


# ---------- 结束、续场、出错 ----------


async def test_finishing_sends_the_verdict_and_saves(db, make_rig, fake_provider):
    rig = await make_rig()
    for _ in range(12):
        await rig.say("好的。")
        if rig.out.of("ended"):
            break
        await rig.heard_out()
    ended = rig.out.last("ended")
    assert ended["status"] == "finished" and ended["verdict"] == "pass"
    assert ended["recording_file_id"] == "file-1" and rig.persisted == 1
    assert "本次模拟的结论：通过。" in rig.tts.spoken[-1]
    # 结束之后不再听，也不再录（否则断开时会重存录音，告诉浏览器的那个文件就没了）
    commits = rig.asr.commits
    recorded = rig.recorder.seconds
    await rig.feed(loud(20) + quiet(30))
    assert rig.asr.commits == commits
    assert rig.recorder.seconds == recorded
    # 断开时结束语留在录音里（结束后麦克风不再录，不能按麦克风的长度截面试官那一路）
    await rig.vs.close()
    assert rig.recorder.seconds == recorded
    usage = rig.vs.usage()
    assert usage["asr"]["requests"] == commits and usage["tts"]["chars"] > 0


async def test_reconnect_repeats_the_open_question(db, make_rig, fake_provider):
    rig = await make_rig()
    fake_provider.queue(judgement("vague", "具体做什么？", "", "further_review"))
    await rig.say("去出差。")
    await rig.vs.close()
    assert rig.asr.closed
    stats = rig.stats
    stats.usage = rig.vs.usage()
    again = Rig(rig.session_id, stats=stats)
    try:
        assert await again.vs.start() is True
        await again.vs.settled()
        ready = again.out.sent[0]
        assert ready["resumed"] is True and ready["status"] == "in_progress"
        assert again.tts.spoken == ["具体做什么？"]  # 把正在等回答的那一问再说一遍
        assert stats.connections == 2 and stats.turns[-1]["kind"] == "resume"
        await again.heard_out()
        await again.say("去圣马特奥开会。")
        seg = (await transcript(db, again)).segments[0]
        assert seg.exchanges[1].answer == "去圣马特奥开会。"
        # 用量把两次连接的加在一起
        assert again.vs.usage()["asr"]["requests"] == 2
    finally:
        await again.vs.close()


async def test_close_lets_a_running_decision_finish(db, make_rig, fake_provider):
    rig = await make_rig()
    rig.asr.gate = asyncio.Event()
    rig.asr.texts.append("去出差。")
    await rig.feed(loud(20) + quiet(25))  # 这一轮卡在等识别
    closing = asyncio.create_task(rig.vs.close())
    await asyncio.sleep(0.05)
    rig.asr.gate.set()
    await closing
    seg = (await transcript(db, rig)).segments[0]
    assert seg.exchanges[0].answer is None  # 还没决定就断了：这句话不算，重连后再答
    assert len(rig.out.of("audio_start")) == 1


async def test_finished_session_just_reports_the_result(db, make_rig):
    rig = await make_rig()
    await rig.vs.on_message({"type": "command", "name": "end"})
    await rig.vs.settled()
    again = Rig(rig.session_id)
    assert await again.vs.start() is False
    assert again.out.last("ended")["status"] == "aborted" and again.tts.spoken == []


async def test_asr_down_is_reported(make_rig):
    rig = await make_rig(start=False)
    rig.asr.fail_start = True
    assert await rig.vs.start() is False
    assert rig.out.last("error")["message"] == ASR_DOWN


async def test_tts_failure_is_reported_and_question_survives_reconnect(db, make_rig):
    rig = await make_rig(start=False)
    rig.tts.fail = True
    assert await rig.vs.start() is True
    await rig.vs.settled()
    assert rig.out.last("error") == {"type": "error", "code": "tts_failed", "message": TTS_FAILED}
    await rig.vs.close()
    again = Rig(rig.session_id)
    try:
        assert await again.vs.start() is True
        await again.vs.settled()
        assert again.tts.spoken == [FIRST]
    finally:
        await again.vs.close()


async def test_ping(make_rig):
    rig = await make_rig()
    await rig.vs.on_message({"type": "ping", "id": "abc"})
    assert rig.out.last("pong") == {"type": "pong", "id": "abc"}


# ---------- 模型判断一出来就开口（不等落库） ----------


async def test_reply_is_synthesized_before_the_decision_is_saved(db, make_rig, fake_provider):
    rig = await make_rig()
    fake_provider.queue(
        judgement_stream("vague", "具体做什么？", "太笼统", "further_review", pause=0.5)
    )
    rig.asr.texts.append("去出差。")
    await rig.feed(loud(20) + quiet(25))
    # verdict 和 reason 还没出来，面试官的话已经送去合成、音频已经发出
    await until(lambda: rig.out.audio_bytes > 2 * len(CHUNK))
    seg = (await transcript(db, rig)).segments[0]
    assert seg.exchanges[0].answer is None  # 还没落库
    await rig.vs.settled()
    assert rig.tts.spoken.count("具体做什么？") == 1  # 只说一遍
    assert len(rig.out.of("audio_start")) == 2
    seg = (await transcript(db, rig)).segments[0]
    assert seg.exchanges[0].answer == "去出差。" and seg.exchanges[1].kind == "follow_up"
    turn = rig.stats.turns[-1]
    assert turn["early"] is True and turn["action"] == "follow_up" and turn["fallback"] is False
    assert turn["decide_ms"] < turn["decide_full_ms"]
    assert isinstance(turn["controller_ms"], int)
    # 面试官说完之后照常等回答（沉默计时等）
    await rig.heard_out()
    assert rig.vs._awaiting_answer is True


async def test_continuing_before_early_reply_is_heard_redoes_the_decision(
    db, make_rig, fake_provider
):
    rig = await make_rig()
    rig.tts.gate = asyncio.Event()  # 合成先卡着：话已经交出去，但还没出声
    fake_provider.queue(
        judgement_stream("vague", "具体多久？", "", "further_review", pause=0.3),
        judgement("risky", "为什么可能多待？", "暗示延期", "further_review"),
    )
    rig.asr.texts.extend(["一个星期左右，", "也可能多待一阵。"])
    await rig.feed(loud(20) + quiet(25))
    await until(lambda: rig.tts.spoken[-1:] == ["具体多久？"])
    await rig.feed(quiet(5) + loud(20) + quiet(25))  # 接着说
    rig.tts.gate.set()
    await rig.vs.settled()
    assert len(fake_provider.calls) == 2
    assert len(rig.out.of("audio_start")) == 2  # 作废的那句没有说出口
    assert rig.tts.spoken[-1] == "为什么可能多待？"
    seg = (await transcript(db, rig)).segments[0]
    assert [e.answer for e in seg.exchanges] == ["一个星期左右， 也可能多待一阵。", None]


async def test_closing_is_not_spoken_early(db, make_rig, fake_provider):
    rig = await make_rig()
    for _ in range(12):
        fake_provider.queue(judgement_stream("clear", "", "", "pass"))
        await rig.say("好的。")
        if rig.out.of("ended"):
            break
        await rig.heard_out()
    assert rig.out.last("ended")["verdict"] == "pass"
    assert "本次模拟的结论：通过。" in rig.tts.spoken[-1]
    assert rig.stats.turns[-1].get("early") is not True
    assert all(t.get("early") for t in rig.stats.turns if t["kind"] == "answer"
               and t["action"] == "next")  # fmt: skip


# ---------- 判断还没回来就先合成预备好的下一题 ----------


async def next_question(db, rig):
    session = await service.get_session(db, rig.session_id)
    return service.session_strategy(session).items[1].text


def count_recorded(rig):
    recorded = []
    add = rig.recorder.add_voice

    def spy(pcm):
        recorded.append(len(pcm))
        add(pcm)

    rig.recorder.add_voice = spy
    return recorded


async def test_next_question_is_synthesized_while_the_model_judges(db, make_rig, fake_provider):
    rig = await make_rig()
    following = await next_question(db, rig)
    fake_provider.queue(FakeStream([0.3, judgement("clear", "", "", "pass").text]))
    rig.asr.texts.append("去和合作方开会。")
    await rig.feed(loud(20) + quiet(25))
    # 模型还没判断完，下一题已经在合成，但没发给浏览器
    await until(lambda: following in rig.tts.spoken)
    assert len(rig.out.of("audio_start")) == 1
    await rig.vs.settled()
    assert rig.tts.spoken.count(following) == 1  # 用的就是先合成的那份，不重新合成
    assert len(rig.out.of("audio_start")) == 2
    assert rig.out.audio_bytes == 4 * len(CHUNK)
    assert rig.tts.usage["requests"] == 2 and rig.tts.usage["chars"] == len(FIRST + following)
    turn = rig.stats.turns[-1]
    assert turn["action"] == "next" and turn["ahead"] == "used" and turn["early"] is True


async def test_unused_next_question_is_dropped_and_not_recorded(db, make_rig, fake_provider):
    rig = await make_rig()
    following = await next_question(db, rig)
    recorded = count_recorded(rig)
    rig.tts.mid_gate = asyncio.Event()  # 合成都卡在第一块之后：丢掉时还没合成完
    fake_provider.queue(
        FakeStream([0.2, judgement("vague", "具体做什么？", "", "further_review").text])
    )
    rig.asr.texts.append("去出差。")
    await rig.feed(loud(20) + quiet(25))
    await until(lambda: following in rig.tts.spoken)  # 判断回来之前先合成着下一题
    await until(lambda: "具体做什么？" in rig.tts.spoken)
    rig.tts.mid_gate.set()
    await rig.vs.settled()
    assert following in rig.tts.spoken
    # 发给浏览器的、录进录音的，只有追问这一段
    assert len(rig.out.of("audio_start")) == 2
    assert rig.out.audio_bytes == 4 * len(CHUNK) and sum(recorded) == 2 * len(CHUNK)
    # 丢掉的那份没合成完，不记用量
    assert rig.tts.usage["requests"] == 2
    assert rig.tts.usage["chars"] == len(FIRST + "具体做什么？")
    turn = rig.stats.turns[-1]
    assert turn["action"] == "follow_up" and turn["ahead"] == "dropped"


async def test_nothing_is_synthesized_ahead_of_the_closing(db, make_rig, fake_provider):
    rig = await make_rig()
    for _ in range(12):
        fake_provider.queue(judgement_stream("clear", "", "", "pass"))
        await rig.say("好的。")
        if rig.out.of("ended"):
            break
        await rig.heard_out()
    last = rig.stats.turns[-1]
    assert last["action"] == "end" and "ahead" not in last
    # 每一段都只合成了一次
    assert len(rig.tts.spoken) == len(set(rig.tts.spoken))
