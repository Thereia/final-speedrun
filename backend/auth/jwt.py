"""JWT 签发与校验。

- access token 短期（15 分钟），type=access
- refresh token 长期（7 天），type=refresh
- 每个 token 带唯一 jti，登出时按 jti 写 Redis 黑名单
"""
import uuid
from datetime import datetime, timedelta, timezone

from jose import jwt

from config import get_settings

ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = 15
REFRESH_TOKEN_EXPIRE_DAYS = 7

settings = get_settings()


def _create_token(username: str, token_type: str, expires_delta: timedelta) -> tuple[str, str]:
    """签发 token，返回 (token, jti)。"""
    jti = str(uuid.uuid4())
    issued_at = datetime.now(timezone.utc)
    payload = {
        "sub": username,
        "jti": jti,
        "type": token_type,
        # iat 用带小数的 epoch 秒，而不是 jose 对 datetime 自动取的整秒：
        # 「改密码后旧 token 全部失效」靠 iat < pwd_changed 判断，改密与签发
        # 完全可能落在同一秒，整秒精度会让刚签发（或刚改密前签发）的 token
        # 无法区分先后。NumericDate 允许非整数，jose 解码后仍是 float。
        "iat": issued_at.timestamp(),
        "exp": issued_at + expires_delta,
    }
    token = jwt.encode(payload, settings.secret_key, algorithm=ALGORITHM)
    return token, jti


def create_access_token(username: str) -> tuple[str, str]:
    """签发 access token，返回 (token, jti)。"""
    return _create_token(username, "access", timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES))


def create_refresh_token(username: str) -> tuple[str, str]:
    """签发 refresh token，返回 (token, jti)。"""
    return _create_token(username, "refresh", timedelta(days=REFRESH_TOKEN_EXPIRE_DAYS))


def decode_token(token: str) -> dict:
    """解码并校验签名与过期时间，失败抛 jose.JWTError。"""
    return jwt.decode(token, settings.secret_key, algorithms=[ALGORITHM])


def seconds_until_expiry(payload: dict) -> int:
    """payload 的剩余有效秒数（下取整，最小 0）。

    用作黑名单 key 的 Redis TTL：token 过期后黑名单条目自然消失，
    不需要额外的清理任务。
    """
    exp = payload.get("exp")
    if exp is None:
        return 0
    if isinstance(exp, datetime):
        deadline = exp if exp.tzinfo else exp.replace(tzinfo=timezone.utc)
    else:
        deadline = datetime.fromtimestamp(float(exp), tz=timezone.utc)
    return max(0, int((deadline - datetime.now(timezone.utc)).total_seconds()))
