"""笔记本用例编排：创建 / 列表 / 详情 / 改名 / 置顶 / 归档 / 删除。

「会话」这一层已经合并进笔记本：一个笔记本就是一段对话，置顶、归档、重命名、
删除都落在 notebooks 上，列表排序口径在 storage/notebook_repository.py（LIST_ORDER）。
网页层只做参数与身份注入，归属校验、文件计数、引用计数清理都在这里。
只服务新模型（notebooks / files / notebook_files / chunks / messages）——旧
documents 链路已在 T3 删除，`migrations/002_drop_legacy_tables.py` 负责清理旧表。
"""

from __future__ import annotations

import uuid
from datetime import datetime
from pathlib import Path

import structlog

from domain import uuid_text
from exceptions import NotFoundException, ValidationError
from modules.files.store import FILE_STORE_DIR, delete_orphaned_file, remove_file_artifacts
from time_text import to_iso
from storage.database import get_session
from modules.notebook.repository import NotebookRepository

logger = structlog.get_logger()

TITLE_MAX_LENGTH = 200


class NotebookService:
    """笔记本（以及笔记本内文件关系）的用例编排。"""

    def __init__(
        self,
        session_factory=get_session,
        file_store_dir=None,
        repository: NotebookRepository | None = None,
    ) -> None:
        self._session = session_factory
        # SQL 在 storage/notebook_repository.py；这里只做校验、编排与错误映射。
        self.repository = repository or NotebookRepository()
        self.file_store_dir = (
            Path(file_store_dir) if file_store_dir is not None else FILE_STORE_DIR
        )

    # ------------------------------------------------------------------
    # 校验 / 工具
    # ------------------------------------------------------------------

    async def touch_last_message_at(self, session, notebook_id, now) -> None:
        """聊天把「最后一次对话」的时间推到这一刻。写入口在本模块。"""
        await self.repository.touch_last_message_at(
            session, notebook_id=notebook_id, now=now
        )

    async def touch(self, session, notebook_id, now) -> None:
        """更新笔记本的 updated_at。

        别家模块（files）不直接碰 notebooks 表，改走这里——表的写入口只有本模块。
        """
        await self.repository.touch(session, notebook_id, now)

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
    def _iso(value) -> str | None:
        # SQLite 的 text() 查询回来是文本，PG 是 datetime，出口统一（见 services/time_text.py）
        return to_iso(value)

    @staticmethod
    def _summary(row) -> dict:
        """一行 notebooks（带 file_count / message_count）→ 对外摘要。

        两个计数由 SQL 的相关子查询给出，所以这里只做字段搬运与布尔化。
        """
        return {
            "notebook_id": uuid_text(row["id"]),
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
            row = await self.repository.get(session, nid, user_id)

        if row is None:
            raise NotFoundException("笔记本不存在")
        return {
            "notebook_id": uuid_text(row["id"]),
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
            await self.repository.create(
                session,
                notebook_id=notebook_id,
                user_id=user_id,
                title=title,
                now=now,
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
        """当前用户的笔记本列表：排序口径见 repository 的 LIST_ORDER。

        已归档的笔记本**照样返回**（is_archived=True）：前端自己分组，服务端不帮它
        过滤，排序口径也不因归档而变。
        """
        async with self._session() as session:
            rows = await self.repository.list_for_user(session, user_id)

        return [self._summary(row) for row in rows]

    async def get(self, notebook_id: str, user_id: str) -> dict:
        notebook = await self.require_notebook(notebook_id, user_id)

        async with self._session() as session:
            counts = await self.repository.counts(
                session, uuid.UUID(notebook["notebook_id"])
            )
            rows = await self.repository.list_files(
                session, uuid.UUID(notebook["notebook_id"])
            )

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
                    "file_id": uuid_text(row["file_id"]),
                    "title": row["title"],
                    "doc_type": row["doc_type"],
                    "category": row["category"],
                    "chunk_count": row["chunk_count"],
                    "is_enabled": row["is_enabled"],
                    "added_at": self._iso(row["added_at"]),
                    # 试卷导入成什么样（P2 §7）：前端据此写「已按题导入 12 题」/
                    # 「按页导入，共 5 页」/「下次出题时整理」。课件这四个数恒为空，
                    # 但仍然原样传出去——判定只写在前端一份，后端不做分支
                    "exam_layout": row.get("exam_layout"),
                    "exam_question_count": int(row.get("exam_question_count") or 0),
                    "exam_page_count": int(row.get("exam_page_count") or 0),
                    "exam_classified_count": int(
                        row.get("exam_classified_count") or 0
                    ),
                    "exam_unclassified_count": int(
                        row.get("exam_unclassified_count") or 0
                    ),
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

        三态语义（NULL = 保持原值、false 是有效值）与 SQL 细节见
        storage/notebook_repository.py；这里只做标题校验、404 映射，并把「现在几点」
        从这一侧传下去——不再让 SQL 自己去读数据库服务器的钟。

        时间必须在这里取（Python `utcnow()`）而不是在 SQL 里取，理由见
        repository.update 的说明：updated_at 会和 last_message_at 进同一个排序键比较，
        而后者一直是本机 Python 写的。
        """
        notebook = await self.require_notebook(notebook_id, user_id)
        nid = uuid.UUID(notebook["notebook_id"])
        normalized_title = self._normalize_title(title) if title is not None else None
        # 与 create() 同一个时间源（datetime.utcnow），别再换一把尺子
        now = datetime.utcnow()

        async with self._session() as session:
            row = await self.repository.update(
                session,
                notebook_id=nid,
                user_id=user_id,
                title=normalized_title,
                is_pinned=is_pinned,
                is_archived=is_archived,
                now=now,
            )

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
            file_ids = await self.repository.file_ids(session, nid)
            await self.repository.delete(session, nid)

            for file_id in file_ids:
                deleted, file_path = await delete_orphaned_file(
                    session, file_id=file_id, user_id=user_id
                )
                if deleted:
                    orphan_paths.append(file_path)

        for path in orphan_paths:
            remove_file_artifacts(path, self.file_store_dir)

        logger.info(
            "notebook_deleted",
            notebook_id=str(nid),
            user_id=user_id,
            files_removed=len(orphan_paths),
        )

    # 磁盘删除与孤儿回收在 services/file_store.py：两个删除入口共用一份实现。


# 进程级单例：无状态，HTTP 层直接复用
notebook_service = NotebookService()
