"""笔记本用例编排：创建 / 列表 / 详情 / 改名 / 置顶 / 归档 / 删除。

「会话」这一层已经合并进笔记本：一个笔记本就是一段对话，置顶、归档、重命名、
删除都落在 notebooks 上，列表排序也由本模块统一口径（见 LIST_ORDER）。
网页层只做参数与身份注入，归属校验、文件计数、引用计数清理都在这里。
只服务新模型（notebooks / files / notebook_files / chunks / messages）——旧
documents 链路已在 T3 删除，`migrations/002_drop_legacy_tables.py` 负责清理旧表。
"""

from __future__ import annotations

import uuid
from datetime import datetime
from pathlib import Path

import structlog
from sqlalchemy import text

from exceptions import NotFoundException, ValidationError
from storage.database import get_session

logger = structlog.get_logger()

TITLE_MAX_LENGTH = 200

# 列表排序口径（唯一一处）：置顶优先，其次「最近消息时间」，没聊过的回落到
# updated_at（上传/改名会把 updated_at 顶起来，所以新建的空笔记本也排得上去）。
# 聊天只写 last_message_at，不写 updated_at；两者别混。
LIST_ORDER = "n.is_pinned DESC, COALESCE(n.last_message_at, n.updated_at) DESC"

# 新模型的文件落盘目录（相对 backend 工作目录）。
# 与旧链路的 ./uploads/ 分开：双轨期两套数据各自删除自己的文件，互不牵连。
FILE_STORE_DIR = Path("./uploads/files")


class NotebookService:
    """笔记本（以及笔记本内文件关系）的用例编排。"""

    def __init__(self, session_factory=get_session, file_store_dir=None) -> None:
        self._session = session_factory
        self.file_store_dir = (
            Path(file_store_dir) if file_store_dir is not None else FILE_STORE_DIR
        )

    # ------------------------------------------------------------------
    # 校验 / 工具
    # ------------------------------------------------------------------

    @staticmethod
    def _normalize_title(title: str | None) -> str:
        normalized = (title or "").strip()
        if not normalized:
            raise ValidationError("笔记本标题不能为空")
        if len(normalized) > TITLE_MAX_LENGTH:
            raise ValidationError(f"笔记本标题过长（最多 {TITLE_MAX_LENGTH} 字）")
        return normalized

    @staticmethod
    def _parse_uuid(value: str, message: str = "笔记本不存在") -> uuid.UUID:
        try:
            return uuid.UUID(str(value))
        except (TypeError, ValueError):
            raise NotFoundException(message) from None

    @staticmethod
    def _iso(value: datetime | None) -> str | None:
        return value.isoformat() if value is not None else None

    @staticmethod
    def _summary(row) -> dict:
        """一行 notebooks（带 file_count / message_count）→ 对外摘要。

        两个计数由 SQL 的相关子查询给出，所以这里只做字段搬运与布尔化。
        """
        return {
            "notebook_id": str(row["id"]),
            "title": row["title"],
            "created_at": NotebookService._iso(row["created_at"]),
            "updated_at": NotebookService._iso(row["updated_at"]),
            "last_message_at": NotebookService._iso(row["last_message_at"]),
            "file_count": row["file_count"],
            "message_count": row["message_count"],
            "is_pinned": bool(row["is_pinned"]),
            # 归档只暴露成布尔：时间戳是内部实现，前端只需要「在不在归档分组」
            "is_archived": row["archived_at"] is not None,
        }

    # ------------------------------------------------------------------
    # 归属
    # ------------------------------------------------------------------

    async def require_notebook(self, notebook_id: str, user_id: str) -> dict:
        """取笔记本并校验归属：不存在与他人所有，一律 404。

        刻意不区分 403：只要「不是我的」和「根本不存在」长得不一样，notebook_id
        就成了一条跨用户探测信道。FileService 与对话链路都复用这个入口，所以所有
        入口的归属口径只有这一处定义。
        """
        nid = self._parse_uuid(notebook_id)
        async with self._session() as session:
            row = (
                await session.execute(
                    text(
                        "SELECT id, user_id, title, created_at, updated_at, "
                        "       is_pinned, archived_at, last_message_at "
                        "FROM notebooks WHERE id = :notebook_id AND user_id = :user_id"
                    ),
                    {"notebook_id": nid, "user_id": user_id},
                )
            ).mappings().first()

        if row is None:
            raise NotFoundException("笔记本不存在")
        return {
            "notebook_id": str(row["id"]),
            "user_id": row["user_id"],
            "title": row["title"],
            "created_at": self._iso(row["created_at"]),
            "updated_at": self._iso(row["updated_at"]),
            "last_message_at": self._iso(row["last_message_at"]),
            "is_pinned": bool(row["is_pinned"]),
            "is_archived": row["archived_at"] is not None,
        }

    # ------------------------------------------------------------------
    # CRUD
    # ------------------------------------------------------------------

    async def create(self, user_id: str, title: str) -> dict:
        title = self._normalize_title(title)
        notebook_id = uuid.uuid4()
        now = datetime.utcnow()

        async with self._session() as session:
            await session.execute(
                text(
                    "INSERT INTO notebooks "
                    "(id, user_id, title, created_at, updated_at, is_pinned) "
                    "VALUES (:id, :user_id, :title, :now, :now, false)"
                ),
                {"id": notebook_id, "user_id": user_id, "title": title, "now": now},
            )

        logger.info(
            "notebook_created", notebook_id=str(notebook_id), user_id=user_id
        )
        return {
            "notebook_id": str(notebook_id),
            "title": title,
            "created_at": self._iso(now),
            "updated_at": self._iso(now),
            "last_message_at": None,
            "file_count": 0,
            "message_count": 0,
            "is_pinned": False,
            "is_archived": False,
        }

    async def list_for_user(self, user_id: str) -> list[dict]:
        """当前用户的笔记本列表：排序口径见 LIST_ORDER。

        已归档的笔记本**照样返回**（is_archived=True）：前端自己分组，服务端不帮它
        过滤，排序口径也不因归档而变。
        """
        async with self._session() as session:
            rows = (
                await session.execute(
                    text(
                        "SELECT n.id, n.title, n.created_at, n.updated_at, "
                        "       n.last_message_at, n.is_pinned, n.archived_at, "
                        "       (SELECT COUNT(*) FROM notebook_files nf "
                        "        WHERE nf.notebook_id = n.id) AS file_count, "
                        "       (SELECT COUNT(*) FROM messages m "
                        "        WHERE m.notebook_id = n.id) AS message_count "
                        "FROM notebooks n "
                        "WHERE n.user_id = :user_id "
                        f"ORDER BY {LIST_ORDER}"
                    ),
                    {"user_id": user_id},
                )
            ).mappings().all()

        return [self._summary(row) for row in rows]

    async def get(self, notebook_id: str, user_id: str) -> dict:
        notebook = await self.require_notebook(notebook_id, user_id)

        async with self._session() as session:
            counts = (
                await session.execute(
                    text(
                        "SELECT (SELECT COUNT(*) FROM notebook_files nf "
                        "        WHERE nf.notebook_id = :notebook_id) AS file_count, "
                        "       (SELECT COUNT(*) FROM messages m "
                        "        WHERE m.notebook_id = :notebook_id) AS message_count"
                    ),
                    {"notebook_id": uuid.UUID(notebook["notebook_id"])},
                )
            ).mappings().one()

            rows = (
                await session.execute(
                    text(
                        "SELECT nf.file_id, "
                        "       COALESCE(nf.display_name, f.original_filename) AS title, "
                        "       f.doc_type, f.category, COUNT(c.id) AS chunk_count, "
                        "       nf.added_at, nf.is_enabled "
                        "FROM notebook_files nf "
                        "JOIN files f ON f.id = nf.file_id "
                        "LEFT JOIN chunks c ON c.file_id = nf.file_id "
                        "WHERE nf.notebook_id = :notebook_id "
                        "GROUP BY nf.file_id, nf.display_name, f.original_filename, "
                        "         f.doc_type, f.category, nf.added_at, nf.is_enabled "
                        "ORDER BY nf.added_at"
                    ),
                    {"notebook_id": uuid.UUID(notebook["notebook_id"])},
                )
            ).mappings().all()

        return {
            "notebook_id": notebook["notebook_id"],
            "title": notebook["title"],
            "created_at": notebook["created_at"],
            "updated_at": notebook["updated_at"],
            "last_message_at": notebook["last_message_at"],
            "file_count": counts["file_count"],
            "message_count": counts["message_count"],
            "is_pinned": notebook["is_pinned"],
            "is_archived": notebook["is_archived"],
            "files": [
                {
                    "file_id": str(row["file_id"]),
                    "title": row["title"],
                    "doc_type": row["doc_type"],
                    "category": row["category"],
                    "chunk_count": row["chunk_count"],
                    "is_enabled": row["is_enabled"],
                    "added_at": self._iso(row["added_at"]),
                }
                for row in rows
            ],
        }

    async def update(
        self,
        notebook_id: str,
        user_id: str,
        *,
        title: str | None = None,
        is_pinned: bool | None = None,
        is_archived: bool | None = None,
    ) -> dict:
        """改标题 / 置顶 / 归档状态（只改传入的字段），返回更新后的摘要。

        title 与 is_pinned 走 COALESCE：「没传」= NULL = 保持原值，false 是有效值。
        archived_at 不能这么写——取消归档要把列写回 NULL，而 COALESCE 的 NULL
        语义正好是「保持原值」。所以用 CASE 区分三态：没传保持、true 写当前时间、
        false 写 NULL。CAST 不能省：asyncpg 无法推断 NULL 参数的类型。

        时间用 now() AT TIME ZONE 'UTC' 而不是裸 now()：now() 是 timestamptz，直接
        存进 timestamp 列会按服务器 TimeZone 换算（本机是 +08），与 created_at
        （Python utcnow）差一个时区。这里固定成 UTC 的 naive 时间，同表同一把尺子。

        改标题同时把 updated_at 顶到当前时间（重命名是一次主动编辑）；置顶 / 归档
        不算编辑，不动 updated_at，否则一次「归档」会把排序口径里的回落时间改掉。
        """
        notebook = await self.require_notebook(notebook_id, user_id)
        nid = uuid.UUID(notebook["notebook_id"])
        normalized_title = self._normalize_title(title) if title is not None else None

        async with self._session() as session:
            row = (
                await session.execute(
                    text(
                        "UPDATE notebooks "
                        "SET title = COALESCE(CAST(:title AS varchar), title), "
                        "    updated_at = CASE WHEN CAST(:title AS varchar) IS NULL "
                        "        THEN updated_at "
                        "        ELSE now() AT TIME ZONE 'UTC' END, "
                        "    is_pinned = COALESCE(CAST(:is_pinned AS boolean), is_pinned), "
                        "    archived_at = CASE CAST(:is_archived AS boolean) "
                        "        WHEN true THEN now() AT TIME ZONE 'UTC' "
                        "        WHEN false THEN NULL "
                        "        ELSE archived_at "
                        "    END "
                        "WHERE id = :nid AND user_id = :user_id "
                        "RETURNING id, title, created_at, updated_at, "
                        "  last_message_at, is_pinned, archived_at, "
                        "  (SELECT COUNT(*) FROM notebook_files nf "
                        "   WHERE nf.notebook_id = notebooks.id) AS file_count, "
                        "  (SELECT COUNT(*) FROM messages m "
                        "   WHERE m.notebook_id = notebooks.id) AS message_count"
                    ),
                    {
                        "title": normalized_title,
                        "is_pinned": is_pinned,
                        "is_archived": is_archived,
                        "nid": nid,
                        "user_id": user_id,
                    },
                )
            ).mappings().first()

        # 归属判定之后行被并发删掉：结果与「本来就没有」一致
        if row is None:
            raise NotFoundException("笔记本不存在")

        logger.info(
            "notebook_updated",
            notebook_id=str(nid),
            title_changed=normalized_title is not None,
            is_pinned=is_pinned,
            is_archived=is_archived,
        )
        return self._summary(row)

    async def delete(self, notebook_id: str, user_id: str) -> None:
        """删笔记本，并回收因此「引用归零」的文件。

        引用计数语义与 DELETE /notebooks/{nid}/files/{fid} 一致：只要还有别的
        笔记本引用某个 file，就只删本笔记本的关系；归零的 file 才连同 chunks
        与落盘文件一起清掉，避免留下没人引用的孤儿文件。

        messages / generation_runs / notebook_files 由外键 ON DELETE CASCADE 带走
        （generation_runs 的外键由 migrations/011 补上），所以删完之后本笔记本的
        messages 与 generation_runs 行数都是 0。
        """
        notebook = await self.require_notebook(notebook_id, user_id)
        nid = uuid.UUID(notebook["notebook_id"])
        orphan_paths: list[str] = []

        async with self._session() as session:
            file_ids = [
                row[0]
                for row in (
                    await session.execute(
                        text(
                            "SELECT DISTINCT file_id FROM notebook_files "
                            "WHERE notebook_id = :notebook_id"
                        ),
                        {"notebook_id": nid},
                    )
                ).all()
            ]

            # messages / generation_runs / notebook_files 由外键 ON DELETE CASCADE 带走
            await session.execute(
                text("DELETE FROM notebooks WHERE id = :notebook_id"),
                {"notebook_id": nid},
            )

            for file_id in file_ids:
                remaining = (
                    await session.execute(
                        text(
                            "SELECT COUNT(*) FROM notebook_files "
                            "WHERE file_id = :file_id"
                        ),
                        {"file_id": file_id},
                    )
                ).scalar_one()
                if remaining:
                    continue

                await session.execute(
                    text("DELETE FROM chunks WHERE file_id = :file_id"),
                    {"file_id": file_id},
                )
                deleted = (
                    await session.execute(
                        text(
                            "DELETE FROM files "
                            "WHERE id = :file_id AND user_id = :user_id "
                            "RETURNING file_path"
                        ),
                        {"file_id": file_id, "user_id": user_id},
                    )
                ).first()
                if deleted is not None:
                    orphan_paths.append(deleted[0])

        for path in orphan_paths:
            self._remove_stored_file(path)

        logger.info(
            "notebook_deleted",
            notebook_id=str(nid),
            user_id=user_id,
            files_removed=len(orphan_paths),
        )

    # ------------------------------------------------------------------
    # 落盘文件
    # ------------------------------------------------------------------

    def _remove_stored_file(self, file_path: str | Path | None) -> None:
        """删除本项目文件存储目录内的物理文件；只记日志，不抛异常。

        只删 file_store_dir 内的文件：file_path 来自数据库，万一被写坏成任意
        路径，也不该让删除接口变成任意文件删除器。
        """
        if not file_path:
            return

        target = Path(file_path)
        try:
            root = self.file_store_dir.resolve()
            resolved = target.resolve()
            if not resolved.is_relative_to(root):
                logger.warning(
                    "notebook_file_outside_store",
                    file_path=str(target),
                    file_store=str(root),
                )
                return
            if resolved.is_file():
                resolved.unlink()
                logger.info("notebook_file_removed", file_path=str(resolved))
        except OSError as exc:
            logger.warning(
                "notebook_file_remove_failed",
                file_path=str(file_path),
                error=str(exc),
            )


# 进程级单例：无状态，HTTP 层直接复用
notebook_service = NotebookService()
