"""用户长期偏好的存储层（整份 Markdown）。

这是偏好唯一的读写入口：没有 API、没有逐条 id，纠错只靠对话。三条规则：

1. ``load`` 走 cache-aside：先看 ``storage.cache.Cache``，miss 读库并回填；
   缓存故障 fail-open（照旧读库），缓存只该加速，不该把偏好变成 5xx 的来源。
2. ``commit`` 在**一个事务**里写文档 + 推进游标，任一失败（含乐观锁冲突）
   整份不落。冲突返回 False 而不是抛异常：调用方按「这次没写进去」处理，
   游标不动，下一轮还会再复盘同一段。
3. 乐观锁是 ``UPDATE ... WHERE version = :expected``。version 在事务内读取，
   另一个写入方在这两步之间提交时，UPDATE 会重新判断版本而命中 0 行——这正是
   我们要的「后写者输」，而不是用行锁把对方挡住。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timezone

import structlog
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from cache.keys import PREFS_KEY, PREFS_TTL
from storage.cache import Cache, RedisCache
from storage.database import get_session

logger = structlog.get_logger()


@dataclass(frozen=True)
class PreferenceCursor:
    """复盘游标：这条消息（含）之前已经喂给过复盘 LLM。"""

    message_id: str
    created_at: datetime


def _aware_utc(value: datetime) -> datetime:
    """timestamptz 参数必须是带时区的；naive 一律按 UTC 解释。

    项目里 messages.created_at 存的是 naive UTC，而游标列是 timestamptz。
    两边混用时统一在这里补齐时区，避免 asyncpg 把 naive 当本地时间（会差 8h）。
    """
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


class PreferenceStore:
    """偏好全文的读写。

    ``session_factory`` / ``cache`` 都可注入：真实链路用 ``storage.database``
    与 ``RedisCache``，测试用同一个 session 工厂（真实 PG）与内存缓存。
    """

    def __init__(self, session_factory=get_session, cache: Cache | None = None) -> None:
        self._session = session_factory
        self._cache = cache if cache is not None else RedisCache()

    # ------------------------------------------------------------------
    # 读
    # ------------------------------------------------------------------

    async def load(self, user_id: str) -> str:
        """读取偏好全文；没有文档时返回空串（不是 None，调用方据此不注入）。"""
        key = PREFS_KEY.format(user_id=user_id)
        try:
            cached = await self._cache.get(key)
        except Exception as exc:  # 缓存故障不挡读路径
            logger.warning(
                "prefs_cache_read_failed", error=str(exc), user_id=user_id
            )
        else:
            if cached is not None:
                return cached

        content = await self._load_from_db(user_id)
        await self._fill_cache(key, content, user_id)
        return content

    async def _load_from_db(self, user_id: str) -> str:
        async with self._session() as session:
            content = (
                await session.execute(
                    text(
                        "SELECT content FROM preference_docs WHERE user_id = :uid"
                    ),
                    {"uid": user_id},
                )
            ).scalar()
        return content or ""

    async def _fill_cache(self, key: str, content: str, user_id: str) -> None:
        """回填缓存；写失败只记 warning，本次读到的数据照常返回。"""
        try:
            await self._cache.set(key, content, PREFS_TTL)
        except Exception as exc:
            logger.warning(
                "prefs_cache_write_failed", error=str(exc), user_id=user_id
            )

    async def cursor(self, user_id: str, notebook_id: str) -> PreferenceCursor | None:
        """本笔记本的复盘游标；从没复盘过时返回 None。"""
        async with self._session() as session:
            row = (
                await session.execute(
                    text(
                        "SELECT reviewed_through_message_id, "
                        "reviewed_through_created_at FROM preference_review_state "
                        "WHERE user_id = :uid AND notebook_id = :nid"
                    ),
                    {"uid": user_id, "nid": uuid.UUID(str(notebook_id))},
                )
            ).mappings().first()

        if row is None:
            return None
        return PreferenceCursor(
            message_id=str(row["reviewed_through_message_id"]),
            created_at=row["reviewed_through_created_at"],
        )

    # ------------------------------------------------------------------
    # 写
    # ------------------------------------------------------------------

    async def commit(
        self,
        user_id: str,
        notebook_id: str,
        content: str,
        through_message_id,
        through_created_at: datetime,
    ) -> bool:
        """一个事务内写全文 + 推进游标；乐观锁冲突返回 False 且什么也不写。

        先读 version 再条件 UPDATE：两次读之间若有别的写入方提交，UPDATE 命中
        0 行，整个事务按「没提交」返回。缓存只在成功之后更新——冲突时缓存里
        仍是库里的旧值，不会短暂撒谎。
        """
        now = datetime.now(timezone.utc)
        message_id = uuid.UUID(str(through_message_id))
        reviewed_at = _aware_utc(through_created_at)
        notebook = uuid.UUID(str(notebook_id))

        try:
            async with self._session() as session:
                version = (
                    await session.execute(
                        text(
                            "SELECT version FROM preference_docs WHERE user_id = :uid"
                        ),
                        {"uid": user_id},
                    )
                ).scalar()

                if version is None:
                    # 首次写入：并发插入由主键唯一约束兜底（下面捕获 IntegrityError）
                    await session.execute(
                        text(
                            "INSERT INTO preference_docs "
                            "(user_id, content, version, updated_at) "
                            "VALUES (:uid, :content, 1, :now)"
                        ),
                        {"uid": user_id, "content": content, "now": now},
                    )
                else:
                    updated = await session.execute(
                        text(
                            "UPDATE preference_docs "
                            "SET content = :content, version = version + 1, "
                            "updated_at = :now "
                            "WHERE user_id = :uid AND version = :expected"
                        ),
                        {
                            "uid": user_id,
                            "content": content,
                            "now": now,
                            "expected": version,
                        },
                    )
                    if updated.rowcount != 1:
                        # 冲突：退出上下文时事务照常提交，但没有任何改动落库；
                        # 游标也一行没动，下一轮复盘从同一位置重来。
                        return False

                await session.execute(
                    text(
                        "INSERT INTO preference_review_state "
                        "(user_id, notebook_id, reviewed_through_message_id, "
                        "reviewed_through_created_at, updated_at) "
                        "VALUES (:uid, :nid, :mid, :at, :now) "
                        "ON CONFLICT (user_id, notebook_id) DO UPDATE SET "
                        "reviewed_through_message_id = "
                        "EXCLUDED.reviewed_through_message_id, "
                        "reviewed_through_created_at = "
                        "EXCLUDED.reviewed_through_created_at, "
                        "updated_at = EXCLUDED.updated_at"
                    ),
                    {
                        "uid": user_id,
                        "nid": notebook,
                        "mid": message_id,
                        "at": reviewed_at,
                        "now": now,
                    },
                )
        except IntegrityError as exc:
            # 首次写入撞并发：另一个进程已经建好文档，本次整份放弃
            logger.info(
                "prefs_commit_conflict",
                user_id=user_id,
                notebook_id=str(notebook_id),
                error=str(exc),
            )
            return False

        await self._fill_cache(PREFS_KEY.format(user_id=user_id), content, user_id)
        logger.info(
            "prefs_committed",
            user_id=user_id,
            notebook_id=str(notebook_id),
            chars=len(content),
        )
        return True
