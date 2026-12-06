"""FastAPI 鉴权依赖：从 Authorization: Bearer 解析当前用户。

get_current_claims 返回完整 payload（logout 需要 jti / exp 计算黑名单 TTL），
get_current_user 只返回用户名，供业务路由按需依赖。

除单个 token 的黑名单外，这里还做账号级失效检查（删号 / 改密码）。
`/refresh` 换发也要过同一道检查，所以逻辑集中在 check_account_state，
两个入口共用一份口径。
"""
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
    """token 是否签发于改密时刻之前。

    升级前签发的 token 没有 iat，无法证明它晚于改密：按失效处理。
    Redis 里的值被写坏时同理，fail closed——多要求一次登录，好过放行旧凭据。
    """
    iat = payload.get("iat")
    if iat is None:
        return True
    try:
        return float(iat) < float(changed_at)
    except (TypeError, ValueError):
        return True


async def check_account_state(redis, payload: dict) -> None:
    """账号级失效检查：已注销，或 token 早于最近一次改密。

    调用点：get_current_claims（所有需要登录的请求）与 /auth/refresh
    （refresh token 自己就是凭据，不能只靠 access 依赖拦）。
    """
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
    """校验 access token（签名 / 类型 / 黑名单 / 账号状态），返回 payload。"""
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

    # 账号整体失效（删号 / 改密）排在单 token 黑名单之后：黑名单管一个 jti，
    # 这里管这个用户名下所有已签发的 token。
    await check_account_state(redis, payload)

    return payload


async def get_current_user(payload: dict = Depends(get_current_claims)) -> str:
    """当前登录用户名。"""
    return payload["sub"]
