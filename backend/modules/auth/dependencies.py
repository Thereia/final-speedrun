from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jose import JWTError

from modules.auth import BLACKLIST_KEY
from modules.auth import DELETED_USER_KEY
from modules.auth import PASSWORD_CHANGED_KEY
from modules.auth.jwt import decode_token
from storage.redis_client import get_redis

security = HTTPBearer(auto_error=True)


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


def _issued_before(payload: dict, changed_at: str) -> bool:
    iat = payload.get("iat")
    if iat is None:
        return True
    try:
        return float(iat) < float(changed_at)
    except (TypeError, ValueError):
        return True


async def check_account_state(redis, payload: dict) -> None:
    username = payload.get("sub")
    if not username:
        raise _unauthorized("Invalid payload")

    if await redis.exists(DELETED_USER_KEY.format(username=username)):
        raise _unauthorized("账号不存在")

    changed_at = await redis.get(PASSWORD_CHANGED_KEY.format(username=username))
    if changed_at is not None and _issued_before(payload, changed_at):
        raise _unauthorized("凭据已失效，请重新登录")


async def get_current_claims(
    credentials: HTTPAuthorizationCredentials = Depends(security),
) -> dict:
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

    await check_account_state(redis, payload)

    return payload


async def get_current_user(payload: dict = Depends(get_current_claims)) -> str:
    return payload["sub"]
