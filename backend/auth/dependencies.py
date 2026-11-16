"""FastAPI 鉴权依赖：从 Authorization: Bearer 解析当前用户。

get_current_claims 返回完整 payload（logout 需要 jti / exp 计算黑名单 TTL），
get_current_user 只返回用户名，供业务路由按需依赖。
"""
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jose import JWTError

from auth import BLACKLIST_KEY
from auth.jwt import decode_token
from storage.redis_client import get_redis

security = HTTPBearer(auto_error=True)


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


async def get_current_claims(
    credentials: HTTPAuthorizationCredentials = Depends(security),
) -> dict:
    """校验 access token（签名 / 类型 / 黑名单），返回 payload。"""
    try:
        payload = decode_token(credentials.credentials)
    except JWTError:
        raise _unauthorized("Invalid token")

    if payload.get("type") != "access":
        raise _unauthorized("Wrong token type")

    jti = payload.get("jti")
    if not jti:
        raise _unauthorized("Invalid payload")

    redis = await get_redis()
    if await redis.exists(BLACKLIST_KEY.format(jti=jti)):
        raise _unauthorized("Token revoked")

    if not payload.get("sub"):
        raise _unauthorized("Invalid payload")

    return payload


async def get_current_user(payload: dict = Depends(get_current_claims)) -> str:
    """当前登录用户名。"""
    return payload["sub"]
