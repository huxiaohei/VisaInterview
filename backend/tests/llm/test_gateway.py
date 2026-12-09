import json
from decimal import Decimal

import pytest
from pydantic import BaseModel
from sqlalchemy import select

from app.core.db import session_scope
from app.core.models import LLMCall
from app.llm.constraints import AI_CONSTRAINTS, CONSTRAINTS_VERSION
from app.llm.gateway import (
    FilePart,
    LLMError,
    LLMRequest,
    Message,
    TextPart,
    complete,
)
from app.llm.pricing import PRICES, cost_usd
from app.llm.providers import FakeProvider, ProviderResult, get_provider
from tests.helpers import PDF_BYTES


class Verdict(BaseModel):
    level: str
    passport: str = ""


def _user(text: str) -> list[Message]:
    return [Message(role="user", parts=[TextPart(text=text)])]


def _ok(text: str = "好", i: int = 1, o: int = 1) -> ProviderResult:
    return ProviderResult(text=text, input_tokens=i, output_tokens=o)


req = LLMRequest(purpose="t.t", messages=_user("你好"))
req_with_model = LLMRequest(purpose="t.t", messages=_user("评估一下"), response_model=Verdict)


def test_constraints_quote_prd_chapter_8():
    for phrase in (
        "所有针对个案的结论都基于该个案已确认的材料，并能指出依据。",
        "改进建议只改进表达方式，不改变事实。",
        "预测或暗示过签概率。",
        "把出行目的包装成与实际不符的活动。",
    ):
        assert phrase in AI_CONSTRAINTS
    assert CONSTRAINTS_VERSION == "2026-12-07"


def test_pricing():
    assert cost_usd("unknown-model", 1000, 1000) == Decimal("0")
    model, (inp, out) = next(iter(PRICES.items()))
    assert cost_usd(model, 1_000_000, 2_000_000) == inp + 2 * out


def test_default_provider_in_tests_is_fake():
    assert isinstance(get_provider(), FakeProvider)


async def test_sensitive_values_never_reach_provider(db, fake_provider):
    fake_provider.queue(_ok("护照号是 [[passport_no]]", 10, 5))
    resp = await complete(
        db,
        LLMRequest(
            purpose="t.t",
            system="申请人护照 E12345678",
            sensitive={"passport_no": "E12345678"},
            messages=[
                Message(role="user", parts=[TextPart(text="我的护照 E12345678")]),
                Message(role="assistant", parts=[TextPart(text="收到 E12345678")]),
                Message(role="user", parts=[TextPart(text="再确认一下 E12345678")]),
            ],
        ),
    )
    assert "E12345678" not in json.dumps(fake_provider.calls[0], default=str)
    assert "[[passport_no]]" in json.dumps(fake_provider.calls[0], default=str)
    assert resp.text == "护照号是 E12345678"


async def test_allow_raw_sends_original_values(db, fake_provider):
    fake_provider.queue(_ok())
    await complete(
        db,
        LLMRequest(
            purpose="t.t", allow_raw=True, sensitive={"passport_no": "E12345678"},
            messages=_user("我的护照 E12345678"),
        ),
    )  # fmt: skip
    assert "E12345678" in json.dumps(fake_provider.calls[0], default=str)


async def test_constraints_are_prepended(db, fake_provider):
    fake_provider.queue(_ok())
    await complete(db, LLMRequest(purpose="t.t", system="你是预检助手", messages=_user("你好")))
    assert fake_provider.calls[0]["system"].startswith(AI_CONSTRAINTS)
    assert fake_provider.calls[0]["system"] == AI_CONSTRAINTS + "\n\n" + "你是预检助手"


async def test_file_part_requires_allow_raw(db, fake_provider):
    parts = [FilePart(data=PDF_BYTES, content_type="application/pdf"), TextPart(text="看看")]
    with pytest.raises(ValueError):
        await complete(db, LLMRequest(purpose="t.t", messages=[Message(role="user", parts=parts)]))
    assert fake_provider.calls == []
    fake_provider.queue(_ok())
    await complete(
        db,
        LLMRequest(purpose="t.t", allow_raw=True, messages=[Message(role="user", parts=parts)]),
    )
    sent = fake_provider.calls[0]["messages"][0].parts[0]
    assert sent.data == PDF_BYTES and sent.content_type == "application/pdf"


async def test_structured_output_is_parsed(db, fake_provider):
    fake_provider.queue(_ok('{"level": "high", "passport": "[[passport_no]]"}'))
    resp = await complete(
        db,
        req_with_model.model_copy(update={"sensitive": {"passport_no": 'E"12345678'}}),
    )
    assert resp.parsed == Verdict(level="high", passport='E"12345678')
    schema = fake_provider.calls[0]["json_schema"]
    assert schema["properties"]["level"]["type"] == "string"


async def test_structured_output_tolerates_code_fence(db, fake_provider):
    fake_provider.queue(_ok('```json\n{"level": "low"}\n```'))
    assert (await complete(db, req_with_model)).parsed == Verdict(level="low")


async def test_no_response_model_means_no_schema_and_no_parsed(db, fake_provider):
    fake_provider.queue(_ok("随便说说"))
    resp = await complete(db, req)
    assert resp.parsed is None and fake_provider.calls[0]["json_schema"] is None


async def test_invalid_structure_retries_once_then_raises(db, fake_provider):
    fake_provider.queue(_ok("不是 JSON"), _ok("还不是"))
    with pytest.raises(LLMError):
        await complete(db, req_with_model)
    rows = (await db.scalars(select(LLMCall))).all()
    assert len(rows) == 2 and not any(r.ok for r in rows)
    assert all(r.error and r.input_tokens == 1 for r in rows)
    assert len(fake_provider.calls) == 2


async def test_wrong_shape_json_retries_then_succeeds(db, fake_provider):
    fake_provider.queue(_ok('{"nope": 1}'), _ok('{"level": "medium"}'))
    assert (await complete(db, req_with_model)).parsed.level == "medium"
    rows = (await db.scalars(select(LLMCall).order_by(LLMCall.created_at))).all()
    assert [r.ok for r in rows] == [False, True]


async def test_provider_error_retries_once_then_succeeds(db, fake_provider):
    fake_provider.queue(TimeoutError("slow"), _ok("好"))
    resp = await complete(db, req)
    assert resp.text == "好"
    rows = (await db.scalars(select(LLMCall).order_by(LLMCall.created_at))).all()
    assert [r.ok for r in rows] == [False, True] and "slow" in rows[0].error
    assert resp.call_id == rows[1].id


async def test_provider_error_twice_raises_llm_error(db, fake_provider):
    fake_provider.queue(TimeoutError("slow"), RuntimeError("503"))
    with pytest.raises(LLMError):
        await complete(db, req)
    rows = (await db.scalars(select(LLMCall))).all()
    assert len(rows) == 2 and not any(r.ok for r in rows)


async def test_call_is_recorded_with_cost_case_and_version(db, fake_provider, make_case, settings):
    case = await make_case()
    fake_provider.queue(_ok("好", 1200, 340))
    resp = await complete(db, req.model_copy(update={"case_id": case.id}))
    row = (await db.scalars(select(LLMCall))).one()
    assert (row.case_id, row.purpose, row.constraints_version) == (
        case.id, "t.t", CONSTRAINTS_VERSION
    )  # fmt: skip
    assert (row.provider, row.model, row.ok) == ("fake", settings.LLM_DEFAULT_MODEL, True)
    assert (row.input_tokens, row.output_tokens) == (1200, 340)
    assert row.cost_usd == cost_usd(row.model, row.input_tokens, row.output_tokens) > 0
    assert row.duration_ms >= 0 and resp.model == row.model and resp.call_id == row.id


async def test_model_tier_maps_to_settings(db, fake_provider, settings):
    assert settings.LLM_DEFAULT_MODEL in PRICES and settings.LLM_STRONG_MODEL in PRICES
    fake_provider.queue(_ok(), _ok())
    await complete(db, req)
    await complete(db, req.model_copy(update={"model_tier": "strong"}))
    assert [c["model"] for c in fake_provider.calls] == [
        settings.LLM_DEFAULT_MODEL, settings.LLM_STRONG_MODEL
    ]  # fmt: skip


async def test_failed_call_record_survives_caller_rollback(fake_provider):
    fake_provider.queue(TimeoutError("slow"), TimeoutError("slow"))
    with pytest.raises(LLMError):
        async with session_scope() as caller:
            caller.add(LLMCall(purpose="caller.own", provider="x", model="x",
                               constraints_version="x", ok=True))  # fmt: skip
            await caller.flush()
            await complete(caller, req)
    async with session_scope() as check:
        rows = (await check.scalars(select(LLMCall))).all()
    assert sorted(r.purpose for r in rows) == ["t.t", "t.t"]  # 调用方自己的那条被回滚了


async def test_error_record_does_not_leak_sensitive_values(db, fake_provider):
    fake_provider.queue(_ok('{"level": 5, "passport": "[[p]]"}'), _ok('{"level": 5}'))
    with pytest.raises(LLMError) as e:
        await complete(db, req_with_model.model_copy(update={"sensitive": {"p": "E12345678"}}))
    rows = (await db.scalars(select(LLMCall))).all()
    assert all("E12345678" not in r.error for r in rows) and "E12345678" not in str(e.value)


async def test_fake_provider_without_queue_returns_schema_valid_output(db, fake_provider):
    resp = await complete(db, req_with_model)
    assert isinstance(resp.parsed, Verdict)
    assert (await complete(db, req)).text


# ---------- 评审后补充：失败调用的费用、不可重试的失败 ----------


async def test_provider_error_usage_is_recorded_and_not_retried_when_pointless(db, fake_provider):
    from app.llm.providers import ProviderError

    model = get_settings_model()
    fake_provider.queue(
        ProviderError("模型输出被 max_tokens 截断", input_tokens=1000, output_tokens=16000,
                      retryable=False),
        _ok("不该用到"),
    )  # fmt: skip
    with pytest.raises(LLMError):
        await complete(db, req)
    assert len(fake_provider.calls) == 1  # 同样的上限再试一次只会再截断一次
    async with session_scope() as s:
        call = (await s.scalars(select(LLMCall))).one()
    assert (call.ok, call.input_tokens, call.output_tokens) == (False, 1000, 16000)
    assert call.cost_usd == cost_usd(model, 1000, 16000) > 0


def get_settings_model() -> str:
    from app.core.config import get_settings

    return get_settings().LLM_DEFAULT_MODEL


class _StubMessages:
    def __init__(self, response):
        self._response = response

    async def create(self, **kwargs):
        return self._response


def _stub_response(stop_reason: str):
    from types import SimpleNamespace as NS

    return NS(
        stop_reason=stop_reason,
        stop_details=NS(category="cyber"),
        content=[NS(type="text", text="半截")],
        usage=NS(input_tokens=700, output_tokens=900),
        model="claude-opus-5-5",
    )


@pytest.mark.parametrize("stop_reason", ["max_tokens", "refusal"])
async def test_anthropic_provider_reports_usage_on_truncation_and_refusal(settings, stop_reason):
    from types import SimpleNamespace as NS

    from app.llm.providers import AnthropicProvider, ProviderError

    settings.LLM_BASE_URL, settings.LLM_KEY = "https://relay.test", "test-not-a-real-key"
    provider = AnthropicProvider()
    stub = _StubMessages(_stub_response(stop_reason))
    provider._client = NS(messages=stub, beta=NS(messages=stub))
    with pytest.raises(ProviderError) as info:
        await provider.complete(
            model="claude-opus-5-5", system="", messages=_user("你好"), json_schema=None,
            max_tokens=100,
        )  # fmt: skip
    err = info.value
    assert (err.input_tokens, err.output_tokens, err.retryable) == (700, 900, False)
    assert err.model == "claude-opus-5-5"


def test_anthropic_client_leaves_retrying_to_the_gateway(settings):
    from app.llm.providers import AnthropicProvider

    settings.LLM_BASE_URL, settings.LLM_KEY = "https://relay.test", "test-not-a-real-key"
    assert AnthropicProvider()._client.max_retries == 0


# ---------- 模型服务的地址和密钥：LLM_BASE_URL / LLM_KEY ----------

RELAY_KEY = "sk-test-relay-key-0123456789"


def test_settings_read_llm_config_from_environment(monkeypatch):
    from app.core.config import Settings

    monkeypatch.setenv("LLM_BASE_URL", "https://relay.test")
    monkeypatch.setenv("LLM_KEY", RELAY_KEY)
    monkeypatch.setenv("LLM_DEFAULT_MODEL", "some-model")
    monkeypatch.setenv("LLM_STRONG_MODEL", "some-strong-model")
    s = Settings()
    assert (s.LLM_BASE_URL, s.LLM_KEY) == ("https://relay.test", RELAY_KEY)
    assert (s.LLM_DEFAULT_MODEL, s.LLM_STRONG_MODEL) == ("some-model", "some-strong-model")
    assert not hasattr(s, "ANTHROPIC_API_KEY") and not hasattr(s, "AIHUBMIX_KEY")


def test_provider_uses_configured_address_and_key(settings):
    from app.llm.providers import AnthropicProvider

    settings.LLM_BASE_URL = "https://relay.test"
    settings.LLM_KEY = RELAY_KEY
    client = AnthropicProvider()._client
    assert str(client.base_url).rstrip("/") == "https://relay.test"
    assert client.api_key == RELAY_KEY


@pytest.mark.parametrize("base_url, key", [("", ""), ("https://relay.test", ""), ("", RELAY_KEY)])
def test_provider_refuses_to_start_without_address_and_key(settings, base_url, key):
    from app.llm.providers import AnthropicProvider

    settings.LLM_BASE_URL = base_url
    settings.LLM_KEY = key
    with pytest.raises(RuntimeError, match="LLM_BASE_URL.*LLM_KEY"):
        AnthropicProvider()


async def test_configured_models_are_the_ones_requested(db, fake_provider, settings):
    settings.LLM_DEFAULT_MODEL = "my-default"
    settings.LLM_STRONG_MODEL = "my-strong"
    await complete(db, req)
    await complete(db, LLMRequest(purpose="t.t", messages=_user("你好"), model_tier="strong"))
    assert [c["model"] for c in fake_provider.calls] == ["my-default", "my-strong"]


async def test_api_key_in_provider_error_never_reaches_records_or_logs(
    db, fake_provider, settings, caplog
):
    settings.LLM_KEY = RELAY_KEY
    boom = RuntimeError(f"401 Incorrect API key provided: {RELAY_KEY}. x-api-key: {RELAY_KEY}")
    fake_provider.queue(boom, boom)
    with pytest.raises(LLMError) as info:
        await complete(db, req)
    async with session_scope() as s:
        calls = (await s.scalars(select(LLMCall))).all()
    assert len(calls) == 2
    for call in calls:
        assert "401" in call.error and RELAY_KEY not in call.error
    assert RELAY_KEY not in str(info.value)
    assert RELAY_KEY not in caplog.text


# ---------- 快档、单次超时、关闭重试 ----------


async def test_fast_tier_uses_fast_model_without_thinking(db, fake_provider, settings):
    assert settings.LLM_FAST_MODEL == "claude-haiku-5-5" and settings.LLM_FAST_MODEL in PRICES
    fake_provider.queue(_ok(), _ok(), _ok())
    await complete(db, req.model_copy(update={"model_tier": "fast"}))
    await complete(db, req)
    await complete(db, req.model_copy(update={"model_tier": "strong"}))
    assert [(c["model"], c["thinking"]) for c in fake_provider.calls] == [
        (settings.LLM_FAST_MODEL, False),
        (settings.LLM_DEFAULT_MODEL, True),
        (settings.LLM_STRONG_MODEL, True),
    ]
    row = (await db.scalars(select(LLMCall).order_by(LLMCall.created_at))).first()
    assert row.model == settings.LLM_FAST_MODEL and row.cost_usd > 0


class _SlowProvider(FakeProvider):
    """每次调用先睡一会儿再答。"""

    def __init__(self, delay: float) -> None:
        super().__init__()
        self.delay = delay

    async def complete(self, **kwargs):
        import asyncio

        self.calls.append(kwargs)
        await asyncio.sleep(self.delay)
        return _ok("太晚了")


@pytest.fixture
def slow_provider():
    from app.llm import providers

    provider = _SlowProvider(delay=5)
    providers.set_provider(provider)
    yield provider
    providers.set_provider(None)


async def test_timeout_counts_as_failed_attempt_and_is_recorded(db, slow_provider):
    with pytest.raises(LLMError) as info:
        await complete(db, req.model_copy(update={"timeout_seconds": 0.05}))
    assert "0.05 秒" in str(info.value)
    assert len(slow_provider.calls) == 2  # 超时和别的失败一样，默认重试 1 次
    rows = (await db.scalars(select(LLMCall))).all()
    assert len(rows) == 2 and not any(r.ok for r in rows)
    assert all("超过 0.05 秒没有返回" in r.error and r.duration_ms < 2000 for r in rows)


async def test_retry_can_be_turned_off(db, fake_provider):
    fake_provider.queue(RuntimeError("503"), _ok("不该用到"))
    with pytest.raises(LLMError):
        await complete(db, req.model_copy(update={"retry": False}))
    assert len(fake_provider.calls) == 1
    rows = (await db.scalars(select(LLMCall))).all()
    assert len(rows) == 1 and not rows[0].ok


async def test_timeout_without_retry_fails_after_one_attempt(db, slow_provider):
    with pytest.raises(LLMError):
        await complete(db, req.model_copy(update={"timeout_seconds": 0.05, "retry": False}))
    assert len(slow_provider.calls) == 1
    assert len((await db.scalars(select(LLMCall))).all()) == 1


async def test_no_timeout_by_default(db, fake_provider):
    assert req.timeout_seconds is None and req.retry is True
    assert (await complete(db, req)).text


class _RecordingMessages:
    def __init__(self) -> None:
        self.kwargs: dict = {}

    async def create(self, **kwargs):
        self.kwargs = kwargs
        return _stub_response("end_turn")


async def _sent_params(settings, model: str, *, thinking: bool) -> dict:
    from types import SimpleNamespace as NS

    from app.llm.providers import AnthropicProvider

    settings.LLM_BASE_URL, settings.LLM_KEY = "https://relay.test", "test-not-a-real-key"
    provider = AnthropicProvider()
    stub = _RecordingMessages()
    provider._client = NS(messages=stub, beta=NS(messages=stub))
    await provider.complete(
        model=model, system="", messages=_user("你好"), json_schema=Verdict.model_json_schema(),
        max_tokens=100, thinking=thinking,
    )  # fmt: skip
    return stub.kwargs


async def test_anthropic_provider_turns_thinking_off_when_asked(settings):
    sent = await _sent_params(settings, "claude-haiku-5-5", thinking=False)
    assert sent["thinking"] == {"type": "disabled"}
    assert sent["output_config"]["format"]["type"] == "json_schema"  # 结构化输出不受影响
    assert "effort" not in sent["output_config"]


async def test_anthropic_provider_leaves_thinking_alone_by_default(settings):
    sent = await _sent_params(settings, "claude-haiku-5-5", thinking=True)
    assert "thinking" not in sent and "effort" not in sent["output_config"]


@pytest.mark.parametrize("model", ["claude-opus-5-5", "claude-sonnet-5-5", "claude-fable-5-2"])
async def test_models_that_cannot_disable_thinking_get_lowest_effort(settings, model):
    # 这几个模型发 thinking: disabled 会被拒（400），只能把推理强度调到最低
    sent = await _sent_params(settings, model, thinking=False)
    assert "thinking" not in sent
    assert sent["output_config"]["effort"] == "low"
    assert sent["output_config"]["format"]["type"] == "json_schema"
