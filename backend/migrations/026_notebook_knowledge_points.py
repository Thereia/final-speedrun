
from __future__ import annotations

import asyncio
import json
import sys
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import structlog
from sqlalchemy import text

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from modules.files.points import _chunk_fingerprint, _point_key
from storage.database import get_session  # noqa: E402

logger = structlog.get_logger()

POINTS_TABLE = "notebook_knowledge_points"
EVIDENCE_TABLE = "knowledge_point_evidence"
EXTRACTIONS_TABLE = "notebook_knowledge_extractions"
QUIZ_POINTS_TABLE = "quiz_set_knowledge_points"

OLD_POINTS_TABLE = "file_knowledge_points"
OLD_EXTRACTIONS_TABLE = "file_knowledge_extractions"

BACKUP_DIR = BACKEND_ROOT / ".backups" / "026"

CREATE_TABLE_STATEMENTS = (
    f"""
    CREATE TABLE IF NOT EXISTS {POINTS_TABLE} (
        id            uuid PRIMARY KEY,
        notebook_id   uuid NOT NULL REFERENCES notebooks(id) ON DELETE CASCADE,
        point_key     varchar(200) NOT NULL,
        name          varchar(200) NOT NULL,
        aliases       jsonb NOT NULL DEFAULT '[]'::jsonb,
        created_at    timestamptz NOT NULL,
        CONSTRAINT uq_notebook_knowledge_points_notebook_key
            UNIQUE (notebook_id, point_key)
    )
    """,
    f"""
    CREATE TABLE IF NOT EXISTS {EVIDENCE_TABLE} (
        id          uuid PRIMARY KEY,
        point_id    uuid NOT NULL
            REFERENCES {POINTS_TABLE}(id) ON DELETE CASCADE,
        chunk_id    uuid NOT NULL REFERENCES chunks(id) ON DELETE CASCADE,
        created_at  timestamptz NOT NULL,
        CONSTRAINT uq_knowledge_point_evidence_point_chunk
            UNIQUE (point_id, chunk_id)
    )
    """,
    f"""
    CREATE TABLE IF NOT EXISTS {EXTRACTIONS_TABLE} (
        notebook_id         uuid NOT NULL
            REFERENCES notebooks(id) ON DELETE CASCADE,
        file_id             uuid NOT NULL REFERENCES files(id) ON DELETE CASCADE,
        status              varchar(16) NOT NULL,
        extracted_at        timestamptz,
        batch_total         smallint NOT NULL DEFAULT 0,
        batch_done          smallint NOT NULL DEFAULT 0,
        truncated           boolean NOT NULL DEFAULT false,
        retry_count         smallint NOT NULL DEFAULT 0,
        chunks_fingerprint  varchar(80),
        error_message       text,
        PRIMARY KEY (notebook_id, file_id)
    )
    """,
)

CREATE_INDEX_STATEMENTS = (
    f"CREATE INDEX IF NOT EXISTS ix_knowledge_point_evidence_chunk"
    f" ON {EVIDENCE_TABLE} (chunk_id)",
    f"CREATE INDEX IF NOT EXISTS ix_notebook_knowledge_extractions_file"
    f" ON {EXTRACTIONS_TABLE} (file_id)",
)

CREATED_TABLES = (POINTS_TABLE, EVIDENCE_TABLE, EXTRACTIONS_TABLE)

POINT_ID_FK = "quiz_set_knowledge_points_point_id_fkey"

ADD_POINT_ID_STATEMENTS = (
    f"ALTER TABLE {QUIZ_POINTS_TABLE} ADD COLUMN IF NOT EXISTS point_id uuid",
    f"""
    DO $$
    BEGIN
        IF NOT EXISTS (
            SELECT 1 FROM pg_constraint WHERE conname = '{POINT_ID_FK}'
        ) THEN
            ALTER TABLE {QUIZ_POINTS_TABLE}
                ADD CONSTRAINT {POINT_ID_FK}
                FOREIGN KEY (point_id) REFERENCES {POINTS_TABLE}(id)
                ON DELETE SET NULL;
        END IF;
    END $$
    """,
)

APPEND_ALIAS_SQL = """
    INSERT INTO notebook_knowledge_points AS nkp
        (id, notebook_id, point_key, name, aliases, created_at)
    VALUES
        (:id, :notebook_id, :point_key, :name, '[]'::jsonb, :created_at)
    ON CONFLICT (notebook_id, point_key) DO UPDATE SET
        aliases = CASE
            WHEN nkp.name = EXCLUDED.name THEN nkp.aliases
            WHEN nkp.aliases @> jsonb_build_array(EXCLUDED.name) THEN nkp.aliases
            ELSE nkp.aliases || jsonb_build_array(EXCLUDED.name)
        END
    RETURNING id
"""

FIND_CHUNK_SQL = """
    SELECT id
      FROM chunks
     WHERE file_id = :file_id
       AND section_idx IS NOT DISTINCT FROM :section_idx
       AND page_number IS NOT DISTINCT FROM :page
     ORDER BY chunk_index, id
     LIMIT 1
"""

INSERT_EVIDENCE_SQL = f"""
    INSERT INTO {EVIDENCE_TABLE} (id, point_id, chunk_id, created_at)
    VALUES (:id, :point_id, :chunk_id, :created_at)
    ON CONFLICT (point_id, chunk_id) DO NOTHING
"""

COPY_STATE_SQL = f"""
    INSERT INTO {EXTRACTIONS_TABLE}
        (notebook_id, file_id, status, extracted_at, batch_total, batch_done,
         truncated, retry_count, chunks_fingerprint, error_message)
    VALUES
        (:notebook_id, :file_id, :status, :extracted_at, :batch_total, :batch_done,
         :truncated, :retry_count, :fingerprint, :error_message)
    ON CONFLICT (notebook_id, file_id) DO NOTHING
"""


@dataclass
class MigrationReport:
    executed: bool
    tables: list[str] = field(default_factory=list)
    point_id_added: bool = False
    backup_dir: str = ""
    state_rows_copied: int = 0
    old_point_rows: int = 0
    new_point_rows: int = 0
    evidence_rows: int = 0
    skipped_rows: int = 0
    quiz_points_backfilled: int = 0
    quiz_points_unmatched: int = 0


async def _table_exists(session, table: str) -> bool:
    return (
        await session.execute(
            text("SELECT to_regclass(:table)"),
            {"table": f"public.{table}"},
        )
    ).scalar() is not None


async def _column_exists(session, table: str, column: str) -> bool:
    return (
        await session.execute(
            text(
                "SELECT 1 FROM information_schema.columns"
                " WHERE table_name = :table AND column_name = :column"
            ),
            {"table": table, "column": column},
        )
    ).scalar() is not None


async def _dump_table(session, table: str, path: Path) -> int:
    rows = (
        await session.execute(text(f"SELECT * FROM {table}"))
    ).mappings().all()
    payload = [
        {key: value for key, value in dict(row).items()} for row in rows
    ]
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )
    return len(payload)


async def _backup_old_tables(session) -> str:
    dumps: dict[str, int] = {}
    for table in (OLD_POINTS_TABLE, OLD_EXTRACTIONS_TABLE):
        if not await _table_exists(session, table):
            continue
        dumps[table] = await _dump_table(session, table, BACKUP_DIR / f"{table}.json")
    if not dumps:
        return ""
    logger.info("migration_026_backup_done", **dumps)
    return str(BACKUP_DIR)


def _as_bool(value: object) -> bool:
    return bool(value)


async def _copy_state_rows(session, report: MigrationReport) -> None:
    if not await _table_exists(session, OLD_EXTRACTIONS_TABLE):
        return
    rows = (
        await session.execute(
            text(
                f"SELECT file_id, status, extracted_at, batch_total, batch_done,"
                f"       truncated, retry_count, error_message"
                f"  FROM {OLD_EXTRACTIONS_TABLE}"
            )
        )
    ).mappings().all()
    if not rows:
        return

    owners = await _file_to_notebooks(session)
    for row in rows:
        file_id = row["file_id"]
        fingerprint = await _chunk_fingerprint(session, file_id)
        for notebook_id in owners.get(file_id, ()):
            result = await session.execute(
                text(COPY_STATE_SQL),
                {
                    "notebook_id": notebook_id,
                    "file_id": file_id,
                    "status": row["status"],
                    "extracted_at": row["extracted_at"],
                    "batch_total": int(row["batch_total"] or 0),
                    "batch_done": int(row["batch_done"] or 0),
                    "truncated": _as_bool(row["truncated"]),
                    "retry_count": int(row["retry_count"] or 0),
                    "fingerprint": fingerprint,
                    "error_message": row["error_message"],
                },
            )
            report.state_rows_copied += result.rowcount or 0


async def _file_to_notebooks(session) -> dict[uuid.UUID, list[uuid.UUID]]:
    if not await _table_exists(session, "notebook_files"):
        return {}
    rows = (
        await session.execute(
            text("SELECT file_id, notebook_id FROM notebook_files")
        )
    ).all()
    owners: dict[uuid.UUID, list[uuid.UUID]] = {}
    for file_id, notebook_id in rows:
        owners.setdefault(file_id, []).append(notebook_id)
    return owners


async def _move_points(session, report: MigrationReport) -> None:
    if not await _table_exists(session, OLD_POINTS_TABLE):
        return
    rows = (
        await session.execute(
            text(
                f"SELECT file_id, point_key, point, section_idx, page"
                f"  FROM {OLD_POINTS_TABLE}"
                f" ORDER BY file_id, order_index, id"
            )
        )
    ).mappings().all()
    report.old_point_rows = len(rows)
    if not rows:
        return

    owners = await _file_to_notebooks(session)
    now = datetime.now(timezone.utc)
    for row in rows:
        file_id = row["file_id"]
        notebooks = owners.get(file_id, ())
        if not notebooks:
            report.skipped_rows += len(notebooks) or 1
            logger.info(
                "migration_026_skip_no_notebook", file_id=str(file_id)
            )
            continue
        chunk_id = (
            await session.execute(
                text(FIND_CHUNK_SQL),
                {"file_id": file_id, "section_idx": row["section_idx"], "page": row["page"]},
            )
        ).scalar()
        if chunk_id is None:
            report.skipped_rows += len(notebooks)
            logger.info(
                "migration_026_skip_no_chunk",
                file_id=str(file_id),
                section_idx=row["section_idx"],
                page=row["page"],
            )
            continue
        key = row["point_key"] or _point_key(row["point"])
        for notebook_id in notebooks:
            point_id = (
                await session.execute(
                    text(APPEND_ALIAS_SQL),
                    {
                        "id": uuid.uuid4(),
                        "notebook_id": notebook_id,
                        "point_key": key,
                        "name": row["point"],
                        "created_at": now,
                    },
                )
            ).scalar()
            await session.execute(
                text(INSERT_EVIDENCE_SQL),
                {
                    "id": uuid.uuid4(),
                    "point_id": point_id,
                    "chunk_id": chunk_id,
                    "created_at": now,
                },
            )


async def _backfill_quiz_points(session, report: MigrationReport) -> None:
    if not await _table_exists(session, QUIZ_POINTS_TABLE):
        return
    if not await _column_exists(session, QUIZ_POINTS_TABLE, "point_id"):
        return
    index: dict[tuple[uuid.UUID, str], uuid.UUID] = {}
    for point_id, notebook_id, point_key in (
        await session.execute(
            text(
                f"SELECT id, notebook_id, point_key FROM {POINTS_TABLE}"
            )
        )
    ).all():
        index[(notebook_id, point_key)] = point_id
    if not index:
        return

    rows = (
        await session.execute(
            text(
                f"SELECT kp.id, kp.point, qs.notebook_id"
                f"  FROM {QUIZ_POINTS_TABLE} kp"
                f"  JOIN quiz_sets qs ON qs.id = kp.set_id"
                f" WHERE kp.point_id IS NULL"
            )
        )
    ).all()
    for row_id, point, notebook_id in rows:
        point_id = index.get((notebook_id, _point_key(point)))
        if point_id is None:
            report.quiz_points_unmatched += 1
            continue
        await session.execute(
            text(f"UPDATE {QUIZ_POINTS_TABLE} SET point_id = :p WHERE id = :id"),
            {"p": point_id, "id": row_id},
        )
        report.quiz_points_backfilled += 1


async def apply(session_factory=get_session) -> MigrationReport:
    report = MigrationReport(executed=True)

    async with session_factory() as session:
        if not await _table_exists(session, "files"):
            raise RuntimeError("files 不存在：请先跑 001_notebooks.py 与 011 之后的建库")

        if await _table_exists(session, OLD_POINTS_TABLE) or await _table_exists(
            session, OLD_EXTRACTIONS_TABLE
        ):
            BACKUP_DIR.mkdir(parents=True, exist_ok=True)
            report.backup_dir = await _backup_old_tables(session)

        for table, statement in zip(CREATED_TABLES, CREATE_TABLE_STATEMENTS):
            if not await _table_exists(session, table):
                report.tables.append(table)
            await session.execute(text(statement))
        for statement in CREATE_INDEX_STATEMENTS:
            await session.execute(text(statement))

        if await _table_exists(session, QUIZ_POINTS_TABLE):
            if not await _column_exists(session, QUIZ_POINTS_TABLE, "point_id"):
                report.point_id_added = True
            for statement in ADD_POINT_ID_STATEMENTS:
                await session.execute(text(statement))

        await _copy_state_rows(session, report)
        await _move_points(session, report)
        await _backfill_quiz_points(session, report)

        report.new_point_rows = int(
            (await session.execute(text(f"SELECT count(*) FROM {POINTS_TABLE}"))).scalar()
            or 0
        )
        report.evidence_rows = int(
            (
                await session.execute(text(f"SELECT count(*) FROM {EVIDENCE_TABLE}"))
            ).scalar()
            or 0
        )

        await session.commit()

    logger.info("migration_026_completed", **asdict(report))
    return report


def main() -> None:
    report = asyncio.run(apply())
    print(json.dumps(asdict(report), ensure_ascii=False, indent=2))
    print(
        "\n对账（施工单 §5.1-6）：\n"
        f"  搬运前旧点表行数   {report.old_point_rows}\n"
        f"  新点数            {report.new_point_rows}\n"
        f"  证据行数          {report.evidence_rows}\n"
        f"  跳过行数          {report.skipped_rows}\n"
        f"  状态行复制        {report.state_rows_copied}\n"
        f"  回填 point_id     {report.quiz_points_backfilled}"
        f"（匹配不上留 NULL：{report.quiz_points_unmatched}）"
    )
    print(
        "\n笔记本级知识点已就绪：notebook_knowledge_points / knowledge_point_evidence /"
        " notebook_knowledge_extractions。旧表**未删**，跑 027 之前请先上线新代码。"
    )


if __name__ == "__main__":
    main()
