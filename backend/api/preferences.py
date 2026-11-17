import json

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from typing import Literal

from auth.dependencies import get_current_user
from exceptions import PermissionException
from preferences.manager import PreferenceManager

router = APIRouter(prefix="/preferences", tags=["preferences"])
manager = PreferenceManager()


class PreferenceUpdate(BaseModel):
    output_format: str | None = None
    depth: Literal["brief", "detailed", "deep"] | None = None


def _require_self(user_id: str, current_user: str, action: str) -> None:
    """路径里的 user_id 必须等于 JWT 里的用户名，否则视为越权。"""
    if user_id != current_user:
        raise PermissionException(f"无权{action}他人偏好")


@router.get("/{user_id}")
async def get_preference(user_id: str, current_user: str = Depends(get_current_user)):
    """获取用户偏好。

    缓存（cache-aside，TTL 30 分钟）在 PreferenceManager.get() 内部，
    与 Agent 节点、偏好 learner 共用同一份；这里只做鉴权和序列化。
    """
    _require_self(user_id, current_user, "访问")

    pref = await manager.get(user_id)
    # model_dump_json 会把 updated_at 序列化成 ISO 字符串，正好与缓存格式一致
    return json.loads(pref.model_dump_json())


@router.patch("/{user_id}")
async def update_preference(
    user_id: str,
    update: PreferenceUpdate,
    current_user: str = Depends(get_current_user),
):
    """手动更新偏好（用户主动设置时调用）。

    缓存失效由 PreferenceManager.save() 负责，接口层不再直接碰 Redis。
    """
    _require_self(user_id, current_user, "更新")

    pref = await manager.get(user_id)

    if update.output_format is not None:
        pref.output_format = update.output_format
    if update.depth is not None:
        pref.depth = update.depth

    await manager.save(pref)

    return {"status": "ok", "preference": pref.model_dump()}
