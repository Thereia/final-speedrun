"""鉴权模块：JWT 签发/校验、bcrypt 密码哈希、当前用户依赖。

Redis key 模板优先取自 cache.keys（缓存层集中管理）。该模块尚未就绪时退回
与 cache.keys 完全一致的字面量，保证本模块可独立测试；调用方统一
`from modules.auth import ...`，cache.keys 可用后自动切换，无需改动调用点。
"""
try:
    from infra.cache.keys import (
        ACCOUNT_STATE_TTL,
        BLACKLIST_KEY,
        DELETED_USER_KEY,
        LOGIN_FAIL_KEY,
        LOGIN_FAIL_TTL,
        PASSWORD_CHANGED_KEY,
    )
except ImportError:  # pragma: no cover - cache.keys 就绪后走上一分支
    BLACKLIST_KEY = "blacklist:{jti}"
    LOGIN_FAIL_KEY = "login_fail:{username}"
    LOGIN_FAIL_TTL = 900  # 登录失败计数 / 锁定窗口，与 cache.keys 保持一致
    ACCOUNT_STATE_TTL = 7 * 24 * 3600  # 与 refresh token 生命周期一致
    PASSWORD_CHANGED_KEY = "pwd_changed:{username}"
    DELETED_USER_KEY = "deleted_user:{username}"

__all__ = [
    "ACCOUNT_STATE_TTL",
    "BLACKLIST_KEY",
    "DELETED_USER_KEY",
    "LOGIN_FAIL_KEY",
    "LOGIN_FAIL_TTL",
    "PASSWORD_CHANGED_KEY",
]
