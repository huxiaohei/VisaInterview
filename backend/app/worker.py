"""后台任务进程：uv run python -m app.worker"""

import asyncio
import logging
import signal

from app.core.db import get_engine
from app.core.jobs import run_once
from app.modules import discover

logger = logging.getLogger("app.worker")
IDLE_SECONDS = 2


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    modules = discover()
    logger.info("worker 启动，已加载模块：%s", "、".join(modules))

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:
            # Windows 的事件循环不支持 add_signal_handler，退回到普通的信号处理函数
            signal.signal(sig, lambda *_: loop.call_soon_threadsafe(stop.set))

    while not stop.is_set():
        try:
            worked = await run_once()
        except Exception:
            logger.exception("取任务失败，稍后重试")
            worked = False
        if not worked:
            try:
                await asyncio.wait_for(stop.wait(), timeout=IDLE_SECONDS)
            except TimeoutError:
                pass
    await get_engine().dispose()
    logger.info("worker 已停止")


if __name__ == "__main__":
    asyncio.run(main())
