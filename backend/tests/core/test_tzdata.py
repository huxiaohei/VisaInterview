"""Windows 没有系统时区库，ZoneInfo("Asia/Shanghai") 要靠 tzdata 包，否则后端一启动就报错。"""

import importlib.util


def test_tzdata_installed():
    assert importlib.util.find_spec("tzdata") is not None, "缺 tzdata：Windows 上找不到时区"
