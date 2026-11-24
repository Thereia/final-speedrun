from datetime import datetime

import structlog

from cache.keys import PREFS_KEY, PREFS_TTL
from preferences.schemas import UserPreference
from storage.cache import Cache, RedisCache
from storage.database import get_session
from storage.models import UserPreference as UserPreferenceModel

logger = structlog.get_logger()


async def _read_cache(cache: Cache, user_id: str) -> UserPreference | None:
    """读偏好缓存。

    缓存后端连不上、返回空、内容损坏，一律当未命中返回 None：
    缓存只该加速读，不该把接口变成 5xx。与限流/会话归属的 fail-open 策略一致。
    """
    key = PREFS_KEY.format(user_id=user_id)
    try:
        raw = await cache.get(key)
    except Exception as exc:
        logger.warning("prefs_cache_read_failed", error=str(exc), user_id=user_id)
        return None

    if not raw:
        return None
    try:
        return UserPreference.model_validate_json(raw)
    except ValueError as exc:
        logger.warning("prefs_cache_corrupted", error=str(exc), user_id=user_id)
        return None


async def _write_cache(cache: Cache, pref: UserPreference) -> None:
    """回填缓存；写失败只记 warning，本次请求照常返回刚读到的数据。"""
    key = PREFS_KEY.format(user_id=pref.user_id)
    try:
        await cache.set(key, pref.model_dump_json(), PREFS_TTL)
    except Exception as exc:
        logger.warning("prefs_cache_write_failed", error=str(exc), user_id=pref.user_id)


async def _drop_cache(cache: Cache, user_id: str) -> None:
    """失效缓存；同样 fail-open，否则 Redis 抖动会让“保存偏好”整体失败。"""
    key = PREFS_KEY.format(user_id=user_id)
    try:
        await cache.delete(key)
    except Exception as exc:
        logger.warning("prefs_cache_invalidate_failed", error=str(exc), user_id=user_id)


class PreferenceManager:
    """用户偏好 CRUD，存储层为 PostgreSQL，读路径带 Redis cache-aside。

    读偏好有四个入口：HTTP 接口、Agent 的 load_user_context、learner 的 learn()
    与 record_tool_usage()。缓存放在这里，四个入口就共用同一份命中逻辑，
    同一次对话里 learner 读过的偏好在 Agent 节点里不会再查一次库。

    缓存通过构造注入；默认 ``RedisCache``，本地单机可换成 ``InMemoryCache``。
    """

    def __init__(self, cache: Cache | None = None):
        self._cache = cache or RedisCache()

    async def get(self, user_id: str) -> UserPreference:
        """读取偏好：命中缓存直接返回；未命中查库并回填；Redis 故障降级直查库。"""
        cached = await _read_cache(self._cache, user_id)
        if cached is not None:
            return cached

        pref = await self._load_from_db(user_id)
        await _write_cache(self._cache, pref)
        return pref

    async def _load_from_db(self, user_id: str) -> UserPreference:
        """真正查 user_preferences 的那一次读，不存在则返回默认值。"""
        async with get_session() as session:
            row = await session.get(UserPreferenceModel, user_id)

        if row is None:
            return UserPreference(user_id=user_id)

        return UserPreference(
            user_id=row.user_id,
            output_format=row.output_format,
            depth=row.depth,
            example_quality_threshold=row.example_quality_threshold,
            preferred_tools=(row.preferences_data or {}).get("preferred_tools", []),
            updated_at=row.updated_at or datetime.utcnow(),
        )

    async def save(self, pref: UserPreference) -> None:
        """保存偏好（upsert），随后失效缓存：下一次 get 一定读到刚写入的值。

        用失效而不是写回：写回在并发更新时容易把旧值盖回缓存，
        而删除最坏只是多查一次库。
        """
        async with get_session() as session:
            row = await session.get(UserPreferenceModel, pref.user_id)

            if row is None:
                row = UserPreferenceModel(user_id=pref.user_id)
                session.add(row)

            row.output_format = pref.output_format
            row.depth = pref.depth
            row.example_quality_threshold = pref.example_quality_threshold
            row.preferences_data = {"preferred_tools": pref.preferred_tools}
            row.updated_at = datetime.utcnow()

        logger.info("preference_saved", user_id=pref.user_id)
        await _drop_cache(self._cache, pref.user_id)

    async def get_effective_config(self, user_id: str) -> dict:
        """返回 Agent 直接可用的配置字典"""
        pref = await self.get(user_id)
        return {
            "output_format": pref.output_format,
            "depth": pref.depth,
            "example_quality_threshold": pref.example_quality_threshold / 100.0,
            "preferred_tools": pref.preferred_tools,
        }
