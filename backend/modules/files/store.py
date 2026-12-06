
from __future__ import annotations

import shutil
import uuid
from pathlib import Path
from typing import Iterable

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from modules.files.repository import FileRepository

logger = structlog.get_logger()

_repository = FileRepository()

from config import is_local_mode  # noqa: E402  放在常量前，避免循环导入

FILE_STORE_DIR = Path("./uploads/local/files") if is_local_mode() else Path("./uploads/files")

PAGE_IMAGE_SUBDIR = "pages"


def page_image_dir(file_store_dir: str | Path, file_id) -> Path:
    return Path(file_store_dir) / PAGE_IMAGE_SUBDIR / str(file_id)


def write_page_images(
    file_store_dir: str | Path, file_id, images: Iterable
) -> Path | None:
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
    remove_stored_file(file_path, file_store_dir)
    if not file_path:
        return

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
    if await _repository.reference_count(session, file_id):
        return False, None

    await _repository.delete_chunks(session, file_id)
    await _repository.delete_page_images(session, file_id)
    return await _repository.delete_file(session, file_id=file_id, user_id=user_id)
