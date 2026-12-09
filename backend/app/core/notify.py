"""通知的唯一入口。任何模块要提醒使用者都调 notify，不要另建待办。

生成一条站内通知，显示在页面右上角的铃铛里。系统不分用户，所有通知大家都能看到。
以后加邮件、钉钉等渠道在这里加，调用方不用改。
"""

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.models import Notification


async def notify(
    db: AsyncSession,
    *,
    kind: str,
    title: str,
    body: str = "",
    link: str | None = None,
    case_id: uuid.UUID | None = None,
) -> Notification:
    """kind 约定为 "<模块>.<事件>"；link 是站内路径（如 "/cases/<id>"），点击通知时跳转。"""
    notification = Notification(kind=kind, title=title, body=body, link=link, case_id=case_id)
    db.add(notification)
    await db.flush()
    return notification
