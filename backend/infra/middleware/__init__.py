"""HTTP 中间件与全局异常处理。

挂载顺序有讲究：Starlette 的 `add_middleware` 是后来居上，最后 add 的在最外层。
推荐写法（见 main.py 的接线）：

    app.add_middleware(RateLimitMiddleware)   # 内层：先限流，超限不进业务
    app.add_middleware(RequestIDMiddleware)   # 外层：trace_id 要能被限流的 429 和全局异常读到
    setup_exception_handlers(app)             # 异常出口统一成 {code, message, trace_id}

CORS 如果要给 429 也带上跨域头，必须在最后 add（最外层）。
"""

from infra.middleware.error_handler import setup_exception_handlers
from infra.middleware.rate_limit import RateLimitMiddleware, resolve_rate_limit
from infra.middleware.request_id import RequestIDMiddleware

__all__ = [
    "RateLimitMiddleware",
    "RequestIDMiddleware",
    "resolve_rate_limit",
    "setup_exception_handlers",
]
