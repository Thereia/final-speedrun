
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

BACKUP_DIR = BACKEND_ROOT / ".backups" / "029"

DROPPED_COLUMNS = ("exam_question_id", "source_question_label")

SELECT_BACKUP_SQL = """
    SELECT id::text              AS id,
           set_id::text          AS set_id,
           slot,
           question,
           exam_question_id::text AS exam_question_id,
           source_question_label
      FROM quizzes
     WHERE exam_question_id IS NOT NULL
        OR source_question_label IS NOT NULL
     ORDER BY created_at, id
"""


@dataclass
class MigrationReport:
    executed: bool
    dropped: list[str] = field(default_factory=list)
    backup_dir: str = ""
    backup_rows: int = 0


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


async def _backup(session) -> tuple[str, int]:
    if not await _column_exists(session, "quizzes", "exam_question_id") and not (
        await _column_exists(session, "quizzes", "source_question_label")
    ):
        return "", 0

    rows = (await session.execute(text(SELECT_BACKUP_SQL))).mappings().all()
    payload = [dict(row) for row in rows]
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    (BACKUP_DIR / "quizzes_exam_columns.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )
    return str(BACKUP_DIR), len(payload)


async def apply(session_factory=get_session) -> MigrationReport:
    report = MigrationReport(executed=True)

    async with session_factory() as session:
        report.backup_dir, report.backup_rows = await _backup(session)

        for column in DROPPED_COLUMNS:
            if not await _column_exists(session, "quizzes", column):
                continue
            await session.execute(
                text(f"ALTER TABLE quizzes DROP COLUMN IF EXISTS {column}")
            )
            report.dropped.append(column)

        await session.commit()

    logger.info("migration_029_completed", **asdict(report))
    return report


def main() -> None:
    report = asyncio.run(apply())
    print(json.dumps(asdict(report), ensure_ascii=False, indent=2))
    if not report.dropped:
        print("\n两列都不存在：本脚本没什么可删的（新库或已经删过）。")
        return
    print(
        "\nquizzes 的两列已删除："
        + " / ".join(report.dropped)
        + "\n老试卷卡的引用此后退化为页码。删前导出的 JSON 在 backend/.backups/029/"
        "（本次 " + str(report.backup_rows) + " 行有值）。"
    )


if __name__ == "__main__":
    main()
