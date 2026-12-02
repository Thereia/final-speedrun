"""本地形态的「当前用户」：不需要 token。

本地化是单用户形态，一个人用不该先注册再登录。这里直接给一个固定用户名，
与线上 ``auth/dependencies.py`` 的 ``get_current_user`` **同名同返回类型**，
由 ``auth/gate.py`` 在导入时二选一，路由层一行不用分叉。

数据怎么落：``notebooks.user_id`` / ``files.user_id`` 本来就是字符串（不是外键），
所以只要给一个固定名字，表结构不用动，线上那套归属校验照旧生效（都是同一个名字）。
"""

from __future__ import annotations

#: 本地形态下所有数据都记在这个用户名下。
LOCAL_USERNAME = "local"


async def get_local_user() -> str:
    """本地形态的当前用户：不读 Authorization，直接返回固定名字。"""
    return LOCAL_USERNAME


async def get_local_claims() -> dict:
    """给需要 payload 的少数入口（logout 等）用；本地形态没有 jti。"""
    return {"sub": LOCAL_USERNAME, "type": "access"}
