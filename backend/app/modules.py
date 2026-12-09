"""模块自动发现。

app/ 下每个子包就是一个模块。模块里有 models.py 就导入（登记数据表），有 jobs.py 就导入
（登记后台任务），有 router.py 且其中有名为 router 的 APIRouter，就由 create_app 挂到 /api 下。
新增模块不需要改任何共用文件。
"""

import importlib
import importlib.util
import pkgutil

from fastapi import APIRouter

_PARTS = ("models", "jobs", "router")


def _has(module_name: str) -> bool:
    return importlib.util.find_spec(module_name) is not None


def discover(package: str = "app") -> list[str]:
    """导入各模块的 models / jobs，返回已发现的模块名（按字母序）。"""
    pkg = importlib.import_module(package)
    found: list[str] = []
    for info in sorted(pkgutil.iter_modules(pkg.__path__), key=lambda i: i.name):
        if not info.ispkg:
            continue
        base = f"{package}.{info.name}"
        parts = [p for p in _PARTS if _has(f"{base}.{p}")]
        if not parts:
            continue
        for part in ("models", "jobs"):
            if part in parts:
                importlib.import_module(f"{base}.{part}")
        found.append(info.name)
    return found


def routers(package: str = "app") -> list[APIRouter]:
    """各模块 router.py 里名为 router 的 APIRouter。"""
    result: list[APIRouter] = []
    for name in discover(package):
        mod_name = f"{package}.{name}.router"
        if not _has(mod_name):
            continue
        router = getattr(importlib.import_module(mod_name), "router", None)
        if isinstance(router, APIRouter):
            result.append(router)
    return result
