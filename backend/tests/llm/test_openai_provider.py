"""OpenAI 格式（Chat Completions）的供应商。不联网：用 httpx.MockTransport 假装对方的服务。"""

import base64
import json

import httpx
import pytest

from app.llm.providers import ProviderError, ProviderResult, get_provider, set_provider
from app.llm.types import FilePart, Message, TextPart
from tests.helpers import PNG_BYTES

SCHEMA = {
    "type": "object",
    "properties": {"summary": {"type": "string"}},
    "required": ["summary"],
}


def _reply(text="好的", finish="stop", usage=(12, 3), refusal=None, model="m-1"):
    return httpx.Response(
        200,
        json={
            "model": model,
            "choices": [
                {
                    "message": {"role": "assistant", "content": text, "refusal": refusal},
                    "finish_reason": finish,
                }
            ],
            "usage": {"prompt_tokens": usage[0], "completion_tokens": usage[1]},
        },
    )


def _bad(message):
    return httpx.Response(400, json={"error": {"message": message}})


class Server:
    """按顺序给出预置的回复，记下每次收到的请求。"""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.requests: list[httpx.Request] = []
        self.bodies: list[dict] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        self.bodies.append(json.loads(request.content))
        return self.responses.pop(0)


def _provider(settings, *responses):
    from app.llm.openai_provider import OpenAIProvider

    settings.LLM_BASE_URL, settings.LLM_KEY = "https://api.test", "test-not-a-real-key"
    server = Server(*responses)
    return OpenAIProvider(transport=httpx.MockTransport(server)), server


def _user(*parts):
    return [Message(role="user", parts=[*parts])]


async def _complete(provider, parts=None, **kwargs):
    kwargs.setdefault("json_schema", None)
    return await provider.complete(
        model="m-1",
        system="系统提示",
        messages=_user(*(parts or [TextPart(text="你好")])),
        max_tokens=500,
        **kwargs,
    )


def _pdf(pages: int) -> bytes:
    from fpdf import FPDF

    pdf = FPDF()
    for i in range(pages):
        pdf.add_page()
        pdf.set_font("helvetica", size=24)
        pdf.cell(text=f"page {i + 1}")
    return bytes(pdf.output())


async def test_complete_sends_chat_completions_request_and_reads_usage(settings):
    provider, server = _provider(settings, _reply("你好啊", usage=(12, 3)))
    result = await _complete(provider)

    request, body = server.requests[0], server.bodies[0]
    assert str(request.url) == "https://api.test/v1/chat/completions"
    assert request.headers["authorization"] == "Bearer test-not-a-real-key"
    assert body["model"] == "m-1"
    assert body["messages"][0] == {"role": "system", "content": "系统提示"}
    assert body["messages"][1] == {"role": "user", "content": [{"type": "text", "text": "你好"}]}
    assert body["max_completion_tokens"] == 500
    assert "response_format" not in body and "reasoning_effort" not in body
    assert (result.text, result.input_tokens, result.output_tokens) == ("你好啊", 12, 3)
    assert result.model == "m-1"


async def test_base_url_may_already_end_with_v1(settings):
    from app.llm.openai_provider import OpenAIProvider

    settings.LLM_BASE_URL, settings.LLM_KEY = "https://api.test/v1/", "test-not-a-real-key"
    server = Server(_reply())
    provider = OpenAIProvider(transport=httpx.MockTransport(server))
    await _complete(provider)
    assert str(server.requests[0].url) == "https://api.test/v1/chat/completions"


async def test_image_goes_as_data_url_before_the_text(settings):
    provider, server = _provider(settings, _reply())
    await _complete(
        provider, [TextPart(text="这是什么"), FilePart(data=PNG_BYTES, content_type="image/png")]
    )
    content = server.bodies[0]["messages"][1]["content"]
    assert [c["type"] for c in content] == ["image_url", "text"]
    expected = "data:image/png;base64," + base64.standard_b64encode(PNG_BYTES).decode()
    assert content[0]["image_url"]["url"] == expected


async def test_pdf_is_rendered_to_one_image_per_page(settings):
    provider, server = _provider(settings, _reply())
    await _complete(
        provider,
        [FilePart(data=_pdf(2), content_type="application/pdf"), TextPart(text="读一下")],
    )
    content = server.bodies[0]["messages"][1]["content"]
    assert [c["type"] for c in content] == ["image_url", "image_url", "text"]
    raw = base64.standard_b64decode(content[0]["image_url"]["url"].split(",", 1)[1])
    assert content[0]["image_url"]["url"].startswith("data:image/jpeg;base64,")
    assert raw[:3] == b"\xff\xd8\xff"  # 确实是 JPEG


async def test_long_pdf_is_cut_and_the_model_is_told(settings, monkeypatch):
    from app.llm import openai_provider

    monkeypatch.setattr(openai_provider, "PDF_MAX_PAGES", 2)
    provider, server = _provider(settings, _reply())
    await _complete(
        provider, [FilePart(data=_pdf(3), content_type="application/pdf"), TextPart(text="读")]
    )
    content = server.bodies[0]["messages"][1]["content"]
    assert [c["type"] for c in content] == ["image_url", "image_url", "text", "text"]
    assert "共 3 页" in content[2]["text"] and "前 2 页" in content[2]["text"]


async def test_unsupported_file_type_is_rejected(settings):
    provider, _ = _provider(settings)
    with pytest.raises(ValueError, match="只支持图片和 PDF"):
        await _complete(provider, [FilePart(data=b"x", content_type="application/msword")])


async def test_json_schema_is_requested_as_response_format(settings):
    provider, server = _provider(settings, _reply('{"summary": "行"}'))
    result = await _complete(provider, json_schema=SCHEMA)
    fmt = server.bodies[0]["response_format"]
    assert fmt["type"] == "json_schema"
    assert fmt["json_schema"]["schema"]["additionalProperties"] is False
    assert fmt["json_schema"]["schema"]["properties"] == SCHEMA["properties"]
    assert result.text == '{"summary": "行"}'


async def test_falls_back_to_json_object_then_prompt_only_and_remembers(settings):
    provider, server = _provider(
        settings,
        _bad("response_format.type json_schema is not supported"),
        _bad("response_format is not supported by this model"),
        _reply('```json\n{"summary": "行"}\n```'),
        _reply('{"summary": "第二次"}'),
    )
    result = await _complete(provider, json_schema=SCHEMA)

    assert server.bodies[1]["response_format"] == {"type": "json_object"}
    assert "response_format" not in server.bodies[2]
    # 退回之后，格式要求写进系统提示词里
    for body in server.bodies[1:3]:
        system = body["messages"][0]["content"]
        assert "系统提示" in system and '"summary"' in system and "JSON" in system
    assert result.text == '{"summary": "行"}'  # 去掉了代码块的围栏

    # 同一个模型下次直接用上次行得通的方式，不再试错
    await _complete(provider, json_schema=SCHEMA)
    assert "response_format" not in server.bodies[3]
    assert len(server.bodies) == 4


async def test_thinking_off_asks_for_no_reasoning_and_steps_down_when_refused(settings):
    provider, server = _provider(
        settings,
        _bad("Unsupported value: 'reasoning_effort' does not support 'none'"),
        _bad("Unrecognized request argument supplied: reasoning_effort"),
        _reply(),
    )
    await _complete(provider, thinking=False)
    assert [b.get("reasoning_effort") for b in server.bodies] == ["none", "low", None]


async def test_old_style_max_tokens_when_new_name_is_refused(settings):
    provider, server = _provider(
        settings, _bad("Unknown parameter: max_completion_tokens"), _reply()
    )
    await _complete(provider)
    assert "max_completion_tokens" not in server.bodies[1]
    assert server.bodies[1]["max_tokens"] == 500


async def test_bad_request_that_no_step_down_fixes_is_raised(settings):
    provider, server = _provider(settings, _bad("某个别的错误"), _bad("某个别的错误"))
    with pytest.raises(Exception, match="400"):
        await _complete(provider)
    # 普通请求只有"max_tokens 换名字"这一步可退
    assert len(server.bodies) == 2

    # 没成功，就不记住这次试过的退法
    server.responses.append(_reply())
    await _complete(provider)
    assert "max_completion_tokens" in server.bodies[-1]


async def test_server_error_is_raised_with_status(settings):
    provider, _ = _provider(settings, httpx.Response(503, text="upstream down"))
    with pytest.raises(Exception, match="503"):
        await _complete(provider)


@pytest.mark.parametrize(
    "reply",
    [
        _reply("半截", finish="length"),
        _reply("", finish="content_filter"),
        _reply(None, refusal="我不能帮这个忙"),
    ],
)
async def test_truncated_or_refused_reply_reports_usage_and_is_not_retryable(settings, reply):
    provider, _ = _provider(settings, reply)
    with pytest.raises(ProviderError) as info:
        await _complete(provider)
    assert (info.value.input_tokens, info.value.output_tokens) == (12, 3)
    assert info.value.retryable is False


def _sse(*events: dict | str) -> httpx.Response:
    lines = []
    for event in events:
        data = event if isinstance(event, str) else json.dumps(event, ensure_ascii=False)
        lines.append(f"data: {data}\n\n")
    return httpx.Response(
        200, content="".join(lines).encode(), headers={"content-type": "text/event-stream"}
    )


def _delta(text=None, finish=None):
    return {"model": "m-1", "choices": [{"delta": {"content": text}, "finish_reason": finish}]}


_USAGE = {"choices": [], "usage": {"prompt_tokens": 20, "completion_tokens": 4}}


async def _stream(provider, **kwargs):
    return [
        x
        async for x in provider.stream(
            model="m-1", system="s", messages=_user(TextPart(text="你好")), max_tokens=100, **kwargs
        )
    ]


async def test_stream_yields_text_then_result_with_usage(settings):
    provider, server = _provider(
        settings, _sse(_delta("你"), _delta("好"), _delta(None, "stop"), _USAGE, "[DONE]")
    )
    items = await _stream(provider, thinking=False)

    assert items[:2] == ["你", "好"]
    result = items[-1]
    assert isinstance(result, ProviderResult)
    assert (result.text, result.input_tokens, result.output_tokens) == ("你好", 20, 4)
    body = server.bodies[0]
    assert body["stream"] is True and body["stream_options"] == {"include_usage": True}
    assert body["reasoning_effort"] == "none"
    assert "response_format" not in body


async def test_stream_steps_down_before_any_text_is_given(settings):
    provider, server = _provider(
        settings,
        _bad("stream_options is not supported"),
        _sse(_delta("好"), _delta(None, "stop"), "[DONE]"),
    )
    items = await _stream(provider)
    assert "stream_options" not in server.bodies[1]
    assert items[0] == "好"
    assert (items[-1].input_tokens, items[-1].output_tokens) == (0, 0)  # 对方没报用量


async def test_stream_raises_when_truncated(settings):
    provider, _ = _provider(settings, _sse(_delta("半"), _delta(None, "length"), _USAGE, "[DONE]"))
    with pytest.raises(ProviderError) as info:
        await _stream(provider)
    assert (info.value.input_tokens, info.value.retryable) == (20, False)


def test_get_provider_picks_openai_by_config(settings):
    from app.llm.openai_provider import OpenAIProvider

    settings.LLM_PROVIDER = "openai"
    settings.LLM_BASE_URL, settings.LLM_KEY = "https://api.test", "test-not-a-real-key"
    set_provider(None)
    try:
        assert isinstance(get_provider(), OpenAIProvider)
    finally:
        set_provider(None)


def test_openai_provider_needs_base_url_and_key(settings):
    from app.llm.openai_provider import OpenAIProvider

    settings.LLM_BASE_URL, settings.LLM_KEY = "https://api.test", ""
    with pytest.raises(RuntimeError, match="LLM_BASE_URL 和 LLM_KEY"):
        OpenAIProvider()
