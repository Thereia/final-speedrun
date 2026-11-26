"""文件落盘与孤儿回收的唯一实现。

两个删除入口（移除单个文件 / 删整个笔记本）都经过这里：引用计数归零才删
chunks 与 files 行，磁盘删除统一做目录白名单。事务边界仍归调用方。

页图（S2）也在这里：`uploads/files/pages/{file_id}/{页}-{序号}.{ext}`。图比原文深一层，
所以「删文件」必须把那一层也带走——`remove_file_artifacts` 是唯一入口。
"""

from __future__ import annotations

import shutil
import uuid
from pathlib import Path
from typing import Iterable

import structlog
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

logger = structlog.get_logger()

# 新模型的文件落盘目录（相对 backend 工作目录）。
FILE_STORE_DIR = Path("./uploads/files")

# 页图的子目录名（在 file_store_dir 之下，与原文同级）
PAGE_IMAGE_SUBDIR = "pages"


def page_image_dir(file_store_dir: str | Path, file_id) -> Path:
    """`<file_store_dir>/pages/{file_id}`。页图布局只有这一个函数说了算。"""
    return Path(file_store_dir) / PAGE_IMAGE_SUBDIR / str(file_id)


def write_page_images(
    file_store_dir: str | Path, file_id, images: Iterable
) -> Path | None:
    """把抽出来的图写到 `pages/{file_id}/`，返回目录（没有图时返回 None）。

    **先清空同名目录**：S4 重切会带着同一个 `file_id` 再抽一次，旧图（张数可能更多）
    不删就会和新图混在一起，库里只写了新张数。这一步也是「先删该文件的行与目录、
    再写」的那一半，幂等键就是 `file_id`。
    """
    images = list(images)
    directory = page_image_dir(file_store_dir, file_id)
    if directory.is_dir():
        shutil.rmtree(directory, ignore_errors=True)
    if not images:
        return None

    directory.mkdir(parents=True, exist_ok=True)
    for image in images:
        (directory / image.filename).write_bytes(image.data)
    logger.info(
        "page_images_written",
        file_id=str(file_id),
        images=len(images),
        directory=str(directory),
    )
    return directory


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


def remove_file_artifacts(
    file_path: str | Path | None, file_store_dir: str | Path
) -> None:
    """删原文件**与它的页图目录**（`pages/{file_id}/`）。

    为什么不是只删原文：图比原文深一层（`pages/{file_id}/`），只删原文会留下一个
    永远没人认领的图目录——`sweep_orphan_files` 只清「没有 files 行」的目录，而这一份
    的行是刚删掉的，要等下一次启动才扫到。账户注销的级联删同样走这条路。
    """
    remove_stored_file(file_path, file_store_dir)
    if not file_path:
        return

    # 目录名就是 files.id，而落盘文件名是 `{file_id}{后缀}`
    file_id = Path(file_path).stem
    try:
        root = Path(file_store_dir).resolve()
        directory = page_image_dir(file_store_dir, file_id).resolve()
        if not directory.is_relative_to(root):
            logger.warning(
                "page_image_dir_outside_store",
                file_path=str(file_path),
                file_store=str(root),
            )
            return
        if directory.is_dir():
            shutil.rmtree(directory)
            logger.info("page_images_removed", file_id=file_id, directory=str(directory))
    except OSError as exc:
        logger.warning(
            "page_images_remove_failed", file_path=str(file_path), error=str(exc)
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
    # 页图同理：外键虽然带 CASCADE，但历史库的 DDL 未必有；图的**文件**由调用方
    # 在事务提交后用 remove_file_artifacts 删（路径只有它知道根目录）
    await session.execute(
        text("DELETE FROM page_images WHERE file_id = :file_id"), {"file_id": file_id}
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
