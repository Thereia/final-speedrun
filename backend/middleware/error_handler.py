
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
    trace_id = _trace_id(request)
    content["trace_id"] = trace_id
    merged_headers = dict(headers or {})
    if trace_id:
        merged_headers["X-Trace-Id"] = trace_id
    return JSONResponse(status_code=status_code, content=content, headers=merged_headers or None)


def setup_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(StarletteHTTPException)
    async def http_exception_handler(request: Request, exc: StarletteHTTPException):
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
                "detail": jsonable_encoder(exc.errors(), custom_encoder={BaseException: str}),
            },
        )

    @app.exception_handler(Exception)
    async def generic_exception_handler(request: Request, exc: Exception):
        logger.error("unhandled_exception trace_id=%s", _trace_id(request), exc_info=exc)
        return _error_response(request, 500, {"code": 500, "message": "服务器内部错误，请稍后重试（可凭 trace_id 查日志）"})
