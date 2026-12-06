
from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from modules.auth.gate import get_current_user
from modules.settings import service as settings_service

router = APIRouter(tags=["settings"])


class ModelSettingsPatch(BaseModel):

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
