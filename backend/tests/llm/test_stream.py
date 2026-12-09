"""网关的流式入口 stream：边出边给，脱敏和还原、行为约束、记账、超时、重试与 complete 一致。"""

import asyncio
import json

import pytest
from sqlalchemy import select

from app.core.models import LLMCall
from app.llm.constraints import AI_CONSTRAINTS
from app.llm.gateway import LLMError, LLMRequest, Message, TextPart, stream
from app.llm.providers import FakeStream, ProviderError, ProviderResult
from app.llm.redact import StreamRestorer


def _user(text: str) -> list[Message]:
    return [Message(role="user", parts=[TextPart(text=text)])]


req = LLMRequest(purpose="t.stream", messages=_user("你好"))


async def _collect(s) -> list[str]:
    async with s:
        return [piece async for piece in s]


# ---------- 还原占位符：可能被切成两半 ----------


def test_stream_restorer_handles_placeholder_split_across_chunks():
    r = StreamRestorer({"passport_no": "E12345678"})
    out = [r.feed(x) for x in ["护照号 [", "[pass", "port_no]", "] 已核对"]]
    out.append(r.flush())
    assert "".join(out) == "护照号 E12345678 已核对"
    assert out[0] == "护照号 "  # "[" 可能是占位符的开头，先压着


def test_stream_restorer_releases_brackets_that_are_not_placeholders():
    r = StreamRestorer({"passport_no": "E12345678"})
    assert r.feed("数组 [1, 2]") == "数组 [1, 2]"
    assert r.feed("看 [[unknown]] 和 [[") == "看 [[unknown]] 和 "
    assert r.flush() == "[["


def test_stream_restorer_does_not_hold_forever():
    r = StreamRestorer({"passport_no": "E12345678"})
    long = "[[" + "x" * 200
    assert r.feed(long) == long  # 太长了不可能是占位符，放行


def test_stream_restorer_without_sensitive_passes_through():
    r = StreamRestorer({})
    assert r.feed("[[a") == "[[a" and r.flush() == ""


# ---------- 网关 ----------


async def test_stream_yields_pieces_and_records_call(db, fake_provider, make_case):
    case = await make_case()
    fake_provider.queue(FakeStream(["你", "好，", "世界"], input_tokens=30, output_tokens=7))
    s = stream(db, req.model_copy(update={"case_id": case.id}))
    pieces = await _collect(s)
    assert pieces == ["你", "好，", "世界"]
    assert s.response is not None and s.response.text == "你好，世界"
    assert s.response.parsed is None
    row = (await db.scalars(select(LLMCall))).one()
    assert row.ok and row.id == s.response.call_id
    assert (row.input_tokens, row.output_tokens, row.purpose, row.case_id) == (
        30,
        7,
        "t.stream",
        case.id,
    )
    assert fake_provider.calls[0]["stream"] is True


async def test_stream_redacts_before_sending_and_restores_split_placeholders(db, fake_provider):
    fake_provider.queue(FakeStream(["号码 [", "[passport", "_no]]", " 对"]))
    s = stream(
        db,
        LLMRequest(
            purpose="t.stream",
            system="护照 E12345678",
            sensitive={"passport_no": "E12345678"},
            messages=_user("我的护照 E12345678"),
        ),
    )
    text = "".join(await _collect(s))
    assert text == "号码 E12345678 对" == s.response.text
    sent = json.dumps(fake_provider.calls[0], default=str)
    assert "E12345678" not in sent and "[[passport_no]]" in sent


async def test_stream_prepends_constraints_and_uses_tier(db, fake_provider, settings):
    fake_provider.queue(FakeStream(["好"]))
    fast = req.model_copy(update={"system": "你是面试官", "model_tier": "fast"})
    await _collect(stream(db, fast))
    call = fake_provider.calls[0]
    assert call["system"].startswith(AI_CONSTRAINTS) and call["system"].endswith("你是面试官")
    assert call["model"] == settings.LLM_FAST_MODEL and call["thinking"] is False


async def test_stream_fake_provider_without_queue_still_streams(db, fake_provider):
    pieces = await _collect(stream(db, req))
    assert len(pieces) > 1 and "假模型" in "".join(pieces)


async def test_stream_validates_response_model_at_the_end(db, fake_provider):
    from pydantic import BaseModel

    class M(BaseModel):
        a: str
        b: int

    fake_provider.queue(FakeStream(['{"a": "[[passport_no]]",', ' "b": 2}']))
    r = req.model_copy(update={"response_model": M, "sensitive": {"passport_no": "E12345678"}})
    s = stream(db, r)
    await _collect(s)
    assert s.response.parsed == M(a="E12345678", b=2)
    call = fake_provider.calls[0]
    assert call["json_schema"] is None  # 不用结构化输出，格式靠提示词


async def test_stream_bad_output_is_a_failed_call(db, fake_provider):
    from pydantic import BaseModel

    class M(BaseModel):
        a: str

    fake_provider.queue(FakeStream(['{"a": 1}']), FakeStream(["不该用到"]))
    with pytest.raises(LLMError) as info:
        await _collect(stream(db, req.model_copy(update={"response_model": M})))
    assert "结构" in str(info.value)
    assert len(fake_provider.calls) == 1  # 已经给出过文字，不重试
    row = (await db.scalars(select(LLMCall))).one()
    assert not row.ok and "结构" in row.error


async def test_stream_fake_default_follows_response_model(db, fake_provider):
    from pydantic import BaseModel

    class M(BaseModel):
        a: str
        b: bool

    s = stream(db, req.model_copy(update={"response_model": M}))
    await _collect(s)
    assert isinstance(s.response.parsed, M)


async def test_stream_timeout_covers_whole_call_and_is_recorded(db, fake_provider):
    # 每段间隔 0.2 秒、共 5 段：首段在时限内，但整次调用超过 0.5 秒
    fake_provider.queue(FakeStream(["a", "b", "c", "d", "e"], delay=0.2))
    got: list[str] = []
    with pytest.raises(LLMError) as info:
        async with stream(db, req.model_copy(update={"timeout_seconds": 0.5, "retry": False})) as s:
            async for piece in s:
                got.append(piece)
    assert got and len(got) < 5
    assert "0.5 秒" in str(info.value)
    row = (await db.scalars(select(LLMCall))).one()
    assert not row.ok and "超过 0.5 秒没有返回" in row.error and row.duration_ms < 2000


async def test_stream_retries_once_if_nothing_was_given_yet(db, fake_provider):
    fake_provider.queue(RuntimeError("503"), FakeStream(["好"]))
    assert await _collect(stream(db, req)) == ["好"]
    rows = (await db.scalars(select(LLMCall).order_by(LLMCall.created_at))).all()
    assert [r.ok for r in rows] == [False, True]


async def test_stream_does_not_retry_after_giving_text(db, fake_provider):
    fake_provider.queue(FakeStream(["半", RuntimeError("连接断了")]), FakeStream(["不该用到"]))
    got: list[str] = []
    with pytest.raises(LLMError):
        async with stream(db, req) as s:
            async for piece in s:
                got.append(piece)
    assert got == ["半"]
    assert len(fake_provider.calls) == 1
    assert not (await db.scalars(select(LLMCall))).one().ok


async def test_stream_retry_false_fails_after_one_attempt(db, fake_provider):
    fake_provider.queue(RuntimeError("503"), FakeStream(["不该用到"]))
    with pytest.raises(LLMError):
        await _collect(stream(db, req.model_copy(update={"retry": False})))
    assert len(fake_provider.calls) == 1


async def test_stream_provider_error_usage_is_recorded(db, fake_provider):
    err = ProviderError("模型拒绝了这次请求", input_tokens=50, output_tokens=3, retryable=False)
    fake_provider.queue(FakeStream(["开头", err]))
    with pytest.raises(LLMError):
        await _collect(stream(db, req))
    row = (await db.scalars(select(LLMCall))).one()
    assert (row.ok, row.input_tokens, row.output_tokens) == (False, 50, 3)
    assert len(fake_provider.calls) == 1


async def test_stream_error_record_does_not_leak_sensitive_values(db, fake_provider):
    fake_provider.queue(RuntimeError("坏了 E12345678"))
    with pytest.raises(LLMError) as info:
        await _collect(
            stream(
                db,
                req.model_copy(update={"sensitive": {"passport_no": "E12345678"}, "retry": False}),
            )
        )
    assert "E12345678" not in str(info.value)
    assert "E12345678" not in (await db.scalars(select(LLMCall))).one().error


async def test_stream_stopped_early_by_caller_is_recorded(db, fake_provider):
    fake_provider.queue(FakeStream(["a", "b", "c"]))
    async with stream(db, req) as s:
        async for _ in s:
            break
    assert s.response is None
    row = (await db.scalars(select(LLMCall))).one()
    assert not row.ok and "调用方" in row.error


async def test_stream_cancelled_caller_is_recorded(db, fake_provider):
    fake_provider.queue(FakeStream(["a", "b"], delay=5))

    async def consume():
        await _collect(stream(db, req))

    task = asyncio.create_task(consume())
    await asyncio.sleep(0.1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    row = (await db.scalars(select(LLMCall))).one()
    assert not row.ok


async def test_complete_still_works_with_queued_results(db, fake_provider):
    """complete 的现有调用方不受影响：队列里的 ProviderResult 照旧整段返回。"""
    from app.llm.gateway import complete

    fake_provider.queue(ProviderResult(text="整段", input_tokens=1, output_tokens=1))
    assert (await complete(db, req)).text == "整段"


async def test_stream_accepts_queued_provider_result(db, fake_provider):
    """测试里预置的整段回复也能流式取：拆成几段给出。"""
    whole = ProviderResult(text="一二三四五六七八九十", input_tokens=1, output_tokens=1)
    fake_provider.queue(whole)
    pieces = await _collect(stream(db, req))
    assert len(pieces) > 1 and "".join(pieces) == "一二三四五六七八九十"


# ---------- Anthropic 供应商的流式 ----------


class _StubStream:
    def __init__(self, texts, final):
        self._texts, self._final = texts, final

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    @property
    def text_stream(self):
        async def gen():
            for t in self._texts:
                yield t

        return gen()

    async def get_final_message(self):
        return self._final


class _StubStreamMessages:
    def __init__(self, texts, final):
        self.texts, self.final, self.kwargs = texts, final, {}

    def stream(self, **kwargs):
        self.kwargs = kwargs
        return _StubStream(self.texts, self.final)


def _final(stop_reason="end_turn"):
    from types import SimpleNamespace as NS

    return NS(
        stop_reason=stop_reason,
        stop_details=NS(category="cyber"),
        content=[NS(type="text", text="ab")],
        usage=NS(input_tokens=11, output_tokens=2, cache_read_input_tokens=5),
        model="claude-haiku-5-5",
    )


async def _provider_with(settings, texts, final):
    from types import SimpleNamespace as NS

    from app.llm.providers import AnthropicProvider

    settings.LLM_BASE_URL, settings.LLM_KEY = "https://relay.test", "test-not-a-real-key"
    provider = AnthropicProvider()
    stub = _StubStreamMessages(texts, final)
    provider._client = NS(messages=stub, beta=NS(messages=stub))
    return provider, stub


async def test_anthropic_provider_streams_text_and_usage(settings):
    provider, stub = await _provider_with(settings, ["a", "b"], _final())
    items = [
        x
        async for x in provider.stream(
            model="claude-haiku-5-5",
            system="s",
            messages=_user("你好"),
            max_tokens=100,
            thinking=False,
        )  # fmt: skip
    ]
    assert items[:2] == ["a", "b"]
    result = items[-1]
    assert isinstance(result, ProviderResult)
    assert (result.text, result.input_tokens, result.output_tokens) == ("ab", 16, 2)
    assert stub.kwargs["thinking"] == {"type": "disabled"}
    assert "output_config" not in stub.kwargs  # 不要结构化输出


async def test_anthropic_provider_stream_raises_on_refusal_with_usage(settings):
    provider, _ = await _provider_with(settings, ["a"], _final("refusal"))
    with pytest.raises(ProviderError) as info:
        async for _ in provider.stream(
            model="claude-haiku-5-5", system="", messages=_user("你好"), max_tokens=100
        ):
            pass
    assert (info.value.input_tokens, info.value.retryable) == (16, False)


async def test_warm_up_creates_the_provider_without_calling_it(monkeypatch):
    from app.llm import gateway, providers

    providers.set_provider(None)
    made = []
    monkeypatch.setattr(gateway, "get_provider", lambda: made.append(1) or providers.FakeProvider())
    await gateway.warm_up()
    assert made == [1]
