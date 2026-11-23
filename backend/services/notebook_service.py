"""笔记本用例编排：创建 / 列表 / 详情 / 改名 / 删除。

网页层只做参数与身份注入，归属校验、文件计数、引用计数清理都在这里。
只服务新模型（notebooks / files / notebook_files / chunks）——旧 documents 链路
已在 T3 删除，`migrations/002_drop_legacy_tables.py` 负责清理对应的旧表。
"""

from __future__ import annotations

import uuid
from datetime import datetime
from pathlib import Path

import structlog
from sqlalchemy import text

from exceptions import NotFoundException, PermissionException, ValidationError
from storage.database import get_session

logger = structlog.get_logger()

TITLE_MAX_LENGTH = 200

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

    # ------------------------------------------------------------------
    # 归属
    # ------------------------------------------------------------------

    async def require_notebook(self, notebook_id: str, user_id: str) -> dict:
        """取笔记本并校验归属：不存在 404、他人所有 403。

        FileService 复用这个入口，保证「文件接口的 403/404」与笔记本接口同口径。
        """
        nid = self._parse_uuid(notebook_id)
        async with self._session() as session:
            row = (
                await session.execute(
                    text(
                        "SELECT id, user_id, title, created_at, updated_at "
                        "FROM notebooks WHERE id = :notebook_id"
                    ),
                    {"notebook_id": nid},
                )
            ).mappings().first()

        if row is None:
            raise NotFoundException("笔记本不存在")
        if row["user_id"] != user_id:
            raise PermissionException("无权访问该笔记本")
        return {
            "notebook_id": str(row["id"]),
            "user_id": row["user_id"],
            "title": row["title"],
            "created_at": self._iso(row["created_at"]),
            "updated_at": self._iso(row["updated_at"]),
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
                    "INSERT INTO notebooks (id, user_id, title, created_at, updated_at) "
                    "VALUES (:id, :user_id, :title, :now, :now)"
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
            "file_count": 0,
        }

    async def list_for_user(self, user_id: str) -> list[dict]:
        async with self._session() as session:
            rows = (
                await session.execute(
                    text(
                        "SELECT n.id, n.title, n.created_at, n.updated_at, "
                        "       COUNT(nf.id) AS file_count "
                        "FROM notebooks n "
                        "LEFT JOIN notebook_files nf ON nf.notebook_id = n.id "
                        "WHERE n.user_id = :user_id "
                        "GROUP BY n.id "
                        "ORDER BY n.updated_at DESC, n.created_at DESC"
                    ),
                    {"user_id": user_id},
                )
            ).mappings().all()

        return [
            {
                "notebook_id": str(row["id"]),
                "title": row["title"],
                "created_at": self._iso(row["created_at"]),
                "updated_at": self._iso(row["updated_at"]),
                "file_count": row["file_count"],
            }
            for row in rows
        ]

    async def get(self, notebook_id: str, user_id: str) -> dict:
        notebook = await self.require_notebook(notebook_id, user_id)

        async with self._session() as session:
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

    async def rename(self, notebook_id: str, user_id: str, title: str) -> dict:
        notebook = await self.require_notebook(notebook_id, user_id)
        title = self._normalize_title(title)
        notebook_id_uuid = uuid.UUID(notebook["notebook_id"])
        now = datetime.utcnow()

        async with self._session() as session:
            await session.execute(
                text(
                    "UPDATE notebooks SET title = :title, updated_at = :now "
                    "WHERE id = :notebook_id"
                ),
                {"title": title, "now": now, "notebook_id": notebook_id_uuid},
            )
            file_count = (
                await session.execute(
                    text(
                        "SELECT COUNT(*) FROM notebook_files "
                        "WHERE notebook_id = :notebook_id"
                    ),
                    {"notebook_id": notebook_id_uuid},
                )
            ).scalar_one()

        logger.info(
            "notebook_renamed", notebook_id=str(notebook_id_uuid), user_id=user_id
        )
        return {
            "notebook_id": str(notebook_id_uuid),
            "title": title,
            "created_at": notebook["created_at"],
            "updated_at": self._iso(now),
            "file_count": file_count,
        }

    async def delete(self, notebook_id: str, user_id: str) -> None:
        """删笔记本，并回收因此「引用归零」的文件。

        引用计数语义与 DELETE /notebooks/{nid}/files/{fid} 一致：只要还有别的
        笔记本引用某个 file，就只删本笔记本的关系；归零的 file 才连同 chunks
        与落盘文件一起清掉，避免留下没人引用的孤儿文件。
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

            # conversations / messages / notebook_files 由外键 ON DELETE CASCADE 带走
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
