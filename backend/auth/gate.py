"""鉴权入口：线上要 token，本地固定一个用户。

两种实现**同名同返回类型**，这里在导入时选一个，路由层统一这样写：

    from auth.gate import get_current_user, get_current_claims

线上走 ``auth.dependencies``（JWT + 黑名单 + 账号状态，一行未改）；
本地走 ``auth.local``（不读 Authorization，返回固定用户名）。

为什么在导入时选而不是每个请求判断：与 ``storage/dialect`` 同一个理由——选择只做
一次，之后运行期没有分支。本地形态由 ``config.is_local_mode()`` 决定（SQLite 库）。
"""

from __future__ import annotations

from config import is_local_mode

AUTH_ENABLED = not is_local_mode()

if AUTH_ENABLED:
    from auth.dependencies import (  # noqa: F401
        check_account_state,
        get_current_claims,
        get_current_user,
    )
else:
    from auth.local import (  # noqa: F401
        LOCAL_USERNAME,
        get_local_claims as get_current_claims,
        get_local_user as get_current_user,
    )


def current_username() -> str | None:
    """本地形态下的固定用户名；线上是 None（用户名来自 token）。"""
    return LOCAL_USERNAME if not AUTH_ENABLED else None


__all__ = [
    "AUTH_ENABLED",
    "get_current_user",
    "get_current_claims",
    "current_username",
]
