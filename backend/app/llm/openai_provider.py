"""OpenAI 格式（Chat Completions）的供应商。只有 app.llm.gateway 可以用。

这是各家都支持的通用格式：OpenAI 官方、DeepSeek、各种中转站、本地的 Ollama 等。
格式统一，但各家支持的参数不一样，所以这里的做法是"先按最好的方式发，对方不认再退一步"：
对方返回 400 时按 _STEPS 的顺序退让一项重发，行得通的退法按模型记住，下次不再试错。

对方不一定能读 PDF，所以 PDF 一律在本地逐页转成图片再发。
"""

import asyncio
import base64
import io
import json
import re
from collections.abc import AsyncIterator
from typing import Any

import httpx

from app.core.config import get_settings
from app.llm.providers import (
    _IMAGE_TYPES,
    ProviderError,
    ProviderResult,
    _strict_schema,
)
from app.llm.types import FilePart, Message, TextPart

# PDF 最多发多少页、按多大的倍数渲染（1 倍是 72 DPI，2 倍约 144 DPI，小字也看得清）
PDF_MAX_PAGES = 20
PDF_SCALE = 2.0

# 可以退让的地方，按尝试的先后排。每项：名字、对方报错里可能出现的字样。
_STEPS: list[tuple[str, tuple[str, ...]]] = [
    # 结构化输出：JSON Schema → 只要求"输出 JSON"（格式写进提示词）→ 只靠提示词
    ("json_schema", ("json_schema", "response_format")),
    ("json_object", ("response_format", "json_object")),
    # 不要思考：reasoning_effort=none → low → 不带这个参数
    ("reasoning_none", ("reasoning",)),
    ("reasoning_effort", ("reasoning",)),
    # 流式时要用量
    ("stream_usage", ("stream_options",)),
    # 输出上限的参数名：新的 max_completion_tokens → 旧的 max_tokens
    ("max_completion_tokens", ("max_completion_tokens", "max_tokens")),
]

_FENCE = re.compile(r"^\s*```(?:json)?\s*\n(.*?)\n?```\s*$", re.DOTALL)


def _render_pdf(data: bytes) -> tuple[list[bytes], int]:
    """把 PDF 的前 PDF_MAX_PAGES 页各转成一张 JPEG。返回（图片列表，总页数）。"""
    import pypdfium2 as pdfium

    pdf = pdfium.PdfDocument(data)
    try:
        total = len(pdf)
        images: list[bytes] = []
        for index in range(min(total, PDF_MAX_PAGES)):
            page = pdf[index]
            bitmap = page.render(scale=PDF_SCALE)
            out = io.BytesIO()
            bitmap.to_pil().convert("RGB").save(out, format="JPEG", quality=85)
            images.append(out.getvalue())
            bitmap.close()
            page.close()
        return images, total
    finally:
        pdf.close()


def _image_block(data: bytes, content_type: str) -> dict:
    encoded = base64.standard_b64encode(data).decode("ascii")
    return {"type": "image_url", "image_url": {"url": f"data:{content_type};base64,{encoded}"}}


async def _content(parts: list[TextPart | FilePart]) -> list[dict]:
    """一条消息的内容。文件放在文字前面。"""
    blocks: list[dict] = []
    for part in sorted(parts, key=lambda p: isinstance(p, TextPart)):
        if isinstance(part, TextPart):
            blocks.append({"type": "text", "text": part.text})
        elif part.content_type in _IMAGE_TYPES:
            blocks.append(_image_block(part.data, part.content_type))
        elif part.content_type == "application/pdf":
            images, total = await asyncio.to_thread(_render_pdf, part.data)
            blocks.extend(_image_block(image, "image/jpeg") for image in images)
            if total > len(images):
                note = f"（上面这份 PDF 共 {total} 页，只发送了前 {len(images)} 页。）"
                blocks.append({"type": "text", "text": note})
        else:
            raise ValueError(f"模型不支持这种文件类型：{part.content_type}（只支持图片和 PDF）")
    return blocks


def _schema_instruction(schema: dict) -> str:
    return (
        "\n\n只输出一个 JSON 对象，不要输出别的文字，不要用代码块包起来。"
        "它必须符合下面的 JSON Schema：\n" + json.dumps(schema, ensure_ascii=False)
    )


def _error_text(response: httpx.Response) -> str:
    """对方报错里给人看的那句话，截短。"""
    try:
        error = response.json().get("error")
        message = error.get("message") if isinstance(error, dict) else error
    except (ValueError, AttributeError):
        message = None
    return str(message or response.text)[:300]


class OpenAIProvider:
    name = "openai"

    def __init__(self, transport: httpx.AsyncBaseTransport | None = None) -> None:
        settings = get_settings()
        if not (settings.LLM_BASE_URL and settings.LLM_KEY):
            raise RuntimeError("LLM_PROVIDER=openai 时必须同时设置 LLM_BASE_URL 和 LLM_KEY")
        base = settings.LLM_BASE_URL.rstrip("/")
        if base.endswith("/v1"):  # 约定是不带 /v1 的站点根地址，带了也认
            base = base[: -len("/v1")]
        self._url = f"{base}/v1/chat/completions"
        # 和 Anthropic 那边一样：单次最多等 180 秒，重试只由网关做。
        self._client = httpx.AsyncClient(
            timeout=180.0,
            headers={"Authorization": f"Bearer {settings.LLM_KEY}"},
            transport=transport,
        )
        # 模型 → 已经确认要退让的项
        self._relaxed: dict[str, frozenset[str]] = {}

    @staticmethod
    def _steps_for(json_schema: dict | None, thinking: bool, streaming: bool) -> list[str]:
        """这次请求用得上的退让项。"""
        names = ["max_completion_tokens"]
        if json_schema is not None:
            names += ["json_schema", "json_object"]
        if not thinking:
            names += ["reasoning_none", "reasoning_effort"]
        if streaming:
            names.append("stream_usage")
        return [name for name, _ in _STEPS if name in names]

    @staticmethod
    def _next_step(available: list[str], relaxed: frozenset[str], error: str) -> str | None:
        """对方不认这次请求时，下一步退哪一项。优先退报错里点了名的。"""
        candidates = []
        for name in available:
            if name in relaxed:
                continue
            # 后一级要等前一级退过才轮得到
            if name == "json_object" and "json_schema" not in relaxed:
                continue
            if name == "reasoning_effort" and "reasoning_none" not in relaxed:
                continue
            candidates.append(name)
        if not candidates:
            return None
        lowered = error.lower()
        keywords = dict(_STEPS)
        for name in candidates:
            if any(word in lowered for word in keywords[name]):
                return name
        return candidates[0]

    @staticmethod
    def _body(
        *,
        model: str,
        system: str,
        content: list[list[dict]],
        roles: list[str],
        json_schema: dict | None,
        max_tokens: int,
        thinking: bool,
        streaming: bool,
        relaxed: frozenset[str],
    ) -> dict[str, Any]:
        if json_schema is not None and "json_schema" in relaxed:
            system += _schema_instruction(json_schema)
        messages: list[dict[str, Any]] = []
        if system:
            messages.append({"role": "system", "content": system})
        messages += [{"role": r, "content": c} for r, c in zip(roles, content, strict=True)]

        body: dict[str, Any] = {"model": model, "messages": messages}
        limit = "max_tokens" if "max_completion_tokens" in relaxed else "max_completion_tokens"
        body[limit] = max_tokens
        if json_schema is not None:
            if "json_schema" not in relaxed:
                body["response_format"] = {
                    "type": "json_schema",
                    "json_schema": {"name": "result", "schema": _strict_schema(json_schema)},
                }
            elif "json_object" not in relaxed:
                body["response_format"] = {"type": "json_object"}
        if not thinking and "reasoning_effort" not in relaxed:
            body["reasoning_effort"] = "low" if "reasoning_none" in relaxed else "none"
        if streaming:
            body["stream"] = True
            if "stream_usage" not in relaxed:
                body["stream_options"] = {"include_usage": True}
        return body

    @staticmethod
    def _finish(
        *,
        text: str,
        finish_reason: str | None,
        refusal: str | None,
        usage: dict | None,
        model: str | None,
        wants_json: bool,
    ) -> ProviderResult:
        """取出文字和用量；拒答、被截断时抛 ProviderError（带用量）。"""
        usage = usage or {}
        used = {
            "input_tokens": int(usage.get("prompt_tokens") or 0),
            "output_tokens": int(usage.get("completion_tokens") or 0),
            "model": model,
        }
        # 这几种情况已经产生费用，原样重试也只会得到同样的结果。
        if refusal or finish_reason == "content_filter":
            raise ProviderError("模型拒绝了这次请求", **used, retryable=False)
        if finish_reason == "length":
            raise ProviderError("模型输出被 max_tokens 截断", **used, retryable=False)
        if wants_json and (fenced := _FENCE.match(text)):
            text = fenced.group(1)
        return ProviderResult(text=text, **used)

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
        content = [await _content(m.parts) for m in messages]
        roles = [m.role for m in messages]
        available = self._steps_for(json_schema, thinking, streaming=False)
        relaxed = self._relaxed.get(model, frozenset())
        while True:
            body = self._body(
                model=model,
                system=system,
                content=content,
                roles=roles,
                json_schema=json_schema,
                max_tokens=max_tokens,
                thinking=thinking,
                streaming=False,
                relaxed=relaxed,
            )
            response = await self._client.post(self._url, json=body)
            if response.status_code in (400, 422):
                error = _error_text(response)
                step = self._next_step(available, relaxed, error)
                if step is not None:
                    relaxed = relaxed | {step}
                    continue
            if response.status_code != 200:
                raise RuntimeError(f"模型服务返回 {response.status_code}：{_error_text(response)}")
            break
        self._relaxed[model] = self._relaxed.get(model, frozenset()) | relaxed

        data = response.json()
        choice = (data.get("choices") or [{}])[0]
        message = choice.get("message") or {}
        return self._finish(
            text=message.get("content") or "",
            finish_reason=choice.get("finish_reason"),
            refusal=message.get("refusal"),
            usage=data.get("usage"),
            model=data.get("model"),
            wants_json=json_schema is not None,
        )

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
        content = [await _content(m.parts) for m in messages]
        roles = [m.role for m in messages]
        available = self._steps_for(None, thinking, streaming=True)
        relaxed = self._relaxed.get(model, frozenset())
        while True:
            body = self._body(
                model=model,
                system=system,
                content=content,
                roles=roles,
                json_schema=None,
                max_tokens=max_tokens,
                thinking=thinking,
                streaming=True,
                relaxed=relaxed,
            )
            async with self._client.stream("POST", self._url, json=body) as response:
                if response.status_code != 200:
                    await response.aread()
                    error = _error_text(response)
                    step = (
                        self._next_step(available, relaxed, error)
                        if response.status_code in (400, 422)
                        else None
                    )
                    if step is not None:
                        relaxed = relaxed | {step}
                        continue
                    raise RuntimeError(f"模型服务返回 {response.status_code}：{error}")
                self._relaxed[model] = self._relaxed.get(model, frozenset()) | relaxed

                pieces: list[str] = []
                finish_reason: str | None = None
                refusal: str | None = None
                usage: dict | None = None
                served: str | None = None
                async for line in response.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    payload = line[len("data:") :].strip()
                    if payload == "[DONE]":
                        break
                    try:
                        event = json.loads(payload)
                    except ValueError:
                        continue
                    served = event.get("model") or served
                    usage = event.get("usage") or usage
                    for choice in event.get("choices") or []:
                        delta = choice.get("delta") or {}
                        finish_reason = choice.get("finish_reason") or finish_reason
                        refusal = delta.get("refusal") or refusal
                        if text := delta.get("content"):
                            pieces.append(text)
                            yield text
            yield self._finish(
                text="".join(pieces),
                finish_reason=finish_reason,
                refusal=refusal,
                usage=usage,
                model=served,
                wants_json=False,
            )
            return
