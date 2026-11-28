"""029_drop_quiz_exam_columns：删 `quizzes.exam_question_id` / `source_question_label`（S5）。

## 一句话

试卷不再是出题来源（S5）：它切成题之后挂到知识点上当**参考题**，题目行不再需要
「这一题出自试卷第几题」两个指针。两列只有按题出题那条路会写，那条路删了之后它们
永远是 NULL。

## 为什么可以删

2026-11-28 在共享库实测：

```sql
SELECT count(*) FROM quizzes WHERE exam_question_id IS NOT NULL;   -- 0
SELECT count(*) FROM quizzes WHERE source_question_label IS NOT NULL; -- 0
```

老卡的题是按**页**出的（`source_pages`），从来没有填过这两列。所以删列不丢数据；
即便如此，本脚本仍然**先导出再删**（`backend/.backups/029/`），因为「实测 0 行」
不等于「每个库都 0 行」。

## 代价（要认）

老卡（`source='past_exam'`）的引用退化为页码，不再显示「第 3 题（第 2 问）」。它们的
题本来也都是按页出的，退化成页码其实更准。

## 不删什么

`notebook_knowledge_points` / `knowledge_point_evidence` / `exam_questions` /
`exam_page_extractions` / `exam_classifications` 五张表、`files.exam_layout`、
`quiz_sets.source` 列全部保留：切题与分类还在跑（新卷走上上传后台、存量靠
`scripts/backfill_exam_bank.py`），参考题还要读它们。

## 顺序

`storage/models.py` 里那两个字段在**同一个提交**里删掉：两列都没有写入方了，
留着 ORM 字段只会让 `create_all` 的新库与迁移后的老库不同形（028 的
`test_models_match_the_migrated_schema` 就是钉这件事的）。

## 幂等性

两条 `ALTER TABLE ... DROP COLUMN IF EXISTS`：第二遍跑什么都不删，报告里
`dropped=[]`。

## 回滚

```sql
ALTER TABLE quizzes ADD COLUMN IF NOT EXISTS exam_question_id uuid;
ALTER TABLE quizzes ADD COLUMN IF NOT EXISTS source_question_label varchar(20);
ALTER TABLE quizzes
  ADD CONSTRAINT quizzes_exam_question_id_fkey
  FOREIGN KEY (exam_question_id) REFERENCES exam_questions(id) ON DELETE SET NULL;
```

用法：

    cd backend
    .venv\\Scripts\\python.exe migrations/029_drop_quiz_exam_columns.py
"""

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

# 备份目录：`.gitignore` 里有 `backend/.backups/`，导出的 JSON 不入库
BACKUP_DIR = BACKEND_ROOT / ".backups" / "029"

DROPPED_COLUMNS = ("exam_question_id", "source_question_label")

# 导出用的查询：两列里有值的行才有回滚价值（其余行删列前后都是 NULL）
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
    # 本次真正删掉的列（本来就不存在的不算）
    dropped: list[str] = field(default_factory=list)
    # 导出目录；没东西可导出时是空串
    backup_dir: str = ""
    # 导出了几行（两列有任何值的行）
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
    """把两列有值的行导出到 `backend/.backups/029/`，返回 (目录, 行数)。

    **在任何 DROP 之前调用**。两列都已不存在时返回空串（第二遍跑）。
    """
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
    """导出 → 删两列；可重复调用（第二遍什么都不删）。"""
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
