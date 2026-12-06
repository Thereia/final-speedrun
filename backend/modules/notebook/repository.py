"""笔记本相关 SQL 的唯一出处。

原来这些语句散在 ``services/notebook_service.py`` 里；搬到这里之后，service
只做参数校验、事务编排、错误映射（404 文案），不再拼 SQL。

事务边界仍由调用方掌握：方法都显式接收 ``session``。原因是删除笔记本时
「删 notebooks 行 + 回收孤儿文件」必须在同一个事务里，仓库层替调用方
开事务就做不到这一点。
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import text

from storage.queries import chunk_count_sql

# 列表排序口径（唯一一处）：置顶优先，其次「最近消息时间」，没聊过的回落到
# updated_at（上传/改名会把 updated_at 顶起来，所以新建的空笔记本也排得上去）。
# 聊天只写 last_message_at，不写 updated_at；两者别混。
#
# 这两个时间戳必须在**同一个钟**上：它们被 COALESCE 放进同一个排序键里比较，
# 所以写它们的 SQL 一律用调用方传进来的 Python 时间（见 update / TOUCH_NOTEBOOK_SQL），
# 不用 SQL 的 now()（那读的是数据库服务器的钟）。
LIST_ORDER = "n.is_pinned DESC, COALESCE(n.last_message_at, n.updated_at) DESC"


def summary_counts_sql(notebook_ref: str) -> str:
    """文件数 / 消息数两个相关子查询的唯一出处。

    notebook_ref 是 notebooks 行的引用表达式：列表里是 ``n.id``，单条查询里是
    ``:notebook_id``，UPDATE ... RETURNING 里是 ``notebooks.id``。改统计口径只改这里。
    """
    return (
        f"(SELECT COUNT(*) FROM notebook_files nf "
        f"WHERE nf.notebook_id = {notebook_ref}) AS file_count, "
        f"(SELECT COUNT(*) FROM messages m "
        f"WHERE m.notebook_id = {notebook_ref}) AS message_count"
    )


# 上传/删文件后要推进列表排序的时间戳；file_service 在自己的事务里执行
TOUCH_NOTEBOOK_SQL = "UPDATE notebooks SET updated_at = :now WHERE id = :notebook_id"


class NotebookRepository:
    """notebooks / notebook_files / files 的 SQL 仓库。"""

    async def get(self, session, notebook_id: uuid.UUID, user_id: str) -> dict | None:
        """按 id + 归属取一行 notebooks；不存在或不属于该用户都返回 None。"""
        row = (
            await session.execute(
                text(
                    "SELECT id, user_id, title, created_at, updated_at, "
                    "       is_pinned, archived_at, last_message_at "
                    "FROM notebooks WHERE id = :notebook_id AND user_id = :user_id"
                ),
                {"notebook_id": notebook_id, "user_id": user_id},
            )
        ).mappings().first()
        return dict(row) if row is not None else None

    async def list_for_user(self, session, user_id: str) -> list[dict]:
        """当前用户的全部笔记本（含归档），按 LIST_ORDER 排序。"""
        rows = (
            await session.execute(
                text(
                    "SELECT n.id, n.title, n.created_at, n.updated_at, "
                    "       n.last_message_at, n.is_pinned, n.archived_at, "
                    f"       {summary_counts_sql('n.id')} "
                    "FROM notebooks n "
                    "WHERE n.user_id = :user_id "
                    f"ORDER BY {LIST_ORDER}"
                ),
                {"user_id": user_id},
            )
        ).mappings().all()
        return [dict(row) for row in rows]

    async def create(
        self,
        session,
        *,
        notebook_id: uuid.UUID,
        user_id: str,
        title: str,
        now: datetime,
    ) -> None:
        await session.execute(
            text(
                "INSERT INTO notebooks "
                "(id, user_id, title, created_at, updated_at, is_pinned) "
                "VALUES (:id, :user_id, :title, :now, :now, false)"
            ),
            {"id": notebook_id, "user_id": user_id, "title": title, "now": now},
        )

    async def counts(self, session, notebook_id: uuid.UUID) -> dict:
        """单个笔记本的文件数 / 消息数。"""
        row = (
            await session.execute(
                text(f"SELECT {summary_counts_sql(':notebook_id')}"),
                {"notebook_id": notebook_id},
            )
        ).mappings().one()
        return dict(row)

    async def list_files(self, session, notebook_id: uuid.UUID) -> list[dict]:
        """笔记本内文件列表（按加入时间排序），字段形状与 API 详情一致。

        P2 起多带四个「这卷导入成什么样」的字段（§7 文件详情那一行）：

        - `exam_layout`：NULL（还没切 / 切不动）、`by_question`、`by_page`
        - `exam_question_count`：切出几道题（按题导入的那个 N）
        - `exam_page_count`：这份卷原文有几页（按页导入的那个 N）
        - `exam_classified_count` / `exam_unclassified_count`：这本笔记本里的分类结果
          （未归类比例高时详情页给一行提示）

        三个子查询都走 `file_id` 索引：一屏最多几十份文件，但每次刷新详情页都要跑一次，
        不建索引就是几十次全表扫。`exam_classified_count` 按 `notebook_id` 过滤——
        令牌是「这份卷在这本笔记本里」的，不是「这份卷」的。
        """
        rows = (
            await session.execute(
                text(
                    "SELECT nf.file_id, "
                    "       COALESCE(nf.display_name, f.original_filename) AS title, "
                    "       f.doc_type, f.category, "
                    f"       {chunk_count_sql('nf.file_id')}, "
                    "       nf.added_at, nf.is_enabled, "
                    "       f.exam_layout, "
                    "       (SELECT count(*) FROM exam_questions q "
                    "         WHERE q.file_id = nf.file_id) AS exam_question_count, "
                    "       (SELECT count(DISTINCT c.page_number) FROM chunks c "
                    "         WHERE c.file_id = nf.file_id "
                    "           AND c.page_number IS NOT NULL) AS exam_page_count, "
                    "       COALESCE((SELECT c.classified_count "
                    "                   FROM exam_classifications c "
                    "                  WHERE c.file_id = nf.file_id "
                    "                    AND c.notebook_id = nf.notebook_id), 0) "
                    "           AS exam_classified_count, "
                    "       COALESCE((SELECT c.unclassified_count "
                    "                   FROM exam_classifications c "
                    "                  WHERE c.file_id = nf.file_id "
                    "                    AND c.notebook_id = nf.notebook_id), 0) "
                    "           AS exam_unclassified_count "
                    "FROM notebook_files nf "
                    "JOIN files f ON f.id = nf.file_id "
                    "WHERE nf.notebook_id = :notebook_id "
                    "ORDER BY nf.added_at"
                ),
                {"notebook_id": notebook_id},
            )
        ).mappings().all()
        return [dict(row) for row in rows]

    async def update(
        self,
        session,
        *,
        notebook_id: uuid.UUID,
        user_id: str,
        title: str | None,
        is_pinned: bool | None,
        is_archived: bool | None,
        now: datetime,
    ) -> dict | None:
        """局部更新标题 / 置顶 / 归档，返回更新后的行；并发删除时返回 None。

        title 与 is_pinned 走 COALESCE：「没传」= NULL = 保持原值，false 是有效值。
        archived_at 不能这么写——取消归档要把列写回 NULL，而 COALESCE 的 NULL
        语义正好是「保持原值」。所以用 CASE 区分三态：没传保持、true 写当前时间、
        false 写 NULL。CAST 不能省：asyncpg 无法推断 NULL 参数的类型。

        时间**由调用方传入**（`datetime.utcnow()`，主机钟），不用 SQL 的 `now()`
        （库钟）。原因不是口味：`created_at`、创建时的 `updated_at`、
        `last_message_at`、`TOUCH_NOTEBOOK_SQL` 都是这台主机上的 Python 写的，
        而列表排序键 `COALESCE(last_message_at, updated_at)` 把两个时间戳放在一起
        比大小。只要其中一列改用库钟，「后发生的改名排在先发生的聊天前面」这条
        语义就变成由两个钟的快慢决定——2026-11-26 实测本机比库快 0.48s，刚改名的
        那本真的排到了聊过天的后面。同一个排序键，必须只有一个钟。

        改标题同时把 updated_at 顶到当前时间（重命名是一次主动编辑）；置顶 / 归档
        不算编辑，不动 updated_at，否则一次「归档」会把排序口径里的回落时间改掉。
        """
        row = (
            await session.execute(
                text(
                    "UPDATE notebooks "
                    "SET title = COALESCE(CAST(:title AS varchar), title), "
                    "    updated_at = CASE WHEN CAST(:title AS varchar) IS NULL "
                    "        THEN updated_at "
                    "        ELSE :now END, "
                    "    is_pinned = COALESCE(CAST(:is_pinned AS boolean), is_pinned), "
                    "    archived_at = CASE CAST(:is_archived AS boolean) "
                    "        WHEN true THEN :now "
                    "        WHEN false THEN NULL "
                    "        ELSE archived_at "
                    "    END "
                    "WHERE id = :nid AND user_id = :user_id "
                    "RETURNING id, title, created_at, updated_at, "
                    "  last_message_at, is_pinned, archived_at, "
                    f"  {summary_counts_sql('notebooks.id')}"
                ),
                {
                    "title": title,
                    "is_pinned": is_pinned,
                    "is_archived": is_archived,
                    "now": now,
                    "nid": notebook_id,
                    "user_id": user_id,
                },
            )
        ).mappings().first()
        return dict(row) if row is not None else None

    async def touch_last_message_at(self, session, *, notebook_id, now) -> None:
        """把 ``notebooks.last_message_at`` 推到这一刻。

        只写这一列，**刻意不动 updated_at**：后者是文件/标题的活跃度。列表排序键是
        ``COALESCE(last_message_at, updated_at)``，两个时间戳在同一个排序键里比大小，
        所以写它们的时间必须来自同一个钟——用调用方传进来的主机时间，不用库钟。
        """
        await session.execute(
            text("UPDATE notebooks SET last_message_at = :now WHERE id = :nid"),
            {"now": now, "nid": notebook_id},
        )

    async def touch(self, session, notebook_id: uuid.UUID, now: datetime) -> None:
        """把 `updated_at` 顶到 `now`（上传/移除文件后推进列表排序）。

        时间由调用方传入，同 `create` / `update`：`updated_at` 与 `last_message_at`
        进同一个排序键（`LIST_ORDER`），两者必须由同一台主机的 Python 写。

        调用方是 `services/file_service.py`，它自己的事务里执行（见
        `TOUCH_NOTEBOOK_SQL` 的注释）；笔记本行不在时不报错——并发删除下「没顶到」
        与「本来就没有」对调用方是一回事。
        """
        await session.execute(
            text(TOUCH_NOTEBOOK_SQL),
            {"now": now, "notebook_id": notebook_id},
        )

    async def file_ids(self, session, notebook_id: uuid.UUID) -> list[Any]:
        """笔记本引用的全部 file_id（去重）。"""
        return list(
            (
                await session.execute(
                    text(
                        "SELECT DISTINCT file_id FROM notebook_files "
                        "WHERE notebook_id = :notebook_id"
                    ),
                    {"notebook_id": notebook_id},
                )
            ).scalars()
        )

    async def delete(self, session, notebook_id: uuid.UUID) -> None:
        """删 notebooks 行；messages / generation_runs / notebook_files 由外键级联带走。"""
        await session.execute(
            text("DELETE FROM notebooks WHERE id = :notebook_id"),
            {"notebook_id": notebook_id},
        )
