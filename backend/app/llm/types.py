"""消息结构。供应商实现和网关共用；调用方从 app.llm.gateway 导入即可。"""

from typing import Literal

from pydantic import BaseModel


class TextPart(BaseModel):
    text: str


class FilePart(BaseModel):
    """图片（JPG、PNG）或 PDF。"""

    data: bytes
    content_type: str


class Message(BaseModel):
    role: Literal["user", "assistant"]
    parts: list[TextPart | FilePart]
