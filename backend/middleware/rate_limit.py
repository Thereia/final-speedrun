"""Redis 限流中间件：固定窗口计数（INCR + EXPIRE）。

窗口 = 自然分钟（epoch // 60），窗口号写进 key：跨分钟天然换桶，
EXPIRE 只是兜底清理，避免某个窗口的 key 长期残留。

分档：
- /api/auth/login  → IP 级 20 次/分钟（防撞库）
- 其余 /api/*      → 已登录按用户名 60 次/分钟，未登录按 IP 30 次/分钟

Redis 不可用时放行（fail-open）：限流是保护手段，不应该把 Redis 抖动放大成全站 5xx。
"""

import json
import logging
import time
from base64 import urlsafe_b64decode

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse

from cache.keys import RATE_KEY, RATE_TTL
from config import is_local_mode
from storage.redis_client import get_redis

try:  # 鉴权侧用 python-jose 签发 token；缺失时退化为不校验签名地读 payload
    from jose import jwt as jose_jwt
except ModuleNotFoundError:  # pragma: no cover - 部署环境应当装有 python-jose
    jose_jwt = None

logger = logging.getLogger("rate_limit")

LOGIN_PATH = "/api/auth/login"
LOGIN_LIMIT = 20  # 登录：IP 级
USER_LIMIT = 60  # 已登录：用户名级
ANON_LIMIT = 30  # 未登录：IP 级
JWT_ALGORITHM = "HS256"


def _current_window() -> int:
    return int(time.time() // 60)


# 探针路径白名单：部署平台的存活 / 就绪探针会高频打这些地址。
# 计入限流会让「服务被自己的限流判死」——探针收到 429，平台判定不健康并重启。
# 显式白名单而不是「跳过非业务路径」：宽口径会把将来的新探针路径一起放过。
EXEMPT_PATHS = frozenset({"/api/health", "/api/runtime"})


def is_exempt_path(path: str) -> bool:
    """是否为免限流路径。

    容忍一个尾斜杠：`/api/health/` 与 `/api/health` 视为同一条，
    否则探针换个写法就又回到 429。
    """
    return path.rstrip("/") in EXEMPT_PATHS


def _jwt_secret() -> str | None:
    """取 JWT 签名密钥；config 还没接入鉴权字段时返回 None。"""
    try:
        from config import get_settings

        return getattr(get_settings(), "secret_key", None)
    except Exception as exc:  # 配置不全（例如缺 .env）时仍然按 IP 限流
        logger.warning(
            "jwt_secret_unavailable error=%s",
            exc,
            exc_info=logger.isEnabledFor(logging.DEBUG),
        )
        return None


def _decode_sub(token: str, secret_key: str | None) -> str | None:
    """从 token 里取 sub。

    只用于限流分桶，鉴权仍由路由依赖负责，所以不校验 exp；
    有密钥时校验签名（签名不对的 token 不能换来更宽的额度）。
    """
    if secret_key and jose_jwt is not None:
        try:
            payload = jose_jwt.decode(
                token,
                secret_key,
                algorithms=[JWT_ALGORITHM],
                options={"verify_exp": False},
            )
        except Exception:
            return None
        return str(payload["sub"]) if payload.get("sub") else None

    # 没有密钥：不校验签名，只读 payload。伪造 sub 只能给自己换一个计数桶，
    # 换不到任何额外权限。
    try:
        segment = token.split(".")[1]
        payload = json.loads(urlsafe_b64decode(segment + "=" * (-len(segment) % 4)))
    except Exception:
        return None
    return str(payload["sub"]) if payload.get("sub") else None


def resolve_rate_limit(
    path: str,
    client_ip: str,
    authorization: str,
    *,
    secret_key: str | None = None,
) -> tuple[str, int]:
    """返回 (限流标识, 每分钟上限)。纯函数，便于不起 Redis 就测。"""
    if path == LOGIN_PATH:
        return client_ip, LOGIN_LIMIT

    scheme, _, token = authorization.partition(" ")
    sub = _decode_sub(token.strip(), secret_key) if scheme.lower() == "bearer" else None
    if sub:
        return sub, USER_LIMIT
    return client_ip, ANON_LIMIT


class RateLimitMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        path = request.url.path
        if not path.startswith("/api/"):
            return await call_next(request)

        # 本地形态不限流：单用户、本机，一个页面同时打十几个接口，30 次/分钟
        # 只会误伤自己（实测点几次刷新就 429，而且 429 打在 /api/runtime 上会让
        # 前端误以为「要登录」，界面来回跳）。
        if is_local_mode():
            return await call_next(request)

        # 探针不计数：健康检查被限流 = 平台判死并重启一个本来健康的服务；
        # /api/runtime 被限流 = 前端读不到运行形态，把本地形态误判成要登录。
        if is_exempt_path(path):
            return await call_next(request)

        client_ip = request.client.host if request.client else "unknown"
        identifier, limit = resolve_rate_limit(
            path,
            client_ip,
            request.headers.get("Authorization", ""),
            secret_key=_jwt_secret(),
        )
        key = RATE_KEY.format(user_id=identifier, window=_current_window())

        try:
            redis = await get_redis()
            count = await redis.incr(key)
            if count == 1:
                await redis.expire(key, RATE_TTL)
        except Exception as exc:
            # 默认只记一行：Redis 挂掉时每个请求都打完整堆栈会把日志冲没；
            # 调低到 DEBUG 才会带 traceback（排查中间件自身 bug 时用）
            logger.warning(
                "rate_limit_redis_unavailable error=%s",
                exc,
                exc_info=logger.isEnabledFor(logging.DEBUG),
            )
            return await call_next(request)

        if count > limit:
            trace_id = getattr(request.state, "trace_id", "")
            return JSONResponse(
                status_code=429,
                content={"code": 429, "message": "请求过于频繁", "trace_id": trace_id},
                headers={"X-Trace-Id": trace_id} if trace_id else None,
            )
        return await call_next(request)
