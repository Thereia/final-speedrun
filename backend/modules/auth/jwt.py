import uuid
from datetime import datetime, timedelta, timezone

from jose import jwt

from config import get_settings

ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = 15
REFRESH_TOKEN_EXPIRE_DAYS = 7

settings = get_settings()


def _create_token(username: str, token_type: str, expires_delta: timedelta) -> tuple[str, str]:
    jti = str(uuid.uuid4())
    issued_at = datetime.now(timezone.utc)
    payload = {
        "sub": username,
        "jti": jti,
        "type": token_type,
        "iat": issued_at.timestamp(),
        "exp": issued_at + expires_delta,
    }
    token = jwt.encode(payload, settings.secret_key, algorithm=ALGORITHM)
    return token, jti


def create_access_token(username: str) -> tuple[str, str]:
    return _create_token(username, "access", timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES))


def create_refresh_token(username: str) -> tuple[str, str]:
    return _create_token(username, "refresh", timedelta(days=REFRESH_TOKEN_EXPIRE_DAYS))


def decode_token(token: str) -> dict:
    return jwt.decode(token, settings.secret_key, algorithms=[ALGORITHM])


def seconds_until_expiry(payload: dict) -> int:
    exp = payload.get("exp")
    if exp is None:
        return 0
    if isinstance(exp, datetime):
        deadline = exp if exp.tzinfo else exp.replace(tzinfo=timezone.utc)
    else:
        deadline = datetime.fromtimestamp(float(exp), tz=timezone.utc)
    return max(0, int((deadline - datetime.now(timezone.utc)).total_seconds()))
