
from __future__ import annotations

import asyncio
import json
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path

import structlog
from sqlalchemy import text

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from storage.database import get_session  # noqa: E402

logger = structlog.get_logger()

QUESTIONS_TABLE = "exam_questions"
PAGES_TABLE = "exam_page_extractions"
CLASSIFICATIONS_TABLE = "exam_classifications"
EVIDENCE_TABLE = "knowledge_point_evidence"

EVIDENCE_QUESTION_FK = "knowledge_point_evidence_exam_question_id_fkey"
EVIDENCE_ONE_TARGET = "ck_knowledge_point_evidence_one_target"
EVIDENCE_POINT_QUESTION = "uq_knowledge_point_evidence_point_question"
QUIZ_QUESTION_FK = "quizzes_exam_question_id_fkey"

CREATE_TABLE_STATEMENTS = (
    f"""
    CREATE TABLE IF NOT EXISTS {QUESTIONS_TABLE} (
        id          uuid PRIMARY KEY,
        file_id     uuid NOT NULL REFERENCES files(id) ON DELETE CASCADE,
        number      smallint NOT NULL,
        label       varchar(20) NOT NULL,
        sub_number  smallint NOT NULL,
        stem        text NOT NULL,
        answer      text,
        page_from   smallint NOT NULL,
        page_to     smallint NOT NULL,
        created_at  timestamptz NOT NULL,
        CONSTRAINT uq_exam_questions_file_number_sub
            UNIQUE (file_id, number, sub_number)
    )
    """,
    f"""
    CREATE TABLE IF NOT EXISTS {PAGES_TABLE} (
        file_id       uuid NOT NULL REFERENCES files(id) ON DELETE CASCADE,
        page_number   smallint NOT NULL,
        status        varchar(16) NOT NULL,
        page_role     varchar(16),
        questions     jsonb,
        retry_count   smallint NOT NULL DEFAULT 0,
        extracted_at  timestamptz,
        error_message text,
        PRIMARY KEY (file_id, page_number)
    )
    """,
    f"""
    CREATE TABLE IF NOT EXISTS {CLASSIFICATIONS_TABLE} (
        notebook_id           uuid NOT NULL
            REFERENCES notebooks(id) ON DELETE CASCADE,
        file_id               uuid NOT NULL REFERENCES files(id) ON DELETE CASCADE,
        points_fingerprint    varchar(80) NOT NULL,
        questions_fingerprint varchar(80) NOT NULL,
        classified_at         timestamptz NOT NULL,
        classified_count      smallint NOT NULL,
        unclassified_count    smallint NOT NULL,
        PRIMARY KEY (notebook_id, file_id)
    )
    """,
)

CREATE_INDEX_STATEMENTS = (
    f"CREATE INDEX IF NOT EXISTS ix_exam_questions_file"
    f" ON {QUESTIONS_TABLE} (file_id)",
    f"CREATE INDEX IF NOT EXISTS ix_knowledge_point_evidence_question"
    f" ON {EVIDENCE_TABLE} (exam_question_id)",
)

ADD_COLUMN_STATEMENTS = (
    f"ALTER TABLE {EVIDENCE_TABLE}"
    f" ADD COLUMN IF NOT EXISTS exam_question_id uuid",
    "ALTER TABLE files ADD COLUMN IF NOT EXISTS exam_layout varchar(16)",
    "ALTER TABLE quizzes ADD COLUMN IF NOT EXISTS exam_question_id uuid",
    "ALTER TABLE quizzes ADD COLUMN IF NOT EXISTS source_question_label varchar(20)",
)

DROP_EVIDENCE_NOT_NULL = (
    f"ALTER TABLE {EVIDENCE_TABLE} ALTER COLUMN chunk_id DROP NOT NULL"
)

CONSTRAINT_STATEMENTS = (
    f"ALTER TABLE {EVIDENCE_TABLE}"
    f" DROP CONSTRAINT IF EXISTS {EVIDENCE_QUESTION_FK}",
    f"""
    ALTER TABLE {EVIDENCE_TABLE}
      ADD CONSTRAINT {EVIDENCE_QUESTION_FK}
      FOREIGN KEY (exam_question_id) REFERENCES {QUESTIONS_TABLE}(id)
      ON DELETE CASCADE
    """,
    f"ALTER TABLE {EVIDENCE_TABLE} DROP CONSTRAINT IF EXISTS {EVIDENCE_ONE_TARGET}",
    f"""
    ALTER TABLE {EVIDENCE_TABLE}
      ADD CONSTRAINT {EVIDENCE_ONE_TARGET}
      CHECK ((chunk_id IS NOT NULL) <> (exam_question_id IS NOT NULL))
    """,
    f"ALTER TABLE {EVIDENCE_TABLE}"
    f" DROP CONSTRAINT IF EXISTS {EVIDENCE_POINT_QUESTION}",
    f"""
    ALTER TABLE {EVIDENCE_TABLE}
      ADD CONSTRAINT {EVIDENCE_POINT_QUESTION}
      UNIQUE (point_id, exam_question_id)
    """,
    f"ALTER TABLE quizzes DROP CONSTRAINT IF EXISTS {QUIZ_QUESTION_FK}",
    f"""
    ALTER TABLE quizzes
      ADD CONSTRAINT {QUIZ_QUESTION_FK}
      FOREIGN KEY (exam_question_id) REFERENCES {QUESTIONS_TABLE}(id)
      ON DELETE SET NULL
    """,
)


@dataclass
class MigrationReport:
    executed: bool
    tables: list[str] = field(default_factory=list)
    evidence_without_chunk: int = 0
    question_rows: int = 0
    page_rows: int = 0
    classification_rows: int = 0


async def _table_exists(session, table: str) -> bool:
    return (
        await session.execute(
            text("SELECT to_regclass(:table)"), {"table": f"public.{table}"}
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


async def _count(session, table: str) -> int:
    return int(
        (await session.execute(text(f"SELECT count(*) FROM {table}"))).scalar() or 0
    )


async def apply(session_factory=get_session) -> MigrationReport:
    report = MigrationReport(executed=True)

    async with session_factory() as session:
        column_added = await _column_exists(
            session, EVIDENCE_TABLE, "exam_question_id"
        )
        if await _table_exists(session, EVIDENCE_TABLE):
            report.evidence_without_chunk = int(
                (
                    await session.execute(
                        text(
                            f"SELECT count(*) FROM {EVIDENCE_TABLE}"
                            " WHERE chunk_id IS NULL"
                        )
                    )
                ).scalar()
                or 0
            )
            if report.evidence_without_chunk and not column_added:
                raise RuntimeError(
                    "knowledge_point_evidence 里有 "
                    f"{report.evidence_without_chunk} 行 chunk_id 为空："
                    "这条 CHECK 会全表校验，先人工确认这些行的来源再跑本脚本"
                )

        existing_before = {
            table
            for table in (QUESTIONS_TABLE, PAGES_TABLE, CLASSIFICATIONS_TABLE)
            if await _table_exists(session, table)
        }
        for statement in CREATE_TABLE_STATEMENTS:
            await session.execute(text(statement))
        report.tables = [
            table
            for table in (QUESTIONS_TABLE, PAGES_TABLE, CLASSIFICATIONS_TABLE)
            if table not in existing_before
        ]

        if await _column_exists(session, EVIDENCE_TABLE, "chunk_id"):
            await session.execute(text(DROP_EVIDENCE_NOT_NULL))
        for statement in ADD_COLUMN_STATEMENTS:
            await session.execute(text(statement))
        for statement in CONSTRAINT_STATEMENTS:
            await session.execute(text(statement))

        for statement in CREATE_INDEX_STATEMENTS:
            await session.execute(text(statement))

        await session.commit()

        report.question_rows = await _count(session, QUESTIONS_TABLE)
        report.page_rows = await _count(session, PAGES_TABLE)
        report.classification_rows = await _count(session, CLASSIFICATIONS_TABLE)

    logger.info("migration_028_completed", **asdict(report))
    return report


def main() -> None:
    report = asyncio.run(apply())
    print(json.dumps(asdict(report), ensure_ascii=False, indent=2))
    print(
        "\n迁移 028 完成：exam_questions / exam_page_extractions / "
        "exam_classifications 就位，knowledge_point_evidence 可挂题目证据。"
    )


if __name__ == "__main__":
    main()
