"""偏好（``preference_docs`` / ``preference_review_state``）的 SQL 唯一出处。

原来这些语句全在 ``preferences/store.py`` 里；搬到这里之后，store 只做缓存
cache-aside、事务边界、日志，以及把「没写进去」映射成 ``False``。

事务边界仍由调用方掌握：每个方法第一个参数收 ``session``，仓库层不 open session、
不 commit、不 import 业务模块（方向由 ``tests/test_storage_sql_structure.py`` 守着）。
原因是 ``PreferenceStore.commit`` 里「读 version → 条件 UPDATE → 推进游标」必须落在
**同一个事务**里：三步分开提交，「后写者输」就退化成了「后写者覆盖」。

乐观锁住在这里而不是 store：``WHERE version = :expected`` 是这张表的写协议，与列定义
属于同一层，store 只需要一个「写进去了 / 没写进去」的布尔。version 在事务内读、由
UPDATE 重新判断，另一个写入方在这两步之间提交时 UPDATE 命中 0 行——这正是想要的
「后写者输」，而不是用行锁把对方挡住。

方言：这三条语句里没有 ``now()`` / ``ANY(...)`` / ``::`` / ``ILIKE`` 这类两种库写法
不同的构造——时间由调用方算好传进来（与搬迁前一致），参数都是标量。所以本模块不
import ``storage.dialect``。
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import text


class PreferenceRepository:
    """两张偏好表的 SQL 仓库。

    方法名是领域操作（``document_content`` / ``review_cursor`` /
    ``write_document_and_cursor``），不是「一条语句一个方法」的翻译层：写文档与推进
    游标由同一个 CAS 判定、在同一个事务里落地，拆开就表达不出「冲突时两份都不落」。
    """

    # ------------------------------------------------------------------
    # 读
    # ------------------------------------------------------------------

    async def document_content(self, session, user_id: str) -> str | None:
        """偏好全文；没有文档时返回 None。

        None 与空串是两件事：前者「从没写过」，后者「写过但内容是空」。把 None 归成
        空串是 store 的对外契约（调用方据此不注入快照），不是这里的职责。
        """
        return (
            await session.execute(
                text("SELECT content FROM preference_docs WHERE user_id = :uid"),
                {"uid": user_id},
            )
        ).scalar()

    async def review_cursor(
        self, session, *, user_id: str, notebook_id: uuid.UUID
    ) -> dict | None:
        """本笔记本的复盘游标（两列原样返回）；从没复盘过时 None。"""
        row = (
            (
                await session.execute(
                    text(
                        "SELECT reviewed_through_message_id, "
                        "reviewed_through_created_at FROM preference_review_state "
                        "WHERE user_id = :uid AND notebook_id = :nid"
                    ),
                    {"uid": user_id, "nid": notebook_id},
                )
            )
            .mappings()
            .first()
        )
        return dict(row) if row is not None else None

    # ------------------------------------------------------------------
    # 写（事务由调用方掌握）
    # ------------------------------------------------------------------

    async def write_document_and_cursor(
        self,
        session,
        *,
        user_id: str,
        notebook_id: uuid.UUID,
        content: str,
        message_id: uuid.UUID,
        reviewed_at: datetime,
        updated_at: datetime,
    ) -> bool:
        """一个事务内写全文 + 推进游标；乐观锁冲突返回 False 且什么也不写。

        返回 False 时事务照常提交，但没有任何改动落库：游标一行没动，下一轮复盘从
        同一位置重来。首次写入撞并发由主键唯一约束兜底——``IntegrityError`` 不在这里
        吞掉，交给调用方（它要记一条带 user / notebook 上下文的日志再返回 False）。
        """
        version = (
            await session.execute(
                text("SELECT version FROM preference_docs WHERE user_id = :uid"),
                {"uid": user_id},
            )
        ).scalar()

        if version is None:
            # 首次写入：并发插入由主键唯一约束兜底（调用方捕获 IntegrityError）
            await session.execute(
                text(
                    "INSERT INTO preference_docs "
                    "(user_id, content, version, updated_at) "
                    "VALUES (:uid, :content, 1, :now)"
                ),
                {"uid": user_id, "content": content, "now": updated_at},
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
                    "now": updated_at,
                    "expected": version,
                },
            )
            if updated.rowcount != 1:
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
                "nid": notebook_id,
                "mid": message_id,
                "at": reviewed_at,
                "now": updated_at,
            },
        )
        return True
