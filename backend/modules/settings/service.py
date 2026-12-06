
from __future__ import annotations

import structlog

from config import (
    MODEL_OVERRIDE_KEYS,
    get_settings,
    model_overrides,
    set_model_overrides,
)
from storage.database import get_session
from modules.settings.repository import SettingRepository

logger = structlog.get_logger()

_repository = SettingRepository()

FIELDS = {
    "chat_base_url": "大模型接口地址",
    "chat_api_key": "大模型 API Key",
    "chat_model": "大模型名称",
    "chat_vision_model": "视觉模型名称（可选）",
    "zhipu_api_key": "向量化 API Key（智谱）",
}

SECRET_FIELDS = frozenset({"chat_api_key", "zhipu_api_key"})


def _mask(value: str) -> str:
    if len(value) < 8:
        return "****"
    return f"****{value[-4:]}"


def _env_value(name: str) -> str:
    settings = get_settings()
    return getattr(settings, name, "") or ""


def describe() -> dict:
    overrides = model_overrides()
    items: dict[str, dict] = {}
    for name in MODEL_OVERRIDE_KEYS:
        if name not in FIELDS:
            continue
        override = overrides.get(name, "")
        env = _env_value(name)
        effective = override or env
        entry = {
            "label": FIELDS[name],
            "configured": bool(effective),
            "source": "app_settings" if override else ("env" if env else None),
            "hint": _mask(effective) if name in SECRET_FIELDS else effective,
        }
        items[name] = entry

    chat_ready = bool(
        (overrides.get("chat_api_key") or _env_value("chat_api_key"))
    )
    embed_ready = bool(
        (overrides.get("zhipu_api_key") or _env_value("zhipu_api_key"))
    )
    return {
        "fields": items,
        "chat_ready": chat_ready,
        "embedding_ready": embed_ready,
        "ready": chat_ready and embed_ready,
    }


async def load_overrides() -> dict[str, str]:
    async with get_session() as session:
        values = await _repository.all(session)
    set_model_overrides(values)
    logger.info("model_settings_loaded", count=len(values))
    return values


async def save(updates: dict[str, str]) -> dict:
    cleaned = {
        key: (value or "").strip()
        for key, value in updates.items()
        if key in FIELDS
    }
    if not cleaned:
        return describe()

    async with get_session() as session:
        await _repository.replace(session, cleaned)

    merged = model_overrides()
    merged.update({k: v for k, v in cleaned.items() if v})
    for key, value in cleaned.items():
        if not value:
            merged.pop(key, None)
    set_model_overrides(merged)

    logger.info(
        "model_settings_saved",
        changed=sorted(cleaned),
        cleared=sorted(k for k, v in cleaned.items() if not v),
    )
    return describe()
