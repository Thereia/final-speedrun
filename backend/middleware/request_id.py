"""trace_id 中间件：给每个请求分配 trace_id，并输出一行 JSON 访问日志。

trace_id 同时写进 request.state（异常处理器、业务日志都从这里拿）和响应头
X-Trace-Id（前端 / 网关报错时凭它可以找回这条请求的全部日志）。

日志只记方法、路径、状态码、耗时，Authorization / Cookie / 请求体一律不落盘。
"""

import json
import logging
import time
import uuid

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request

logger = logging.getLogger("access")

# uvicorn 只配置自己的 logger，应用侧没有 root handler 时 logging 会静默丢弃 INFO，
# 访问日志等于不存在。仅在完全没人配 handler 时补一个 stderr 输出。
if not logger.handlers and not logging.getLogger().handlers:
    _handler = logging.StreamHandler()
    _handler.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(_handler)
    logger.setLevel(logging.INFO)


class RequestIDMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        trace_id = str(uuid.uuid4())
        request.state.trace_id = trace_id
        start = time.perf_counter()

        try:
            response = await call_next(request)
        except Exception:
            # 未处理异常由 ServerErrorMiddleware 兜底生成响应，这里补一条访问日志，
            # 保证崩溃的请求在 access 日志里也有 trace_id 可查。
            logger.info(
                json.dumps(
                    {
                        "trace_id": trace_id,
                        "method": request.method,
                        "path": str(request.url.path),
                        "status_code": 500,
                        "latency_ms": int((time.perf_counter() - start) * 1000),
                    },
                    ensure_ascii=False,
                )
            )
            raise

        logger.info(
            json.dumps(
                {
                    "trace_id": trace_id,
                    "method": request.method,
                    "path": str(request.url.path),
                    "status_code": response.status_code,
                    "latency_ms": int((time.perf_counter() - start) * 1000),
                },
                ensure_ascii=False,
            )
        )
        response.headers["X-Trace-Id"] = trace_id
        return response
