"""手动检查真实模型是否接得通（需要设好 LLM_BASE_URL 和 LLM_KEY，会产生少量费用）。

    cd backend && LLM_PROVIDER=openai uv run python scripts/llm_smoke.py [图片或PDF路径]

依次做：一次文字调用、一次结构化输出调用、（给了文件路径时）一次带文件的调用。
"""

import asyncio
import mimetypes
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pydantic import BaseModel  # noqa: E402

from app.core.config import get_settings  # noqa: E402
from app.core.db import get_engine, session_scope  # noqa: E402
from app.llm.gateway import FilePart, LLMRequest, Message, TextPart, complete  # noqa: E402


class Described(BaseModel):
    summary: str
    language: str


async def main() -> None:
    if get_settings().LLM_PROVIDER == "fake":
        raise SystemExit("请设置 LLM_PROVIDER=anthropic 或 openai 后再运行")
    try:
        async with session_scope() as db:
            r = await complete(
                db,
                LLMRequest(
                    purpose="smoke.text",
                    messages=[
                        Message(role="user", parts=[TextPart(text="用一句话介绍 B-1 签证。")])
                    ],
                ),
            )
            print(f"[文字] {r.model}: {r.text}\n")

            r = await complete(
                db,
                LLMRequest(
                    purpose="smoke.structured",
                    response_model=Described,
                    messages=[
                        Message(
                            role="user",
                            parts=[TextPart(text="概括这句话并指出它的语言：I will attend CES.")],
                        )
                    ],
                ),
            )
            print(f"[结构化] {r.model}: {r.parsed}\n")

            if len(sys.argv) > 1:
                path = Path(sys.argv[1])
                content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
                r = await complete(
                    db,
                    LLMRequest(
                        purpose="smoke.file",
                        allow_raw=True,
                        model_tier="strong",
                        messages=[
                            Message(
                                role="user",
                                parts=[
                                    FilePart(data=path.read_bytes(), content_type=content_type),
                                    TextPart(text="这份文件是什么？用两句话说明。"),
                                ],
                            )
                        ],
                    ),
                )
                print(f"[文件] {r.model}: {r.text}\n")
    finally:
        await get_engine().dispose()


if __name__ == "__main__":
    asyncio.run(main())
