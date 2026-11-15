from sqlalchemy import select, update
from storage.database import get_session
from storage.models import UserPreference as UserPreferenceModel
from preferences.schemas import UserPreference
from datetime import datetime
import structlog

logger = structlog.get_logger()


class PreferenceManager:
    """用户偏好 CRUD，存储层为 PostgreSQL"""

    async def get(self, user_id: str) -> UserPreference:
        """读取偏好，不存在则返回默认值"""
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
        """保存偏好（upsert）"""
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

    async def get_effective_config(self, user_id: str) -> dict:
        """返回 Agent 直接可用的配置字典"""
        pref = await self.get(user_id)
        return {
            "output_format": pref.output_format,
            "depth": pref.depth,
            "example_quality_threshold": pref.example_quality_threshold / 100.0,
            "preferred_tools": pref.preferred_tools,
        }
