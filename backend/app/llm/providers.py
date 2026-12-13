"""模型供应商。只有 app.llm.gateway 可以用这里的东西；其他模块一律调 gateway.complete。"""

import asyncio
import base64
import copy
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any, Protocol

from pydantic import BaseModel

from app.core.config import get_settings
from app.llm.types import FilePart, Message, TextPart


class ProviderResult(BaseModel):
    text: str
    input_tokens: int
    output_tokens: int
    model: str | None = None  # 实际提供回复的模型；与请求的不同时（如拒答后回退）才需要填


class ProviderError(Exception):
    """供应商已经给出回复、但回复不能用（拒答、被截断）。带上用量，失败的调用也要记费用。

    retryable=False 表示原样重试没有意义，网关不再重试。
    """

    def __init__(
        self,
        message: str,
        *,
        input_tokens: int = 0,
        output_tokens: int = 0,
        model: str | None = None,
        retryable: bool = True,
    ) -> None:
        super().__init__(message)
        self.input_tokens = input_tokens
        self.output_tokens = output_tokens
        self.model = model
        self.retryable = retryable


def is_connection_error(exc: BaseException) -> bool:
    """是不是连不上模型服务：网络断了、被拒绝连接、连接或读取超时。"""
    import httpx

    if isinstance(exc, (httpx.TransportError, ConnectionError)):
        return True
    try:
        import anthropic
    except ImportError:  # pragma: no cover
        return False
    # APITimeoutError 也是 APIConnectionError 的一种
    return isinstance(exc, anthropic.APIConnectionError)


class LLMProvider(Protocol):
    name: str

    async def complete(
        self,
        *,
        model: str,
        system: str,
        messages: list[Message],
        json_schema: dict | None,
        max_tokens: int,
        thinking: bool = True,
    ) -> ProviderResult: ...

    def stream(
        self,
        *,
        model: str,
        system: str,
        messages: list[Message],
        max_tokens: int,
        thinking: bool = True,
        example_schema: dict | None = None,
    ) -> AsyncIterator["str | ProviderResult"]:
        """流式输出：逐段给出文字（str），最后一项是 ProviderResult（全文和用量）。
        回复不能用（拒答、被截断）时在最后抛 ProviderError。不用结构化输出：
        example_schema 只给假供应商造示例用，真实供应商不理会它。"""
        ...


# ---------- Anthropic ----------

_IMAGE_TYPES = {"image/jpeg", "image/png", "image/gif", "image/webp"}
# 这些模型可能因安全分类器拒答（stop_reason="refusal"）；打开服务端回退，由 API 换模型重试。
_FALLBACK_MODELS = {"claude-opus-5-5", "claude-fable-5-2", "claude-sonnet-5-5"}
_FALLBACK_BETA = "server-side-fallback-2026-07-01"
# 这些模型不接受 thinking: disabled（返回 400）。要它们少想，只能把推理强度调到最低。
_ALWAYS_THINKING_MODELS = {"claude-opus-5-5", "claude-fable-5-2", "claude-sonnet-5-5"}


def _strict_schema(schema: dict) -> dict:
    """结构化输出要求每个对象都写明 additionalProperties: false。"""
    schema = copy.deepcopy(schema)

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            if node.get("type") == "object" or "properties" in node:
                node["additionalProperties"] = False
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(schema)
    return schema


def _content_block(part: TextPart | FilePart) -> dict:
    if isinstance(part, TextPart):
        return {"type": "text", "text": part.text}
    data = base64.standard_b64encode(part.data).decode("ascii")
    source = {"type": "base64", "media_type": part.content_type, "data": data}
    if part.content_type == "application/pdf":
        return {"type": "document", "source": source}
    if part.content_type in _IMAGE_TYPES:
        return {"type": "image", "source": source}
    raise ValueError(f"模型不支持这种文件类型：{part.content_type}（只支持图片和 PDF）")


class AnthropicProvider:
    name = "anthropic"

    def __init__(self) -> None:
        import anthropic

        settings = get_settings()
        # 重试只由网关做（1 次），SDK 自己不重试：这样 llm_calls 里每一行对应一次真实请求，
        # 最坏耗时 2 × 180 秒，低于后台任务的时限。
        common: dict[str, Any] = {"timeout": 180.0, "max_retries": 0}
        if not (settings.LLM_BASE_URL and settings.LLM_KEY):
            raise RuntimeError("LLM_PROVIDER=anthropic 时必须同时设置 LLM_BASE_URL 和 LLM_KEY")
        # 模型服务（目前是中转站 aihubmix）提供 Claude 原生接口，SDK 只需换地址和密钥。
        self._client = anthropic.AsyncAnthropic(
            base_url=settings.LLM_BASE_URL, api_key=settings.LLM_KEY, **common
        )

    @staticmethod
    def _params(
        *,
        model: str,
        system: str,
        messages: list[Message],
        json_schema: dict | None,
        max_tokens: int,
        thinking: bool,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {
            "model": model,
            "max_tokens": max_tokens,
            "system": system,
            "messages": [
                {
                    "role": m.role,
                    # 文件放在文字前面
                    "content": [
                        _content_block(p)
                        for p in sorted(m.parts, key=lambda p: isinstance(p, TextPart))
                    ],
                }
                for m in messages
            ],
        }
        output_config: dict[str, Any] = {}
        if json_schema is not None:
            output_config["format"] = {"type": "json_schema", "schema": _strict_schema(json_schema)}
        if not thinking:
            # 快档：不先思考，直接答。2026-12-08 经中转站实测 claude-haiku-5-5：
            # 不关时回复带 thinking 块、中位数 2.7 秒；关掉后没有 thinking 块、约 2.1 秒。
            if model in _ALWAYS_THINKING_MODELS:
                output_config["effort"] = "low"
            else:
                params["thinking"] = {"type": "disabled"}
        if output_config:
            params["output_config"] = output_config
        return params

    async def complete(
        self,
        *,
        model: str,
        system: str,
        messages: list[Message],
        json_schema: dict | None,
        max_tokens: int,
        thinking: bool = True,
    ) -> ProviderResult:
        params = self._params(
            model=model,
            system=system,
            messages=messages,
            json_schema=json_schema,
            max_tokens=max_tokens,
            thinking=thinking,
        )
        if model in _FALLBACK_MODELS:
            response = await self._client.beta.messages.create(
                **params, betas=[_FALLBACK_BETA], fallbacks="default"
            )
        else:
            response = await self._client.messages.create(**params)

        return _result(response)

    async def stream(
        self,
        *,
        model: str,
        system: str,
        messages: list[Message],
        max_tokens: int,
        thinking: bool = True,
        example_schema: dict | None = None,  # 只给假供应商用
    ) -> AsyncIterator[str | ProviderResult]:
        params = self._params(
            model=model,
            system=system,
            messages=messages,
            json_schema=None,
            max_tokens=max_tokens,
            thinking=thinking,
        )
        if model in _FALLBACK_MODELS:
            manager = self._client.beta.messages.stream(
                **params, betas=[_FALLBACK_BETA], fallbacks="default"
            )
        else:
            manager = self._client.messages.stream(**params)
        async with manager as events:
            async for text in events.text_stream:
                if text:
                    yield text
            response = await events.get_final_message()
        yield _result(response)


def _result(response: Any) -> ProviderResult:
    """从完整的回复里取出文字和用量；拒答、被截断时抛 ProviderError（带用量）。"""
    usage = response.usage
    input_tokens = (
        usage.input_tokens
        + (getattr(usage, "cache_creation_input_tokens", 0) or 0)
        + (getattr(usage, "cache_read_input_tokens", 0) or 0)
    )
    used = {
        "input_tokens": input_tokens,
        "output_tokens": usage.output_tokens,
        "model": response.model,
    }
    # 这两种情况已经产生费用，原样重试也只会得到同样的结果。
    if response.stop_reason == "refusal":
        category = getattr(response.stop_details, "category", None)
        raise ProviderError(
            f"模型拒绝了这次请求（类别：{category or '未说明'}）", **used, retryable=False
        )
    if response.stop_reason == "max_tokens":
        raise ProviderError("模型输出被 max_tokens 截断", **used, retryable=False)
    text = "".join(block.text for block in response.content if block.type == "text")
    return ProviderResult(
        text=text,
        input_tokens=input_tokens,
        output_tokens=usage.output_tokens,
        model=response.model,
    )


# ---------- 假供应商 ----------


def _example_for(schema: dict, root: dict | None = None) -> Any:
    """按 JSON Schema 造一个能通过校验的最小示例。"""
    root = root or schema
    if "$ref" in schema:
        target = root
        for key in schema["$ref"].lstrip("#/").split("/"):
            target = target[key]
        return _example_for(target, root)
    if "default" in schema:
        return schema["default"]
    if "enum" in schema:
        return schema["enum"][0]
    if "const" in schema:
        return schema["const"]
    for key in ("anyOf", "oneOf"):
        if key in schema:
            return _example_for(schema[key][0], root)
    kind = schema.get("type")
    if kind == "object" or "properties" in schema:
        required = schema.get("required", [])
        return {k: _example_for(v, root) for k, v in schema.get("properties", {}).items()
                if k in required}  # fmt: skip
    if kind == "array":
        return []
    if kind == "integer":
        return 0
    if kind == "number":
        return 0.0
    if kind == "boolean":
        return False
    if kind == "null":
        return None
    return "（假模型）示例内容"


@dataclass
class FakeStream:
    """测试用：预置一次流式回复。parts 里的 str 依次给出；Exception 到那一步时抛出；
    float 表示在那里停这么多秒。每段之前另外等 delay 秒。也可以给 complete 用（拼成整段）。"""

    parts: list[str | Exception | float]
    delay: float = 0.0
    input_tokens: int = 100
    output_tokens: int = 50
    model: str | None = field(default=None)

    def text(self) -> str:
        return "".join(p for p in self.parts if isinstance(p, str))


FAKE_STREAM_CHUNK = 4  # 预置的整段回复流式给出时，每段几个字


class FakeProvider:
    """LLM_PROVIDER=fake 时使用，不联网。

    测试里用 queue() 预置回复（ProviderResult 或 FakeStream）或异常，按顺序消耗；
    队列空了就返回固定内容（要求结构化输出时返回一个符合结构的最小示例），
    本机没有密钥也能把流程走通。
    complete 和 stream 共用一个队列。
    """

    name = "fake"

    def __init__(self) -> None:
        self._queue: list[ProviderResult | FakeStream | Exception] = []
        self.calls: list[dict] = []  # 记录每次收到的参数，供断言

    def queue(self, *results: ProviderResult | FakeStream | Exception) -> None:
        self._queue.extend(results)

    async def complete(
        self,
        *,
        model: str,
        system: str,
        messages: list[Message],
        json_schema: dict | None,
        max_tokens: int,
        thinking: bool = True,
    ) -> ProviderResult:
        self.calls.append(
            {
                "thinking": thinking,
                "model": model,
                "system": system,
                "messages": messages,
                "json_schema": json_schema,
                "max_tokens": max_tokens,
            }
        )
        if self._queue:
            item = self._queue.pop(0)
            if isinstance(item, Exception):
                raise item
            if isinstance(item, FakeStream):
                for part in item.parts:
                    if isinstance(part, Exception):
                        raise part
                return ProviderResult(
                    text=item.text(),
                    input_tokens=item.input_tokens,
                    output_tokens=item.output_tokens,
                    model=item.model,
                )
            return item
        if json_schema is not None:
            import json

            text = json.dumps(_example_for(json_schema), ensure_ascii=False)
        else:
            text = "（假模型）这是一条固定回复。配置 LLM_PROVIDER=anthropic 后会调用真实模型。"
        return ProviderResult(text=text, input_tokens=100, output_tokens=50)

    async def stream(
        self,
        *,
        model: str,
        system: str,
        messages: list[Message],
        max_tokens: int,
        thinking: bool = True,
        example_schema: dict | None = None,
    ) -> AsyncIterator[str | ProviderResult]:
        self.calls.append(
            {
                "stream": True,
                "thinking": thinking,
                "model": model,
                "system": system,
                "messages": messages,
                "json_schema": None,  # 流式不用结构化输出
                "example_schema": example_schema,
                "max_tokens": max_tokens,
            }
        )
        item: ProviderResult | FakeStream | Exception
        if self._queue:
            item = self._queue.pop(0)
        elif example_schema is not None:
            # 和 complete 一样：要求 JSON 时给一个符合结构的最小示例（按结构里的字段顺序）
            import json

            item = ProviderResult(
                text=json.dumps(_example_for(example_schema), ensure_ascii=False),
                input_tokens=100,
                output_tokens=50,
            )
        else:
            item = ProviderResult(
                text="（假模型）这是一条固定回复。配置 LLM_PROVIDER=anthropic 后会调用真实模型。",
                input_tokens=100,
                output_tokens=50,
            )
        if isinstance(item, Exception):
            raise item
        if isinstance(item, ProviderResult):
            text = item.text
            item = FakeStream(
                [text[i : i + FAKE_STREAM_CHUNK] for i in range(0, len(text), FAKE_STREAM_CHUNK)],
                input_tokens=item.input_tokens,
                output_tokens=item.output_tokens,
                model=item.model,
            )
        for part in item.parts:
            if item.delay:
                await asyncio.sleep(item.delay)
            if isinstance(part, float):
                await asyncio.sleep(part)
                continue
            if isinstance(part, Exception):
                raise part
            yield part
        yield ProviderResult(
            text=item.text(),
            input_tokens=item.input_tokens,
            output_tokens=item.output_tokens,
            model=item.model,
        )


_provider: LLMProvider | None = None


def get_provider() -> LLMProvider:
    global _provider
    if _provider is None:
        kind = get_settings().LLM_PROVIDER
        if kind == "fake":
            _provider = FakeProvider()
        elif kind == "anthropic":
            _provider = AnthropicProvider()
        elif kind == "openai":
            # 在这里才导入：openai_provider 要用本文件里的东西
            from app.llm.openai_provider import OpenAIProvider

            _provider = OpenAIProvider()
        else:
            raise ValueError(f"未知的 LLM_PROVIDER：{kind}")
    return _provider


def set_provider(provider: LLMProvider | None) -> None:
    """测试用：换上指定的供应商；传 None 恢复按配置创建。"""
    global _provider
    _provider = provider
