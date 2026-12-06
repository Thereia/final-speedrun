"""模型配置的接口：看状态、填 key。

两个路由都要登录（本地形态下 ``auth.gate`` 直接给固定用户），因为它们能改写
全进程的模型调用——不登录就能改，等于谁都能把请求导向自己的服务器。

**GET 永远不回明文。** 前端只需要知道「配了没有、末四位是什么」，用来在界面上
显示状态；把值回出去，它会进浏览器缓存、进日志、进截图。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from modules.auth.gate import get_current_user
from modules.settings import service as settings_service

router = APIRouter(tags=["settings"])


class ModelSettingsPatch(BaseModel):
    """部分更新。字段都可空：不传 = 不动，传空串 = 清掉这一项（回落到 .env）。"""

    chat_base_url: str | None = Field(default=None, max_length=500)
    chat_api_key: str | None = Field(default=None, max_length=500)
    chat_model: str | None = Field(default=None, max_length=200)
    chat_vision_model: str | None = Field(default=None, max_length=200)
    zhipu_api_key: str | None = Field(default=None, max_length=500)


@router.get("/settings/models")
async def get_model_settings(current_user: str = Depends(get_current_user)) -> dict:
    return settings_service.describe()


@router.put("/settings/models")
async def put_model_settings(
    payload: ModelSettingsPatch,
    current_user: str = Depends(get_current_user),
) -> dict:
    updates = {
        key: value
        for key, value in payload.model_dump(exclude_none=True).items()
    }
    return await settings_service.save(updates)
