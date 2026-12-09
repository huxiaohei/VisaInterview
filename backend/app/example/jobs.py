"""后台任务。处理函数拿到的 db 由执行器提交；抛异常会回滚并重试（最多 3 次），
所以要能安全地重复执行。"""

import uuid

from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.files import read_file
from app.core.jobs import job
from app.core.notify import notify
from app.example.models import ExampleRun
from app.llm.gateway import FilePart, LLMError, LLMRequest, Message, TextPart, complete

SUMMARIZE_JOB = "example.summarize"  # 任务名：<模块>.<动作>


class Summary(BaseModel):
    """要模型返回的结构。网关会校验，不符合就重试。"""

    summary: str


async def mark_failed(db: AsyncSession, payload: dict, error: str) -> None:
    """任务重试到头仍失败时调用：把业务记录标为失败，否则页面会一直显示"处理中"。"""
    run = await db.get(ExampleRun, uuid.UUID(payload["run_id"]))
    if run is not None and run.status == "pending":
        run.status = "failed"


@job(SUMMARIZE_JOB, on_failed=mark_failed)
async def summarize(db: AsyncSession, payload: dict) -> None:
    run = await db.get(ExampleRun, uuid.UUID(payload["run_id"]))
    if run is None or run.status != "pending":
        return  # 已处理过（任务被重复执行时）
    file, data = await read_file(db, run.file_id)

    try:
        resp = await complete(
            db,
            LLMRequest(
                purpose=SUMMARIZE_JOB,  # purpose 与任务名一致，便于统计
                system="你是文件摘要助手。用一两句中文概括文件的内容。",
                messages=[
                    Message(
                        role="user",
                        parts=[
                            FilePart(data=data, content_type=file.content_type),
                            TextPart(text=f"请概括这份文件（文件名：{file.filename}）。"),
                        ],
                    )
                ],
                response_model=Summary,
                # 要把文件本身发给模型，无法脱敏，所以必须显式 allow_raw=True。
                # 只发文字时不要开：把证件号等放进 sensitive，由网关脱敏。
                allow_raw=True,
            ),
        )
    except LLMError:
        # 模型失败是业务结果：记下来让页面显示，不抛出（抛出会让整个任务重试）。
        run.status = "failed"
        return

    assert isinstance(resp.parsed, Summary)
    run.summary = resp.parsed.summary
    run.llm_call_id = resp.call_id
    run.status = "done"
    await notify(
        db,
        kind="example.done",  # kind：<模块>.<事件>
        title="示范任务已完成",
        body=f"《{file.filename}》的摘要已生成。",
        link="/example",
    )
