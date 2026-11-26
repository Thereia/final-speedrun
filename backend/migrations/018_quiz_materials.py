"""018_quiz_materials：让题目挂上「出自哪份资料、哪个知识点」（纯加法）。

## 做什么

1. 建 `quiz_set_knowledge_points`：一张套卡从勾选资料里提炼出的知识点清单
2. `quizzes.knowledge_point_id`：这一题考的是哪个知识点（`ON DELETE SET NULL`，
   知识点被删时题目留下、只丢指向）
3. `quizzes.source_file_id`：这一题出自哪份文件（同样 `SET NULL`）
4. `quiz_sets.source_file_ids`：这次出题勾选了哪几份文件（复现与卡片展示用）
5. `quiz_sets.topic`：用户给的出题方向（worker 与请求不在同一个进程，方向必须落库）

## 为什么知识点是表而不是 JSONB 列

`quizzes.knowledge_point_id` 要指向具体一行，JSONB 数组里的元素没有外键；而
`question_count` / `accuracy` 这类派生值（每做一道题就变）不进表——读时按
`GROUP BY knowledge_point_id` 算，口径只留一处（docs/quiz-gen-from-materials.md §3.3）。

## 为什么不加 `chapter` 之外的元数据

`page` 只在 PDF 有意义，DOCX 全是 NULL；`chapter` 判不出来时写「未标注」而不是
NULL，读侧就不用为「没有章节」再写一条分支。

## 为什么 topic 也在 018（规格 §6 的清单之外）

规格 §6 列了四列/一张表，但 `POST /api/quiz-sets` 的 `topic` 必须能被后台 worker
读到——生成是在另一个进程里异步跑的，方向只有落库这一条路。少这一列，`topic`
就是个被静默丢掉的入参。

## 幂等性

建表/建索引一律 IF NOT EXISTS，加列一律 IF NOT EXISTS，不删任何列、不回填老数据
（旧题的 `knowledge_point_id` / `source_file_id` 保持 NULL：它们当初就是凭常识出的，
回填等于编造来源）。

用法（先备份，再执行）：

    cd backend
    .venv\\Scripts\\python.exe migrations/018_quiz_materials.py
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

CREATE_STATEMENTS = (
    (
        "quiz_set_knowledge_points",
        """
        CREATE TABLE IF NOT EXISTS quiz_set_knowledge_points (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            set_id uuid NOT NULL REFERENCES quiz_sets(id) ON DELETE CASCADE,
            file_id uuid NOT NULL REFERENCES files(id) ON DELETE CASCADE,
            page integer,
            chapter varchar(200) NOT NULL DEFAULT '未标注',
            point varchar(200) NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now()
        )
        """,
    ),
)

ALTER_STATEMENTS = (
    """
    ALTER TABLE quizzes
    ADD COLUMN IF NOT EXISTS knowledge_point_id uuid
        REFERENCES quiz_set_knowledge_points(id) ON DELETE SET NULL
    """,
    """
    ALTER TABLE quizzes
    ADD COLUMN IF NOT EXISTS source_file_id uuid REFERENCES files(id) ON DELETE SET NULL
    """,
    "ALTER TABLE quiz_sets ADD COLUMN IF NOT EXISTS source_file_ids jsonb",
    "ALTER TABLE quiz_sets ADD COLUMN IF NOT EXISTS topic varchar(200)",
)

INDEX_STATEMENTS = (
    # 详情接口与 worker 都按 set_id 一次取全这张套卡的知识点
    """
    CREATE INDEX IF NOT EXISTS idx_quiz_set_knowledge_points_set
    ON quiz_set_knowledge_points(set_id)
    """,
    # 「这个知识点已经出了几道题」按 knowledge_point_id 分组
    "CREATE INDEX IF NOT EXISTS idx_quizzes_knowledge_point ON quizzes(knowledge_point_id)",
)


@dataclass
class MigrationReport:
    executed: bool
    created: list[str] = field(default_factory=list)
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
    """建表、加列、建索引；可重复调用。"""
    report = MigrationReport(executed=True)

    async with session_factory() as session:
        for table, statement in CREATE_STATEMENTS:
            existed = (
                await session.execute(
                    text("SELECT to_regclass(:name)"), {"name": table}
                )
            ).scalar()
            await session.execute(text(statement))
            if existed is None:
                report.created.append(table)

        for column, table, statement in (
            ("knowledge_point_id", "quizzes", ALTER_STATEMENTS[0]),
            ("source_file_id", "quizzes", ALTER_STATEMENTS[1]),
            ("source_file_ids", "quiz_sets", ALTER_STATEMENTS[2]),
            ("topic", "quiz_sets", ALTER_STATEMENTS[3]),
        ):
            if await _add_column(session, table, column, statement):
                report.columns.append(f"{table}.{column}")

        for statement in INDEX_STATEMENTS:
            await session.execute(text(statement))

        await session.commit()

    logger.info("migration_018_completed", **asdict(report))
    return report


def main() -> None:
    report = asyncio.run(apply())
    print(json.dumps(asdict(report), ensure_ascii=False, indent=2))
    print(
        "\n知识点表已就绪：quiz_set_knowledge_points 建好，"
        "quizzes 挂上 knowledge_point_id / source_file_id，"
        "quiz_sets 挂上 source_file_ids / topic（老数据一律留空）。"
    )


if __name__ == "__main__":
    main()
