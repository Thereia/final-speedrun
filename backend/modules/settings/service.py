"""模型配置的读写与展示口径。

两个链路各一把钥匙，界面上要分开填，因为它们打的是**两个不同的服务**：

| 用途 | 现在用的 | 缺了会怎样 |
|---|---|---|
| 问答 / 出题 / 判卷（大模型） | `CHAT_BASE_URL` + `CHAT_API_KEY` + `CHAT_MODEL` | 问不了问题 |
| 课件向量化 | `ZHIPU_API_KEY`（embedding-3） | 传了课件但搜不到 |

只填一半的后果不对称：只填大模型 → 能聊天但课件检索是空的；只填 embedding →
能上传但问不出东西。所以展示口径不说「已配置」，而是分别说清楚两边各配了没有。

**永远不回显明文。** 只给「配了没有」和末四位——接口返回的东西会进浏览器、
进日志、进截图。
"""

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

#: 界面能改的字段，以及它们在 .env 里对应的名字（只用于展示「来源」）
FIELDS = {
    "chat_base_url": "大模型接口地址",
    "chat_api_key": "大模型 API Key",
    "chat_model": "大模型名称",
    "chat_vision_model": "视觉模型名称（可选）",
    "zhipu_api_key": "向量化 API Key（智谱）",
}

#: 这几个字段是密钥：只回末四位
SECRET_FIELDS = frozenset({"chat_api_key", "zhipu_api_key"})


def _mask(value: str) -> str:
    """末四位提示。短于 8 位的一律只回 `****`，别把整把钥匙露出来。"""
    if len(value) < 8:
        return "****"
    return f"****{value[-4:]}"


def _env_value(name: str) -> str:
    settings = get_settings()
    return getattr(settings, name, "") or ""


def describe() -> dict:
    """当前生效的配置（不回显明文）。

    每个字段给三样：
    - ``configured``：现在**能不能用**（覆盖层或 .env 里有值）
    - ``source``：``"app_settings"``（界面填的）或 ``"env"``（.env 里的）
    - ``hint``：密钥给末四位，非密钥直接给值（地址和模型名不是秘密）
    """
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
        # 两个都配齐才算开箱可用；前端据此决定要不要提示
        "ready": chat_ready and embed_ready,
    }


async def load_overrides() -> dict[str, str]:
    """启动时读一次：把库里的值装进内存覆盖层。"""
    async with get_session() as session:
        values = await _repository.all(session)
    set_model_overrides(values)
    logger.info("model_settings_loaded", count=len(values))
    return values


async def save(updates: dict[str, str]) -> dict:
    """写入界面传来的改动；空串表示「清掉覆盖，回落到 .env」。

    只接受白名单里的字段：多传的键直接丢弃，不让它变成一张任意键值表。
    """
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
        # 只记字段名，绝不记值
        cleared=sorted(k for k, v in cleaned.items() if not v),
    )
    return describe()
