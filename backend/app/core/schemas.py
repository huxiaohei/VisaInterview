"""各模块共用的接口数据结构。"""

from pydantic import BaseModel


class Page[T](BaseModel):
    """列表接口统一返回 {items, total}。"""

    items: list[T]
    total: int
