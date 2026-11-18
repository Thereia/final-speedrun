"""全局异常处理器：把 HTTPException / 参数校验失败 / 未捕获异常收敛成同一个响应体。

统一形状：{"code": <HTTP 状态码>, "message": <可展示文案>, "trace_id": <请求 id>}
前端只认这一个形状，报错时把 trace_id 抛给后端就能定位到具体请求。
"""

import logging

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

logger = logging.getLogger("error")


def _trace_id(request: Request) -> str:
    return getattr(request.state, "trace_id", "")


def _error_response(
    request: Request,
    status_code: int,
    content: dict,
    headers: dict | None = None,
) -> JSONResponse:
    """补 trace_id 字段与 X-Trace-Id 头。

    未捕获异常由 ServerErrorMiddleware 在最外层生成响应，那里碰不到
    RequestIDMiddleware，所以响应头得在这里补，前端才能拿到 trace_id。
    """
    trace_id = _trace_id(request)
    content["trace_id"] = trace_id
    merged_headers = dict(headers or {})
    if trace_id:
        merged_headers["X-Trace-Id"] = trace_id
    return JSONResponse(status_code=status_code, content=content, headers=merged_headers or None)


def setup_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(StarletteHTTPException)
    async def http_exception_handler(request: Request, exc: StarletteHTTPException):
        # 保留 exc.headers（例如 401 的 WWW-Authenticate），否则 OAuth2 客户端拿不到认证方案
        return _error_response(
            request,
            exc.status_code,
            {"code": exc.status_code, "message": exc.detail},
            headers=getattr(exc, "headers", None),
        )

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(request: Request, exc: RequestValidationError):
        return _error_response(
            request,
            422,
            {
                "code": 422,
                "message": "请求参数错误",
                # pydantic 的 ctx.error 里是异常对象，直接塞进 JSONResponse 会二次报错，
                # 统一转成字符串
                "detail": jsonable_encoder(exc.errors(), custom_encoder={BaseException: str}),
            },
        )

    @app.exception_handler(Exception)
    async def generic_exception_handler(request: Request, exc: Exception):
        # 堆栈只进日志；响应里不带异常细节，避免泄露数据库连接串、文件路径等
        logger.error("unhandled_exception trace_id=%s", _trace_id(request), exc_info=exc)
        return _error_response(request, 500, {"code": 500, "message": "服务器内部错误，请稍后重试（可凭 trace_id 查日志）"})
