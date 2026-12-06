"""运行形态自述：前端启动时问一句「这里要不要登录」。

只有一个接口，返回两个字段：
- ``auth_enabled``：False 表示本地形态，前端直接进工作台；
- ``username``：本地形态下的固定用户名（线上是 null，用户名来自 token）。

为什么要问后端而不是前端自己判断：形态的判据是后端的 ``DATABASE_URL``，
前端拿不到它；让前端复制一份判断逻辑，两边迟早不同步。
"""

from __future__ import annotations

from fastapi import APIRouter

from modules.auth.gate import AUTH_ENABLED, current_username

router = APIRouter(tags=["runtime"])


@router.get("/runtime")
async def runtime() -> dict:
    return {
        "auth_enabled": AUTH_ENABLED,
        "username": current_username(),
    }
