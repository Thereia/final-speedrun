"""001_notebooks：把旧 `documents` 迁移到新模型（notebooks / files / notebook_files / chunks）。

迁移规则（ADR-001）：
- 为每个拥有旧文档的用户建一个「默认笔记本」（已存在则复用）；
- 每份旧文档转成一行 `files` + 一行 `notebook_files` + 若干 `chunks`；
- 切片向量原样从 `document_chunks.embedding` 复制，**不调用 embedding API**；
- 文件按 (user_id, sha256) 去重：同一用户上传过同样内容的多份旧文档只保留一份
  `files`，其余只补 `notebook_files` 关系。

幂等性（可重复执行）：
- 笔记本以 (user_id, title='默认笔记本') 复用；
- 文件以 UNIQUE(user_id, sha256) 判重；
- 关系以 UNIQUE(notebook_id, file_id) 判重（ON CONFLICT DO NOTHING）；
- 切片按 file_id 计数，已有切片就不再复制。
因此第二次运行不会产生任何新行，只会打印 0 增量。

用法：
    cd backend
    .venv\\Scripts\\python.exe migrations/001_notebooks.py
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import shutil
import sys
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

import structlog
from sqlalchemy import text

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:  # 允许 `python migrations/001_notebooks.py` 直接跑
    sys.path.insert(0, str(BACKEND_ROOT))

from services.notebook_service import FILE_STORE_DIR  # noqa: E402
from storage.database import get_session  # noqa: E402

logger = structlog.get_logger()

DEFAULT_NOTEBOOK_TITLE = "默认笔记本"


@dataclass
class MigrationReport:
    """一次迁移的增量统计；重复执行时各项应为 0。"""

    users_scanned: int = 0
    documents_scanned: int = 0
    notebooks_created: int = 0
    files_created: int = 0
    files_reused: int = 0
    notebook_files_created: int = 0
    chunks_copied: int = 0
    files_missing_on_disk: int = 0


async def migrate(
    session_factory=get_session,
    file_store_dir: Path | str = FILE_STORE_DIR,
) -> MigrationReport:
    """执行 001 迁移，返回增量报告。可重复调用。"""
    report = MigrationReport()
    file_store = Path(file_store_dir)
    file_store.mkdir(parents=True, exist_ok=True)

    async with session_factory() as session:
        # 旧表可能已被 002 删掉（本迁移跑过之后再删），此时本迁移无事可做。
        # 直接 SELECT 会抛 UndefinedTable，所以先探测一次——这样 migrations/
        # 整个目录可以反复重跑。
        legacy_exists = (
            await session.execute(text("SELECT to_regclass('documents')"))
        ).scalar()
        if legacy_exists is None:
            logger.info("migration_001_skipped", reason="legacy documents table absent")
            return report

        user_ids = [
            row[0]
            for row in (
                await session.execute(
                    text("SELECT DISTINCT user_id FROM documents ORDER BY user_id")
                )
            ).all()
        ]
        report.users_scanned = len(user_ids)

        for user_id in user_ids:
            notebook_id = await _ensure_default_notebook(session, user_id, report)
            documents = (
                await session.execute(
                    text(
                        "SELECT id, user_id, title, doc_type, file_path, created_at, extra "
                        "FROM documents WHERE user_id = :user_id "
                        "ORDER BY created_at NULLS FIRST"
                    ),
                    {"user_id": user_id},
                )
            ).mappings().all()

            for doc in documents:
                report.documents_scanned += 1
                await _migrate_document(
                    session, notebook_id, doc, file_store, report
                )

    logger.info("migration_001_completed", **asdict(report))
    return report


async def _ensure_default_notebook(session, user_id: str, report: MigrationReport) -> uuid.UUID:
    row = (
        await session.execute(
            text(
                "SELECT id FROM notebooks "
                "WHERE user_id = :user_id AND title = :title "
                "ORDER BY created_at LIMIT 1"
            ),
            {"user_id": user_id, "title": DEFAULT_NOTEBOOK_TITLE},
        )
    ).first()
    if row is not None:
        return row[0]

    notebook_id = uuid.uuid4()
    now = datetime.utcnow()
    await session.execute(
        text(
            "INSERT INTO notebooks (id, user_id, title, created_at, updated_at) "
            "VALUES (:id, :user_id, :title, :now, :now)"
        ),
        {
            "id": notebook_id,
            "user_id": user_id,
            "title": DEFAULT_NOTEBOOK_TITLE,
            "now": now,
        },
    )
    report.notebooks_created += 1
    logger.info(
        "migration_default_notebook_created",
        notebook_id=str(notebook_id),
        user_id=user_id,
    )
    return notebook_id


async def _migrate_document(session, notebook_id: uuid.UUID, doc, file_store: Path, report: MigrationReport) -> None:
    source_path = _resolve_source_path(doc["file_path"])
    sha256, size, missing = _hash_file(source_path, doc["id"])
    if missing:
        report.files_missing_on_disk += 1
        logger.warning(
            "migration_source_file_missing",
            document_id=str(doc["id"]),
            file_path=doc["file_path"],
        )

    extra = doc["extra"] or {}
    original_filename = extra.get("original_filename") or doc["title"]
    doc_type = (doc["doc_type"] or "").lower() or _suffix(source_path).lstrip(".")

    existing = (
        await session.execute(
            text(
                "SELECT id FROM files WHERE user_id = :user_id AND sha256 = :sha256"
            ),
            {"user_id": doc["user_id"], "sha256": sha256},
        )
    ).first()

    if existing is not None:
        file_id = existing[0]
        report.files_reused += 1
        stored_path = (
            await session.execute(
                text("SELECT file_path FROM files WHERE id = :file_id"),
                {"file_id": file_id},
            )
        ).scalar_one()
    else:
        file_id = uuid.uuid4()
        stored_path = str(file_store / f"{file_id}{_suffix(source_path) or '.' + doc_type}")
        if missing:
            # 源文件已不在磁盘：仍然保留旧路径作为线索，切片照常迁移（向量在库里）
            stored_path = str(source_path)
        else:
            shutil.copyfile(source_path, stored_path)

        await session.execute(
            text(
                "INSERT INTO files "
                "(id, user_id, sha256, original_filename, doc_type, file_path, size, created_at) "
                "VALUES (:id, :user_id, :sha256, :original_filename, :doc_type, "
                "        :file_path, :size, :created_at)"
            ),
            {
                "id": file_id,
                "user_id": doc["user_id"],
                "sha256": sha256,
                "original_filename": original_filename,
                "doc_type": doc_type,
                "file_path": stored_path,
                "size": size,
                "created_at": doc["created_at"] or datetime.utcnow(),
            },
        )
        report.files_created += 1

    attached = await session.execute(
        text(
            "INSERT INTO notebook_files "
            "(id, notebook_id, file_id, display_name, added_at) "
            "VALUES (:id, :notebook_id, :file_id, :display_name, :added_at) "
            "ON CONFLICT (notebook_id, file_id) DO NOTHING"
        ),
        {
            "id": uuid.uuid4(),
            "notebook_id": notebook_id,
            "file_id": file_id,
            "display_name": original_filename,
            "added_at": doc["created_at"] or datetime.utcnow(),
        },
    )
    report.notebook_files_created += attached.rowcount

    existing_chunks = (
        await session.execute(
            text("SELECT COUNT(*) FROM chunks WHERE file_id = :file_id"),
            {"file_id": file_id},
        )
    ).scalar_one()
    if existing_chunks:
        # 该 file 已迁移过（或已由新链路入库），切片不重复写
        return

    copied = await session.execute(
        text(
            "INSERT INTO chunks "
            "(id, file_id, chunk_index, content, embedding, page_number, created_at) "
            "SELECT gen_random_uuid(), :file_id, chunk_index, content, embedding, "
            "       page_number, created_at "
            "FROM document_chunks WHERE document_id = :document_id"
        ),
        {"file_id": file_id, "document_id": doc["id"]},
    )
    report.chunks_copied += copied.rowcount


def _suffix(path: Path) -> str:
    return path.suffix.lower() if path.suffix else ""


def _resolve_source_path(raw_path: str) -> Path:
    """兼容旧数据里 Windows 反斜杠、相对路径等写法。"""
    candidates = [Path(raw_path)]
    if "\\" in raw_path:
        candidates.append(Path(raw_path.replace("\\", "/")))
    candidates.append(BACKEND_ROOT / raw_path)
    if "\\" in raw_path:
        candidates.append(BACKEND_ROOT / raw_path.replace("\\", "/"))
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return candidates[0]


def _hash_file(path: Path, document_id: uuid.UUID) -> tuple[str, int, bool]:
    """返回 (sha256, 字节数, 是否缺文件)。

    缺文件时用 document id 派生一个确定性哈希：这样重复运行仍能命中同一
    行 files，不会每次生成新文件行。
    """
    if path.is_file():
        digest = hashlib.sha256()
        size = 0
        with open(path, "rb") as handle:
            for block in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(block)
                size += len(block)
        return digest.hexdigest(), size, False
    return hashlib.sha256(f"document:{document_id}".encode()).hexdigest(), 0, True


def main() -> None:
    report = asyncio.run(migrate())
    print(json.dumps(asdict(report), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
