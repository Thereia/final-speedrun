import json

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from typing import Literal
import structlog

from auth.dependencies import get_current_user
from cache.keys import PREFS_KEY, PREFS_TTL
from exceptions import PermissionException
from preferences.manager import PreferenceManager
from storage.redis_client import get_redis

logger = structlog.get_logger()
router = APIRouter(prefix="/preferences", tags=["preferences"])
manager = PreferenceManager()


class PreferenceUpdate(BaseModel):
    output_format: str | None = None
    depth: Literal["brief", "detailed", "deep"] | None = None


async def _read_cached_preference(user_id: str) -> dict | None:
    """读偏好缓存；缓存不可用/内容损坏一律当未命中，不让 Redis 拖垮接口。"""
    cache_key = PREFS_KEY.format(user_id=user_id)
    try:
        redis = await get_redis()
        cached = await redis.get(cache_key)
    except Exception as exc:
        logger.warning("prefs_cache_read_failed", error=str(exc), user_id=user_id)
        return None

    if not cached:
        return None
    try:
        return json.loads(cached)
    except (TypeError, ValueError) as exc:
        logger.warning("prefs_cache_corrupted", error=str(exc), user_id=user_id)
        return None


def _require_self(user_id: str, current_user: str, action: str) -> None:
    """路径里的 user_id 必须等于 JWT 里的用户名，否则视为越权。"""
    if user_id != current_user:
        raise PermissionException(f"无权{action}他人偏好")


@router.get("/{user_id}")
async def get_preference(user_id: str, current_user: str = Depends(get_current_user)):
    """获取用户偏好（cache-aside，TTL 30 分钟）"""
    _require_self(user_id, current_user, "访问")

    cached = await _read_cached_preference(user_id)
    if cached is not None:
        return cached

    pref = await manager.get(user_id)
    # model_dump_json 会把 updated_at 序列化成 ISO 字符串，正好与缓存格式一致
    data = json.loads(pref.model_dump_json())

    try:
        redis = await get_redis()
        await redis.setex(
            PREFS_KEY.format(user_id=user_id),
            PREFS_TTL,
            pref.model_dump_json(),
        )
    except Exception as exc:
        logger.warning("prefs_cache_write_failed", error=str(exc), user_id=user_id)

    return data


@router.patch("/{user_id}")
async def update_preference(
    user_id: str,
    update: PreferenceUpdate,
    current_user: str = Depends(get_current_user),
):
    """手动更新偏好（用户主动设置时调用），成功后失效缓存"""
    _require_self(user_id, current_user, "更新")

    pref = await manager.get(user_id)

    if update.output_format is not None:
        pref.output_format = update.output_format
    if update.depth is not None:
        pref.depth = update.depth

    await manager.save(pref)

    try:
        redis = await get_redis()
        await redis.delete(PREFS_KEY.format(user_id=user_id))
    except Exception as exc:
        logger.warning("prefs_cache_invalidate_failed", error=str(exc), user_id=user_id)

    return {"status": "ok", "preference": pref.model_dump()}
