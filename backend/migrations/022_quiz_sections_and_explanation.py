"""022_quiz_sections_and_explanation：出题重设要用的三列（纯加法，可重复执行）。

## 做什么

三条 `ADD COLUMN IF NOT EXISTS`：

| 表 | 列 | 作用 |
|---|---|---|
| `quiz_set_knowledge_points` | `section_idx integer` | 这个知识点出自文件的第几节（0 起）。薄弱节按 `(file_id, section_idx)` 聚合，没有它答题历史与「节」之间没有任何连接 |
| `quizzes` | `explanation text` | 生成时模型已经给出的解析。存下来是错题讲解，删掉只是把已付过的 token 扔掉 |
| `quiz_sets` | `quiz_types jsonb NOT NULL DEFAULT '["single_choice","fill_blank"]'` | 这套**允许**哪些题型。它是生成前的输入，而生成跑在另一个进程里（worker 只认库里那一份） |

## 为什么三列的可空性不一样

- `section_idx` 允许 NULL：老知识点没节就是没节。PDF 在 S3 之前全部 `section_idx`
  为 NULL，补一个假的节比留 NULL 更糟（薄弱节会算到一个不存在的节上）。
- `explanation` 允许 NULL：老题没存过解析，编一个比留空更糟。
- `quiz_types` 有 `DEFAULT`：老套卡拿到「两种都允许」，与它们当时的行为一致，
  因此**不需要回填**；新库走 `create_all` 时拿 `models.QuizSet.quiz_types` 的
  `server_default`，两条路径必须给出同一个值（同 `category` / `chunker_version`）。

## 不做什么

- 不建索引：`section_idx` 只按 `set_id` 分组读（`ix_quiz_set_knowledge_points_set`
  够用）；`quiz_types` 只按主键单行读。
- **不动 `difficulty`**：Q1 删的是生成链路上的难度，不是这两列的历史值（删列会让
  回滚变成「数据回不来」）。不删列、不改类型、不写默认值。

## 部署顺序

**先跑 022，再起新代码。** `models.py` 里有的列、库里没有，任何
`SELECT quiz_sets` / `SELECT quizzes` / `SELECT quiz_set_knowledge_points` 都会
`UndefinedColumn`，而 `create_all` 只补表不补列。

回滚：`DROP COLUMN` 这三列（老代码不认它们）。

用法（先备份，再执行）：

    cd backend
    .venv\\Scripts\\python.exe migrations/022_quiz_sections_and_explanation.py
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

# 三条加列语句，顺序即文档顺序；重复执行全 no-op
ALTER_STATEMENTS = (
    "ALTER TABLE quiz_set_knowledge_points ADD COLUMN IF NOT EXISTS section_idx integer",
    "ALTER TABLE quizzes ADD COLUMN IF NOT EXISTS explanation text",
    "ALTER TABLE quiz_sets ADD COLUMN IF NOT EXISTS quiz_types"
    " jsonb NOT NULL DEFAULT '[\"single_choice\",\"fill_blank\"]'::jsonb",
)

# 与 ALTER_STATEMENTS 逐条对应，只用于报告「这次真正加了哪几列」
COLUMNS = (
    ("quiz_set_knowledge_points", "section_idx"),
    ("quizzes", "explanation"),
    ("quiz_sets", "quiz_types"),
)


@dataclass
class MigrationReport:
    executed: bool
    # 本次真正加上的列（已存在的不算），便于重复执行时肉眼确认幂等
    columns: list[str] = field(default_factory=list)


async def _add_column(session, table: str, column: str, statement: str) -> bool:
    """加列前先问库里有没这一列；返回这次是否真的加了。"""
    existed = (
        await session.execute(
            text(
                """
                SELECT 1 FROM information_schema.columns
                WHERE table_name = :table AND column_name = :column
                """
            ),
            {"table": table, "column": column},
        )
    ).scalar()
    await session.execute(text(statement))
    return existed is None


async def apply(session_factory=get_session) -> MigrationReport:
    """加三列；可重复调用。"""
    report = MigrationReport(executed=True)

    async with session_factory() as session:
        for (table, column), statement in zip(COLUMNS, ALTER_STATEMENTS):
            if await _add_column(session, table, column, statement):
                report.columns.append(f"{table}.{column}")

        await session.commit()

    logger.info("migration_022_completed", **asdict(report))
    return report


def main() -> None:
    report = asyncio.run(apply())
    print(json.dumps(asdict(report), ensure_ascii=False, indent=2))
    print(
        "\n出题重设的三列已就绪：quiz_set_knowledge_points.section_idx / "
        "quizzes.explanation / quiz_sets.quiz_types（默认两种题型）。"
        "difficulty 两列与老数据一律不动。"
    )


if __name__ == "__main__":
    main()
