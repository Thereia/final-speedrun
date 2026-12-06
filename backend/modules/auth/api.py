"""账号路由：注册 / 登录 / 登出 / 刷新 / 改密码 / 注销账号。

- 密码用 bcrypt 哈希落库
- access token 15 分钟、refresh token 7 天
- 登出把 access 与 refresh 的 jti 一并写入 Redis 黑名单，TTL = 各自剩余有效期
- 登录失败 5 次锁定 15 分钟（Redis 计数）
- 改密码写 pwd_changed 时刻，注销写 deleted_user 标记：账号级失效由
  auth.dependencies.check_account_state 在 access 依赖与 /refresh 两处统一拦截
"""
import time

from fastapi import APIRouter, Depends, HTTPException, status
from jose import JWTError
from pydantic import BaseModel, field_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from modules.auth import ACCOUNT_STATE_TTL
from modules.auth import BLACKLIST_KEY
from modules.auth import DELETED_USER_KEY
from modules.auth import LOGIN_FAIL_KEY
from modules.auth import LOGIN_FAIL_TTL
from modules.auth import PASSWORD_CHANGED_KEY
from modules.auth.dependencies import check_account_state, get_current_claims, get_current_user
from modules.auth.jwt import create_access_token, create_refresh_token, decode_token, seconds_until_expiry
from modules.auth.password import BCRYPT_MAX_BYTES, hash_password, verify_password
from cache.keys import PREFS_KEY
from modules.auth.account import account_service
from modules.files.service import file_service
from storage.database import get_session
from storage.models import User
from storage.redis_client import get_redis

router = APIRouter(prefix="/auth", tags=["auth"])

MAX_LOGIN_FAIL = 5
LOCKOUT_SECONDS = LOGIN_FAIL_TTL  # 15 分钟，与 cache.keys 的 LOGIN_FAIL_TTL 同源
USERNAME_MIN_LEN = 3
USERNAME_MAX_LEN = 50
PASSWORD_MIN_LEN = 8


# --------------------------------------------------------------- 请求/响应模型


def _validate_password(value: str) -> str:
    """注册与改密共用的新密码校验。"""
    if len(value) < PASSWORD_MIN_LEN:
        raise ValueError(f"password 至少 {PASSWORD_MIN_LEN} 位")
    # bcrypt 只吃前 72 字节，超长在这里挡掉，避免哈希阶段报 500
    if len(value.encode("utf-8")) > BCRYPT_MAX_BYTES:
        raise ValueError(f"password 不能超过 {BCRYPT_MAX_BYTES} 字节")
    return value


class RegisterRequest(BaseModel):
    username: str
    password: str

    @field_validator("username")
    @classmethod
    def _check_username(cls, v: str) -> str:
        if not USERNAME_MIN_LEN <= len(v) <= USERNAME_MAX_LEN:
            raise ValueError(f"username 长度 {USERNAME_MIN_LEN}-{USERNAME_MAX_LEN}")
        if not v.replace("_", "").replace("-", "").isalnum():
            raise ValueError("username 只允许字母数字下划线连字符")
        return v

    @field_validator("password")
    @classmethod
    def _check_password(cls, v: str) -> str:
        return _validate_password(v)


class ChangePasswordRequest(BaseModel):
    old_password: str
    new_password: str

    @field_validator("new_password")
    @classmethod
    def _check_new_password(cls, v: str) -> str:
        return _validate_password(v)


class DeleteAccountRequest(BaseModel):
    password: str


class LoginRequest(BaseModel):
    username: str
    password: str


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"


class RefreshRequest(BaseModel):
    refresh_token: str


# ------------------------------------------------------------------- 内部工具


def _issue_tokens(username: str) -> TokenResponse:
    access_token, _ = create_access_token(username)
    refresh_token, _ = create_refresh_token(username)
    return TokenResponse(access_token=access_token, refresh_token=refresh_token)


async def _blacklist_token(redis, payload: dict) -> None:
    """把 payload 的 jti 写进黑名单，TTL 取剩余有效期。"""
    jti = payload.get("jti")
    ttl = seconds_until_expiry(payload)
    if jti and ttl > 0:
        await redis.set(BLACKLIST_KEY.format(jti=jti), "1", ex=ttl)


async def _verify_user_password(username: str, password: str) -> None:
    """校验当前用户的密码，不对就 400。

    刻意不用 401：前端 axios 拦截器把 401 当成「凭据失效」去 refresh/登出，
    而这里只是表单里的旧密码输错，不该触发那条链路。
    """
    async with get_session() as session:
        user = (
            await session.execute(select(User).where(User.username == username))
        ).scalar_one_or_none()

    if user is None:
        # 正常到不了：能过鉴权说明账号标记还没生效，但会话可能刚好被注销
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="账号不存在")
    if not user.is_active or not verify_password(password, user.hashed_password):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="密码不正确")


_dummy_hash: str | None = None


def _verify_against_dummy(password: str) -> None:
    """用户不存在时也跑一次 bcrypt。

    否则"用户不存在"立刻返回、"密码错误"要等一次 bcrypt，攻击者能靠响应
    耗时枚举出哪些用户名已注册。哈希首次用到时才算，不拖慢进程启动。
    """
    global _dummy_hash
    if _dummy_hash is None:
        _dummy_hash = hash_password("timing-equalizer-dummy-password")
    verify_password(password, _dummy_hash)


# --------------------------------------------------------------------- 路由


@router.post("/register", response_model=TokenResponse, status_code=status.HTTP_201_CREATED)
async def register(req: RegisterRequest) -> TokenResponse:
    """注册并直接签发 token。"""
    try:
        async with get_session() as session:
            existing = await session.execute(select(User).where(User.username == req.username))
            if existing.scalar_one_or_none() is not None:
                raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="用户名已存在")
            session.add(
                User(username=req.username, hashed_password=hash_password(req.password))
            )
            await session.commit()
    except IntegrityError:
        # 并发注册同一用户名时由唯一索引兜底
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="用户名已存在")

    redis = await get_redis()
    # 同名重注册：不清这里的标记，新账号的 token 会被「账号不存在」直接拦下
    await redis.delete(DELETED_USER_KEY.format(username=req.username))

    return _issue_tokens(req.username)


@router.post("/login", response_model=TokenResponse)
async def login(req: LoginRequest) -> TokenResponse:
    """校验密码并签发 token；失败次数超限直接 429。"""
    redis = await get_redis()
    fail_key = LOGIN_FAIL_KEY.format(username=req.username)

    fail_count = await redis.get(fail_key)
    if fail_count is not None and int(fail_count) >= MAX_LOGIN_FAIL:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="登录失败次数过多，请 15 分钟后重试",
        )

    async with get_session() as session:
        result = await session.execute(select(User).where(User.username == req.username))
        user = result.scalar_one_or_none()

    if user is None:
        _verify_against_dummy(req.password)  # 抹平耗时差，防用户名枚举

    if user is None or not user.is_active or not verify_password(req.password, user.hashed_password):
        # 计数和 TTL 放进同一个 pipeline：任何一步失败都不会留永久锁
        async with redis.pipeline(transaction=False) as pipe:
            pipe.incr(fail_key)
            pipe.expire(fail_key, LOCKOUT_SECONDS)
            await pipe.execute()
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="用户名或密码错误",
        )

    await redis.delete(fail_key)  # 登录成功清除失败计数
    return _issue_tokens(req.username)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(
    req: RefreshRequest,
    claims: dict = Depends(get_current_claims),
    current_user: str = Depends(get_current_user),
) -> None:
    """登出：吊销当前 access token，并顺带吊销 body 里的 refresh token。

    header 必须带有效的 access token（登出已登出/已失效的 token 返回 401）；
    refresh token 已过期或不属于当前用户时按幂等处理，仍返回 204。
    """
    redis = await get_redis()
    await _blacklist_token(redis, claims)

    try:
        refresh_claims = decode_token(req.refresh_token)
    except JWTError:
        return

    # 只吊销属于当前用户的 refresh token，避免拿别人的 token 做越权吊销
    if refresh_claims.get("type") == "refresh" and refresh_claims.get("sub") == current_user:
        await _blacklist_token(redis, refresh_claims)


@router.post("/refresh", response_model=TokenResponse)
async def refresh_access_token(req: RefreshRequest) -> TokenResponse:
    """用 refresh token 换一对新 token（旧 refresh 不作废，靠登出黑名单兜底）。"""
    try:
        payload = decode_token(req.refresh_token)
    except JWTError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid refresh token"
        )

    if payload.get("type") != "refresh":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Wrong token type"
        )

    jti = payload.get("jti")
    username = payload.get("sub")
    if not jti or not username:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid payload"
        )

    redis = await get_redis()
    if await redis.exists(BLACKLIST_KEY.format(jti=jti)):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Token revoked")

    # 单 token 黑名单之外还要看账号状态：refresh 同样是凭据，不能绕过
    # 「删号 / 改密后旧 token 全部失效」这条线。
    await check_account_state(redis, payload)

    # 用户被删除或停用后不能再换发新 token
    async with get_session() as session:
        result = await session.execute(select(User).where(User.username == username))
        user = result.scalar_one_or_none()
    if user is None or not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="User not found or inactive"
        )

    return _issue_tokens(username)


@router.post("/password", status_code=status.HTTP_204_NO_CONTENT)
async def change_password(
    req: ChangePasswordRequest,
    current_user: str = Depends(get_current_user),
) -> None:
    """修改当前用户密码；成功后之前签发的所有 token 立即失效。

    「改完当前 token 也失效」是刻意的：写下的 pwd_changed 一定晚于本次请求
    token 的 iat，所以下一次请求就会 401，前端重新登录。不做例外，避免出现
    「同一个 token 既能改密又能继续用」的灰色地带。
    """
    await _verify_user_password(current_user, req.old_password)

    async with get_session() as session:
        user = (
            await session.execute(select(User).where(User.username == current_user))
        ).scalar_one_or_none()
        if user is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED, detail="账号不存在"
            )
        user.hashed_password = hash_password(req.new_password)

    redis = await get_redis()
    # 记录改密时刻而不是布尔标记：iat < 该时刻的 token 全部失效。
    # 用 time.time() 的浮点秒，同一秒内「先签发、后改密」也能分出先后。
    await redis.set(
        PASSWORD_CHANGED_KEY.format(username=current_user),
        time.time(),
        ex=ACCOUNT_STATE_TTL,
    )


@router.delete("/account", status_code=status.HTTP_204_NO_CONTENT)
async def delete_account(
    req: DeleteAccountRequest,
    current_user: str = Depends(get_current_user),
) -> None:
    """注销当前账号：库里的数据按序显式删除，随后清磁盘与 Redis。

    只按 JWT 里的 username 删，不接受任何来自请求体的用户名/用户 id。
    """
    await _verify_user_password(current_user, req.password)

    # 事务在 delete_account 返回时已经提交；磁盘删除放在提交之后，
    # 避免「库回滚了、文件已经没了」。
    file_paths = await account_service.delete_account(username=current_user)
    for path in file_paths:
        # 复用 file_service 的目录白名单：DB 里的 file_path 万一被写坏成任意
        # 路径，也不该让注销接口变成任意文件删除器；删失败只记日志。
        file_service._remove_stored_file(path)

    redis = await get_redis()
    # 偏好缓存与登录失败计数都按 username 存，账号没了就不该继续占着。
    await redis.delete(
        PREFS_KEY.format(user_id=current_user),
        LOGIN_FAIL_KEY.format(username=current_user),
    )
    # 标记存在期间，该用户名的旧 token（含 refresh）一律拒绝；
    # TTL 跟 refresh token 生命周期一致，同名重注册时由 /register 清掉。
    await redis.set(
        DELETED_USER_KEY.format(username=current_user), "1", ex=ACCOUNT_STATE_TTL
    )
