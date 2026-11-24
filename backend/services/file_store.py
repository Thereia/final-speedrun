"""文件落盘与孤儿回收的唯一实现。

两个删除入口（移除单个文件 / 删整个笔记本）都经过这里：引用计数归零才删
chunks 与 files 行，磁盘删除统一做目录白名单。事务边界仍归调用方。
"""

from __future__ import annotations

import uuid
from pathlib import Path

import structlog
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

logger = structlog.get_logger()

# 新模型的文件落盘目录（相对 backend 工作目录）。
FILE_STORE_DIR = Path("./uploads/files")


def remove_stored_file(
    file_path: str | Path | None, file_store_dir: str | Path
) -> None:
    """删除存储目录内的物理文件；越界拒绝，失败只记日志。"""
    if not file_path:
        return
    target = Path(file_path)
    try:
        root = Path(file_store_dir).resolve()
        resolved = target.resolve()
        if not resolved.is_relative_to(root):
            logger.warning(
                "file_outside_store", file_path=str(target), file_store=str(root)
            )
            return
        if resolved.is_file():
            resolved.unlink()
            logger.info("file_removed", file_path=str(resolved))
    except OSError as exc:
        logger.warning(
            "file_remove_failed", file_path=str(file_path), error=str(exc)
        )


async def delete_orphaned_file(
    session: AsyncSession, *, file_id: uuid.UUID, user_id: str
) -> tuple[bool, str | None]:
    """引用归零则删该文件的 chunks 与 files 行，返回 (是否删了 files 行, file_path)。

    调用方必须先删掉自己的 notebook_files 关系：「最后一个引用」按当前库状态判定。
    """
    remaining = (
        await session.execute(
            text("SELECT COUNT(*) FROM notebook_files WHERE file_id = :file_id"),
            {"file_id": file_id},
        )
    ).scalar_one()
    if remaining:
        return False, None

    # 显式删 chunks：不依赖数据库外键是否带 ON DELETE CASCADE
    await session.execute(
        text("DELETE FROM chunks WHERE file_id = :file_id"), {"file_id": file_id}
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
    if deleted is None:
        return False, None
    return True, deleted[0]
