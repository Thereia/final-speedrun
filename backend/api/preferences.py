from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from typing import Literal
from preferences.manager import PreferenceManager
import structlog

logger = structlog.get_logger()
router = APIRouter(prefix="/preferences", tags=["preferences"])
manager = PreferenceManager()


class PreferenceUpdate(BaseModel):
    output_format: str | None = None
    depth: Literal["brief", "detailed", "deep"] | None = None


@router.get("/{user_id}")
async def get_preference(user_id: str):
    """获取用户偏好"""
    pref = await manager.get(user_id)
    return pref.dict()


@router.patch("/{user_id}")
async def update_preference(user_id: str, update: PreferenceUpdate):
    """手动更新偏好（用户主动设置时调用）"""
    pref = await manager.get(user_id)
    
    if update.output_format is not None:
        pref.output_format = update.output_format
    if update.depth is not None:
        pref.depth = update.depth
    
    await manager.save(pref)
    return {"status": "ok", "preference": pref.dict()}
