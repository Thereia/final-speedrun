
from __future__ import annotations

import hashlib
import uuid
from datetime import datetime
from pathlib import Path

import structlog
from sqlalchemy.exc import IntegrityError

from exceptions import NotFoundException, ValidationError
from parsers.ingestion import FileIngestionService
from modules.exam.classify import schedule_classify
from modules.exam.split import schedule_split as schedule_exam_split
from modules.files.points import FilePointsService
from modules.files.store import FILE_STORE_DIR, PAGE_IMAGE_SUBDIR, delete_orphaned_file, remove_file_artifacts
from modules.notebook.service import NotebookService, notebook_service
from storage.database import get_session
from modules.files.repository import FileRepository
from modules.notebook.service import NotebookService

logger = structlog.get_logger()

MAX_FILENAME_CHARS = 200

SUPPORTED_SUFFIXES = {".pdf", ".docx", ".md", ".markdown", ".txt"}

MEDIA_TYPES = {
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "md": "text/markdown; charset=utf-8",
    "markdown": "text/markdown; charset=utf-8",
    "txt": "text/plain; charset=utf-8",
}


class FileService:

    def __init__(
        self,
        notebook_service: NotebookService | None = None,
        ingestion_service: FileIngestionService | None = None,
        session_factory=get_session,
        file_store_dir: Path | str | None = None,
    ) -> None:
        self.notebook_service = notebook_service or NotebookService()
        self.ingestion_service = ingestion_service or FileIngestionService()
        self._session = session_factory
        self.repository = FileRepository()
        self._file_points = FilePointsService(session_factory=session_factory)
        self.file_store_dir = (
            Path(file_store_dir) if file_store_dir is not None else FILE_STORE_DIR
        )
        self.file_store_dir.mkdir(parents=True, exist_ok=True)


    async def set_exam_layout(self, session, file_id, layout) -> None:
        await self.repository.set_exam_layout(session, file_id, layout)

    async def quiz_source_file_ids(self, session, **kwargs):
        return await self.repository.quiz_source_file_ids(session, **kwargs)

    async def sampled_chunks(self, session, **kwargs):
        return await self.repository.sampled_chunks(session, **kwargs)

    async def upload(
        self,
        *,
        notebook_id: str,
        user_id: str,
        filename: str,
        content: bytes,
        category: str = "material",
    ) -> dict:
        await self.notebook_service.require_notebook(notebook_id, user_id)

        if category not in ("material", "exam"):
            raise ValidationError("文件类型只能是 material（课件）或 exam（试卷/作业）")

        safe_name = Path(filename or "").name.strip()
        suffix = Path(safe_name).suffix.lower()
        if suffix not in SUPPORTED_SUFFIXES:
            raise ValidationError("只支持 PDF、DOCX、Markdown（.md/.markdown）与 TXT 格式")
        if not content:
            raise ValidationError("文件内容为空")
        if len(safe_name) > MAX_FILENAME_CHARS:
            raise ValidationError(
                f"文件名过长（最多 {MAX_FILENAME_CHARS} 个字符），请改短后重试"
            )

        sha256 = hashlib.sha256(content).hexdigest()
        existing = await self._find_file(user_id, sha256, category)

        if existing is not None:
            file_id = existing["file_id"]
            chunk_count = existing["chunk_count"]
            deduped = True
            logger.info(
                "file_deduped",
                user_id=user_id,
                file_id=str(file_id),
                sha256=sha256[:12],
                notebook_id=notebook_id,
            )
        else:
            file_id = uuid.uuid4()
            save_path = self.file_store_dir / f"{file_id}{suffix}"
            save_path.write_bytes(content)
            try:
                result = await self.ingestion_service.ingest(
                    file_id=file_id,
                    file_path=str(save_path),
                    user_id=user_id,
                    original_filename=safe_name,
                    sha256=sha256,
                    size=len(content),
                    category=category,
                    file_store_dir=self.file_store_dir,
                )
            except IntegrityError:
                self._remove_stored_file(save_path)
                existing = await self._find_file(user_id, sha256, category)
                if existing is None:
                    raise
                file_id = existing["file_id"]
                chunk_count = existing["chunk_count"]
                deduped = True
            except BaseException:
                self._remove_stored_file(save_path)
                raise
            else:
                chunk_count = result.chunk_count
                deduped = False

        await self._attach_file(notebook_id, file_id, safe_name)
        await self._touch_notebook(notebook_id)

        if category == "exam" and not deduped:
            schedule_exam_split(str(file_id), session_factory=self._session)

        return {
            "file_id": str(file_id),
            "title": safe_name,
            "chunk_count": chunk_count,
            "deduped": deduped,
            "category": category,
        }


    async def set_enabled(
        self, *, notebook_id: str, user_id: str, file_id: str, enabled: bool
    ) -> None:
        await self.notebook_service.require_notebook(notebook_id, user_id)

        nid = _uuid_or_none(notebook_id)
        if nid is None:
            raise NotFoundException("笔记本不存在")
        fid = _uuid_or_none(file_id)
        if fid is None:
            raise NotFoundException("文件不在该笔记本中")

        async with self._session() as session:
            updated = await self.repository.set_enabled(
                session, notebook_id=nid, file_id=fid, enabled=enabled
            )
            if updated == 0:
                raise NotFoundException("文件不在该笔记本中")

    async def remove(self, *, notebook_id: str, user_id: str, file_id: str) -> None:
        await self.notebook_service.require_notebook(notebook_id, user_id)

        nid = _uuid_or_none(notebook_id)
        if nid is None:
            raise NotFoundException("笔记本不存在")
        fid = _uuid_or_none(file_id)
        if fid is None:
            raise NotFoundException("文件不在该笔记本中")

        orphan_path: str | None = None
        relation_deleted = False
        async with self._session() as session:
            removed = await self.repository.detach(
                session, notebook_id=nid, file_id=fid
            )
            relation_deleted = removed > 0

            if relation_deleted:
                _, orphan_path = await delete_orphaned_file(
                    session, file_id=fid, user_id=user_id
                )

                await self.notebook_service.touch(session, nid, datetime.utcnow())

        if not relation_deleted:
            raise NotFoundException("文件不在该笔记本中")

        if orphan_path is not None:
            self._remove_stored_file(orphan_path)

        logger.info(
            "file_removed_from_notebook",
            notebook_id=str(nid),
            file_id=str(fid),
            user_id=user_id,
            file_deleted=orphan_path is not None,
        )


    async def page_image_counts(
        self, *, notebook_id: str, user_id: str, file_id: str
    ) -> dict:
        await self.notebook_service.require_notebook(notebook_id, user_id)

        nid = _uuid_or_none(notebook_id)
        fid = _uuid_or_none(file_id)
        if nid is None or fid is None:
            raise NotFoundException("文件不存在")

        async with self._session() as session:
            row = await self.repository.page_scan_state(
                session, notebook_id=nid, file_id=fid
            )

            if row is None:
                raise NotFoundException("文件不存在")
            if row["image_extraction_version"] is None:
                return {"scanned": False, "pages": []}

            rows = await self.repository.image_counts_by_page(session, fid)

        return {
            "scanned": True,
            "pages": [
                {"page_number": page["page_number"], "count": page["image_count"]}
                for page in rows
            ],
        }


    async def knowledge_points(
        self, *, notebook_id: str, user_id: str, file_id: str
    ) -> dict:
        await self.notebook_service.require_notebook(notebook_id, user_id)

        nid = _uuid_or_none(notebook_id)
        fid = _uuid_or_none(file_id)
        if nid is None or fid is None:
            raise NotFoundException("文件不存在")

        async with self._session() as session:
            found = await self.repository.belongs_to_notebook(
                session, notebook_id=nid, file_id=fid
            )
        if not found:
            raise NotFoundException("文件不存在")

        schedule_classify(str(nid), session_factory=self._session)

        return await self._file_points.read_points(str(fid), str(nid))

    async def open_for_download(
        self, *, notebook_id: str, user_id: str, file_id: str
    ) -> dict:
        await self.notebook_service.require_notebook(notebook_id, user_id)

        nid = _uuid_or_none(notebook_id)
        fid = _uuid_or_none(file_id)
        if nid is None or fid is None:
            raise NotFoundException("文件不存在")

        async with self._session() as session:
            row = await self.repository.notebook_file(
                session, notebook_id=nid, file_id=fid
            )

        if row is None or not row["file_path"]:
            raise NotFoundException("文件不存在")

        root = self.file_store_dir.resolve()
        resolved = Path(row["file_path"]).resolve()
        if not resolved.is_relative_to(root):
            logger.warning(
                "file_download_outside_store",
                file_id=str(fid),
                file_path=str(row["file_path"]),
                file_store=str(root),
            )
            raise NotFoundException("文件不存在")
        if not resolved.is_file():
            raise NotFoundException("文件不存在")

        doc_type = (row["doc_type"] or resolved.suffix.lstrip(".")).lower()
        return {
            "path": resolved,
            "media_type": MEDIA_TYPES.get(doc_type, "application/octet-stream"),
            "filename": row["original_filename"] or resolved.name,
        }


    async def _find_file(
        self, user_id: str, sha256: str, category: str
    ) -> dict | None:
        async with self._session() as session:
            return await self.repository.find_by_content(
                session, user_id=user_id, sha256=sha256, category=category
            )

    async def _attach_file(
        self, notebook_id: str, file_id: uuid.UUID, display_name: str
    ) -> None:
        async with self._session() as session:
            await self.repository.attach(
                session,
                notebook_id=uuid.UUID(notebook_id),
                file_id=file_id,
                display_name=display_name,
                now=datetime.utcnow(),
            )

    async def _touch_notebook(self, notebook_id: str) -> None:
        async with self._session() as session:
            await self.notebook_service.touch(
                session, uuid.UUID(notebook_id), datetime.utcnow()
            )

    def _remove_stored_file(self, file_path: str | Path | None) -> None:
        remove_file_artifacts(file_path, self.file_store_dir)


def _uuid_or_none(value: str) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError):
        return None


file_service = FileService(notebook_service=notebook_service)



ORPHAN_MIN_AGE_SECONDS = 3600

_files = FileRepository()


async def sweep_orphan_files(
    *, min_age_seconds: int = ORPHAN_MIN_AGE_SECONDS, file_store_dir: Path | str | None = None
) -> int:
    import time

    import shutil

    store = Path(file_store_dir) if file_store_dir is not None else Path(FILE_STORE_DIR)
    if not store.is_dir():
        return 0

    async with get_session() as session:
        known = await _files.all_file_ids(session)

    now = time.time()

    if not known and any(store.iterdir()):
        logger.warning(
            "orphan_file_sweep_skipped_empty_db",
            store=str(store),
            reason="库里没有任何 files 行，磁盘却有文件；库和目录可能不是一对",
        )
        return 0

    removed = 0
    for path in store.iterdir():
        if path.is_dir():
            removed += _sweep_page_image_dirs(path, known, now, min_age_seconds)
            continue
        try:
            stem = uuid.UUID(path.stem)
        except ValueError:
            continue
        if stem in known:
            continue
        try:
            if now - path.stat().st_mtime < min_age_seconds:
                continue
            path.unlink()
            removed += 1
            logger.info("orphan_file_swept", file_path=str(path))
        except OSError as exc:
            logger.warning("orphan_file_sweep_failed", file_path=str(path), error=str(exc))
    return removed


def _sweep_page_image_dirs(
    directory: Path, known: set, now: float, min_age_seconds: int
) -> int:
    import shutil

    if directory.name != PAGE_IMAGE_SUBDIR:
        return 0

    removed = 0
    for child in directory.iterdir():
        if not child.is_dir():
            continue
        try:
            file_id = uuid.UUID(child.name)
        except ValueError:
            continue
        if file_id in known:
            continue
        try:
            if now - child.stat().st_mtime < min_age_seconds:
                continue
            shutil.rmtree(child)
            removed += 1
            logger.info("orphan_page_images_swept", directory=str(child))
        except OSError as exc:
            logger.warning(
                "orphan_page_images_sweep_failed",
                directory=str(child),
                error=str(exc),
            )
    return removed
