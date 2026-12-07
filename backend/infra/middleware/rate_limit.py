
import json
import logging
import time
from base64 import urlsafe_b64decode

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse

from infra.cache.keys import RATE_KEY, RATE_TTL
from config import is_local_mode
from storage.redis_client import get_redis

try:
    from jose import jwt as jose_jwt
except ModuleNotFoundError:  # pragma: no cover - 部署环境应当装有 python-jose
    jose_jwt = None

logger = logging.getLogger("rate_limit")

LOGIN_PATH = "/api/auth/login"
LOGIN_LIMIT = 20
USER_LIMIT = 60
ANON_LIMIT = 30
JWT_ALGORITHM = "HS256"


def _current_window() -> int:
    return int(time.time() // 60)


EXEMPT_PATHS = frozenset({"/api/health", "/api/runtime"})


def is_exempt_path(path: str) -> bool:
    return path.rstrip("/") in EXEMPT_PATHS


def _jwt_secret() -> str | None:
    try:
        from config import get_settings

        return getattr(get_settings(), "secret_key", None)
    except Exception as exc:
        logger.warning(
            "jwt_secret_unavailable error=%s",
            exc,
            exc_info=logger.isEnabledFor(logging.DEBUG),
        )
        return None


def _decode_sub(token: str, secret_key: str | None) -> str | None:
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

        if is_local_mode():
            return await call_next(request)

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
