"""模型网关：全系统唯一允许调用模型的地方。

    from app.llm.gateway import LLMRequest, Message, TextPart, complete

    resp = await complete(db, LLMRequest(
        purpose="precheck.wording_risk",          # "<模块>.<动作>"
        case_id=case.id,
        system="……",
        messages=[Message(role="user", parts=[TextPart(text="……")])],
        response_model=WordingRisk,               # 给了就要求结构化输出并校验
        sensitive={"passport_no": "E12345678"},   # 发出前换成 [[passport_no]]，返回前换回
    ))

网关负责：附加第 8 章行为约束、脱敏、失败重试 1 次、把每次尝试记入 llm_calls（费用、模型、
约束版本）。

对话里要人等着的调用另有三个参数：model_tier="fast"（快档模型，不先思考）、
timeout_seconds（单次尝试的时限，超时算一次失败）、retry=False（失败后不重试，马上抛 LLMError）。

边出边读用 stream：

    async with stream(db, req) as s:
        async for piece in s:        # 已还原的文字，按模型输出的顺序逐段给出
            ...
    s.response                       # 读完之后是完整结果（LLMResponse）

timeout_seconds 管整次调用（从发出到最后一段），不是每段之间。还没给出任何文字就失败时
按 retry 重试；已经给出文字之后失败就直接抛 LLMError（不重头再来）。
调用方中途不读了（break、被取消），这次调用记为失败。
流式不用结构化输出（那样字段顺序不由提示词决定）：格式靠提示词规定。给了 response_model 时，
读完后网关按它校验整段输出（放在 response.parsed），不合规算这次调用失败。
"""

import asyncio
import json
import logging
import re
import time
import uuid
from collections.abc import AsyncIterator
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.db import session_scope
from app.core.models import LLMCall
from app.llm.constraints import AI_CONSTRAINTS, CONSTRAINTS_VERSION
from app.llm.pricing import cost_usd
from app.llm.providers import (
    ProviderError,
    ProviderResult,
    get_provider,
    is_connection_error,
)
from app.llm.redact import StreamRestorer, redact, restore
from app.llm.types import FilePart, Message, TextPart

__all__ = [
    "FilePart",
    "LLMError",
    "LLMRequest",
    "LLMResponse",
    "LLMStream",
    "Message",
    "TextPart",
    "complete",
    "stream",
    "warm_up",
]

logger = logging.getLogger(__name__)

MAX_TRIES = 2  # 首次 + 重试 1 次


class LLMRequest(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    purpose: str  # "<模块>.<动作>"，用于统计和追溯
    case_id: uuid.UUID | None = None
    system: str = ""
    messages: list[Message]
    response_model: type[BaseModel] | None = None  # 给了就要求结构化输出并校验
    # default：一般的分析和生成。strong：明确需要更强模型的环节。
    # fast：对话里要人等着的调用——换成快档模型并关掉思考，快但判断力弱一些。
    model_tier: Literal["default", "strong", "fast"] = "default"
    sensitive: dict[str, str] = Field(default_factory=dict)  # 字段名 → 原值
    allow_raw: bool = False  # True 表示本次调用必须看到原值，不脱敏
    max_tokens: int = 16000
    # 单次尝试最多等多少秒；None 表示只受供应商自己的时限（180 秒）约束。
    # 超时算一次失败，照常记入 llm_calls，是否再试看 retry。
    timeout_seconds: float | None = Field(default=None, gt=0)
    # False：失败（含超时）后不重试，马上抛 LLMError。对话场景用，免得等两倍时间才轮到兜底。
    retry: bool = True


class LLMResponse(BaseModel):
    text: str
    parsed: BaseModel | None
    call_id: uuid.UUID
    model: str


class LLMError(Exception):
    """模型调用重试后仍失败（超时、报错、或输出不符合要求的结构）。

    connection=True 表示最后一次失败是连不上模型服务（网络断了、被拒绝连接、连接超时），
    调用方可以据此提示"检查网络"，或者过一会儿再试。
    """

    def __init__(self, message: str, *, connection: bool = False) -> None:
        super().__init__(message)
        self.connection = connection


class _BadOutput(Exception):
    pass


_FENCE = re.compile(r"^```[a-zA-Z]*\s*\n(.*)\n```\s*$", re.DOTALL)


def _load_json(text: str) -> Any:
    text = text.strip()
    if m := _FENCE.match(text):
        text = m.group(1).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError as e:
        raise _BadOutput(f"输出不是合法的 JSON（第 {e.lineno} 行第 {e.colno} 列）") from None


def _restore_deep(value: Any, sensitive: dict[str, str]) -> Any:
    if isinstance(value, str):
        return restore(value, sensitive)
    if isinstance(value, list):
        return [_restore_deep(v, sensitive) for v in value]
    if isinstance(value, dict):
        return {k: _restore_deep(v, sensitive) for k, v in value.items()}
    return value


def _parse(text: str, model: type[BaseModel], sensitive: dict[str, str]) -> BaseModel:
    data = _restore_deep(_load_json(text), sensitive)
    try:
        return model.model_validate(data)
    except ValidationError as e:
        # 不带输入值，避免把敏感内容写进错误记录
        problems = "；".join(
            f"{'.'.join(str(p) for p in err['loc']) or '(根)'}: {err['type']}"
            for err in e.errors(include_input=False, include_url=False)
        )
        raise _BadOutput(f"输出不符合要求的结构：{problems}") from None


async def _record(req: LLMRequest, provider: str, model: str, **fields: Any) -> uuid.UUID:
    """独立事务提交：调用方回滚也不丢。"""
    async with session_scope() as own:
        row = LLMCall(
            case_id=req.case_id,
            purpose=req.purpose,
            provider=provider,
            model=model,
            constraints_version=CONSTRAINTS_VERSION,
            **fields,
        )
        own.add(row)
    return row.id


def _scrub_secrets(text: str) -> str:
    """供应商的报错原文可能把请求用的密钥带回来。写进日志、llm_calls 和异常之前先去掉。"""
    secret = get_settings().LLM_KEY
    return text.replace(secret, "[密钥已隐去]") if secret else text


async def complete(db: AsyncSession, req: LLMRequest) -> LLMResponse:
    """调用模型。失败重试 1 次（req.retry=False 时不重试），仍失败抛 LLMError。

    db 是调用方的会话；调用记录用独立事务写入，不受调用方提交或回滚影响。
    """
    has_file = any(isinstance(p, FilePart) for m in req.messages for p in m.parts)
    if has_file and not req.allow_raw:
        raise ValueError("消息里有图片或 PDF 时无法脱敏，调用方必须显式声明 allow_raw=True")

    settings = get_settings()
    model = {
        "default": settings.LLM_DEFAULT_MODEL,
        "strong": settings.LLM_STRONG_MODEL,
        "fast": settings.LLM_FAST_MODEL,
    }[req.model_tier]
    sensitive = {} if req.allow_raw else req.sensitive

    system = AI_CONSTRAINTS + "\n\n" + redact(req.system, sensitive)
    messages = [
        Message(
            role=m.role,
            parts=[
                TextPart(text=redact(p.text, sensitive)) if isinstance(p, TextPart) else p
                for p in m.parts
            ],
        )
        for m in req.messages
    ]
    json_schema = req.response_model.model_json_schema() if req.response_model else None
    provider = get_provider()

    last_error = ""
    connection = False
    for attempt in range(1, (MAX_TRIES if req.retry else 1) + 1):
        started = time.monotonic()
        tokens = {"input_tokens": 0, "output_tokens": 0}
        served_model = model
        try:
            # timeout=None 时 wait_for 不设时限
            result = await asyncio.wait_for(
                provider.complete(
                    model=model,
                    system=system,
                    messages=messages,
                    json_schema=json_schema,
                    max_tokens=req.max_tokens,
                    thinking=req.model_tier != "fast",
                ),
                req.timeout_seconds,
            )
            tokens = {"input_tokens": result.input_tokens, "output_tokens": result.output_tokens}
            served_model = result.model or model
            parsed = (
                _parse(result.text, req.response_model, sensitive) if req.response_model else None
            )
        except Exception as exc:
            connection = is_connection_error(exc)
            if isinstance(exc, ProviderError):
                # 供应商已经处理并计费，只是回复不能用：用量照记
                tokens = {"input_tokens": exc.input_tokens, "output_tokens": exc.output_tokens}
                served_model = exc.model or model
            if isinstance(exc, _BadOutput):
                last_error = str(exc)
            elif (
                isinstance(exc, TimeoutError)
                and req.timeout_seconds is not None
                and (time.monotonic() - started >= req.timeout_seconds)
            ):
                # 被本次调用的时限掐断（用量拿不到，记 0）
                last_error = f"超过 {req.timeout_seconds:g} 秒没有返回"
            else:
                text = _scrub_secrets(f"{type(exc).__name__}: {exc}")
                last_error = redact(text, req.sensitive)[:2000]
            logger.warning("模型调用失败（%s，第 %d 次）：%s", req.purpose, attempt, last_error)
            await _record(
                req,
                provider.name,
                served_model,
                **tokens,
                cost_usd=cost_usd(served_model, **tokens),
                duration_ms=int((time.monotonic() - started) * 1000),
                ok=False,
                error=last_error,
            )
            if isinstance(exc, ProviderError) and not exc.retryable:
                break
            continue

        call_id = await _record(
            req,
            provider.name,
            served_model,
            **tokens,
            cost_usd=cost_usd(served_model, **tokens),
            duration_ms=int((time.monotonic() - started) * 1000),
            ok=True,
        )
        return LLMResponse(
            text=restore(result.text, sensitive),
            parsed=parsed,
            call_id=call_id,
            model=served_model,
        )

    raise LLMError(f"模型调用失败（{req.purpose}）：{last_error}", connection=connection)


# ---------- 流式 ----------


def stream(db: AsyncSession, req: LLMRequest) -> "LLMStream":
    """流式调用模型。用法见本文件开头。"""
    has_file = any(isinstance(p, FilePart) for m in req.messages for p in m.parts)
    if has_file and not req.allow_raw:
        raise ValueError("消息里有图片或 PDF 时无法脱敏，调用方必须显式声明 allow_raw=True")
    return LLMStream(req)


class LLMStream:
    """一次流式调用。async for 逐段拿到已还原的文字；正常读完后 response 是完整结果。

    要用 async with 包住（或读到底），这样中途不读了也能把这次调用记下来。
    """

    def __init__(self, req: LLMRequest) -> None:
        self.req = req
        self.response: LLMResponse | None = None
        self._gen: AsyncIterator[str] | None = None

    def __aiter__(self) -> AsyncIterator[str]:
        if self._gen is None:
            self._gen = self._run()
        return self._gen

    async def __aenter__(self) -> "LLMStream":
        return self

    async def __aexit__(self, *exc: object) -> None:
        if self._gen is not None:
            await self._gen.aclose()  # type: ignore[attr-defined]

    async def _run(self) -> AsyncIterator[str]:
        req = self.req
        settings = get_settings()
        model = {
            "default": settings.LLM_DEFAULT_MODEL,
            "strong": settings.LLM_STRONG_MODEL,
            "fast": settings.LLM_FAST_MODEL,
        }[req.model_tier]
        sensitive = {} if req.allow_raw else req.sensitive
        system = AI_CONSTRAINTS + "\n\n" + redact(req.system, sensitive)
        messages = [
            Message(
                role=m.role,
                parts=[
                    TextPart(text=redact(p.text, sensitive)) if isinstance(p, TextPart) else p
                    for p in m.parts
                ],
            )
            for m in req.messages
        ]
        provider = get_provider()

        last_error = ""
        connection = False
        for attempt in range(1, (MAX_TRIES if req.retry else 1) + 1):
            started = time.monotonic()
            deadline = None if req.timeout_seconds is None else started + req.timeout_seconds
            tokens = {"input_tokens": 0, "output_tokens": 0}
            served_model = model
            given = False  # 已经给出过文字
            restorer = StreamRestorer(sensitive)
            events = provider.stream(
                model=model,
                system=system,
                messages=messages,
                max_tokens=req.max_tokens,
                thinking=req.model_tier != "fast",
                example_schema=(
                    req.response_model.model_json_schema() if req.response_model else None
                ),
            )

            result: ProviderResult | None = None
            try:
                while True:
                    remaining = None if deadline is None else max(0.0, deadline - time.monotonic())
                    try:
                        item = await asyncio.wait_for(anext(events), remaining)
                    except StopAsyncIteration:
                        break
                    if isinstance(item, str):
                        piece = restorer.feed(item)
                        if piece:
                            given = True
                            yield piece
                    else:
                        result = item
                if result is None:
                    raise RuntimeError("供应商的流式输出没有给出最终结果")
                tokens = {
                    "input_tokens": result.input_tokens,
                    "output_tokens": result.output_tokens,
                }
                served_model = result.model or model
                rest = restorer.flush()
                if rest:
                    given = True
                    yield rest
                parsed = (
                    _parse(result.text, req.response_model, sensitive)
                    if req.response_model
                    else None
                )
            except (GeneratorExit, asyncio.CancelledError):
                # 调用方中途不读了：这次调用不算成功，照样记下（用量拿不到，记 0）
                await _close(events)
                await asyncio.shield(
                    _record_attempt(
                        req, provider.name, served_model, tokens, started, "调用方中途停止读取"
                    )
                )
                raise
            except Exception as exc:
                connection = is_connection_error(exc)
                await _close(events)
                if isinstance(exc, ProviderError):
                    tokens = {"input_tokens": exc.input_tokens, "output_tokens": exc.output_tokens}
                    served_model = exc.model or model
                if isinstance(exc, _BadOutput):
                    last_error = str(exc)
                elif (
                    isinstance(exc, TimeoutError)
                    and deadline is not None
                    and time.monotonic() >= deadline
                ):
                    last_error = f"超过 {req.timeout_seconds:g} 秒没有返回"
                else:
                    text = _scrub_secrets(f"{type(exc).__name__}: {exc}")
                    last_error = redact(text, req.sensitive)[:2000]
                logger.warning("模型调用失败（%s，第 %d 次）：%s", req.purpose, attempt, last_error)
                await _record_attempt(req, provider.name, served_model, tokens, started, last_error)
                if given or (isinstance(exc, ProviderError) and not exc.retryable):
                    break
                continue

            call_id = await _record_attempt(req, provider.name, served_model, tokens, started)
            self.response = LLMResponse(
                text=restore(result.text, sensitive),
                parsed=parsed,
                call_id=call_id,
                model=served_model,
            )
            return

        raise LLMError(f"模型调用失败（{req.purpose}）：{last_error}", connection=connection)


async def _record_attempt(
    req: LLMRequest,
    provider: str,
    model: str,
    tokens: dict[str, int],
    started: float,
    error: str | None = None,
) -> uuid.UUID:
    """记一次尝试。error 为 None 表示成功。"""
    fields: dict[str, Any] = {"ok": error is None}
    if error is not None:
        fields["error"] = error
    return await _record(
        req,
        provider,
        model,
        **tokens,
        cost_usd=cost_usd(model, **tokens),
        duration_ms=int((time.monotonic() - started) * 1000),
        **fields,
    )


async def _close(events: AsyncIterator) -> None:
    aclose = getattr(events, "aclose", None)
    if aclose is not None:
        try:
            await aclose()
        except Exception:  # 关不掉也不影响结果
            pass


async def warm_up() -> None:
    """提前把模型客户端准备好（不发请求）。第一次用时要导入 SDK，实测约 2 秒，而且是在
    timeout_seconds 管不到的地方；对话场景在开场时调一下，免得第一句决定多等这 2 秒。"""
    await asyncio.to_thread(get_provider)
