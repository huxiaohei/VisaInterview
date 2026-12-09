"""统一错误格式：所有错误响应体都是 {"code": str, "message": str}，message 用中文。"""

import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import DBAPIError
from starlette.exceptions import HTTPException as StarletteHTTPException

logger = logging.getLogger(__name__)


class AppError(Exception):
    def __init__(self, status_code: int, code: str, message: str):
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


def not_found(message: str = "资源不存在") -> AppError:
    return AppError(404, "not_found", message)


_HTTP_DEFAULTS = {
    400: ("bad_request", "请求不正确"),
    404: ("not_found", "接口不存在"),
    405: ("method_not_allowed", "不支持的请求方法"),
    413: ("file_too_large", "请求内容过大"),
}


def _body(code: str, message: str) -> dict:
    return {"code": code, "message": message}


def describe_exception(exc: BaseException) -> str:
    """可以安全写进日志和数据库的异常描述。

    数据库报错的原文可能带出数据（例如 invalid input syntax for type integer: "E12345678"），
    所以数据库异常只留类型和 SQL 语句（语句里是占位符，没有值）。
    """
    if isinstance(exc, DBAPIError):
        return f"{type(exc).__name__}（{type(exc.orig).__name__}）SQL: {exc.statement}"
    return f"{type(exc).__name__}: {exc}"


def log_exception(log: logging.Logger, message: str, exc: BaseException) -> None:
    """记录异常。数据库异常不打印原文和调用栈里的异常信息，其他异常照常带调用栈。"""
    if isinstance(exc, DBAPIError):
        log.error("%s：%s", message, describe_exception(exc))
    else:
        log.error(message, exc_info=exc)


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def _app_error(_: Request, exc: AppError):
        return JSONResponse(_body(exc.code, exc.message), status_code=exc.status_code)

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(_: Request, exc: StarletteHTTPException):
        code, message = _HTTP_DEFAULTS.get(exc.status_code, (f"http_{exc.status_code}", "请求失败"))
        return JSONResponse(_body(code, message), status_code=exc.status_code)

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_: Request, exc: RequestValidationError):
        fields = "、".join(
            ".".join(str(p) for p in e["loc"] if p not in ("body", "query", "path"))
            for e in exc.errors()
        )
        message = f"请求参数不正确：{fields}" if fields.strip("、") else "请求参数不正确"
        return JSONResponse(_body("validation_error", message), status_code=422)

    @app.exception_handler(Exception)
    async def _unexpected(_: Request, exc: Exception):
        log_exception(logger, "未处理的异常", exc)
        return JSONResponse(_body("internal_error", "服务器内部错误"), status_code=500)
