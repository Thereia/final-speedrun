"""021_structured_chunking：给切片加「节」、给文件加「切法与结构来源」四列（纯加法，不回填）。

## 做什么

四条 `ADD COLUMN IF NOT EXISTS`：

| 表 | 列 | 作用 |
|---|---|---|
| `chunks` | `section_idx` | 这一块属于文件的第几节（0 起，按文档顺序） |
| `chunks` | `heading_path` | 这一节的路径，例如 `第3章 词法分析 > 3.1 词法分析程序` |
| `files` | `chunker_version` | 切法版本。老数据天然是 1，新切法写 2 |
| `files` | `structure_source` | `heading`（Markdown 的 `#`）/ `outline`（DOCX 的大纲级别）/ `none` |

## 为什么不回填

迁移里一行 UPDATE 都没有。老数据两个新块列留 NULL，读侧把 NULL 当「这份文件的块
没有节」处理——它本来就是按 800 字硬切出来的，跟任何标题都对不上，补一个假的节
比留 NULL 更糟（检索结果会显示「来自某一节」，而那一节根本不存在）。

`chunker_version` 之所以给 `DEFAULT 1` 且 `NOT NULL`：这一列的语义是「这一行是什么
时候、用什么参数切的」。老行就是老参数切的，默认值 1 恰好说对了，所以不需要回填，
也不需要允许 NULL——写 NULL 的话每个读侧都要多写一条 `COALESCE`。

`structure_source` 允许 NULL（不回填），因为「不知道」和「没有结构」在语义上不同：
老文件从来没做过结构提取，判成 `none` 等于断言它没有结构。

## 部署顺序

先跑 021，再起新代码。`models.py` 里有的列、库里没有，任何 `SELECT chunks` /
`SELECT files` 都会 `UndefinedColumn`。`create_all` 只补表不补列。

## 幂等性

四条 `ADD COLUMN IF NOT EXISTS`，重复执行是 no-op；不建表、不建索引、不删列、
不改类型、不写一行数据。`heading_path` 不建索引：现在没有任何按标题查的 SQL，
等 S3 的「按节回填」真的需要时再按那条查询的 WHERE 建。

用法（先备份，再执行）：

    cd backend
    .venv\\Scripts\\python.exe migrations/021_structured_chunking.py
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

# 四条加列语句，顺序即文档顺序；重复执行全 no-op
ALTER_STATEMENTS = (
    "ALTER TABLE chunks ADD COLUMN IF NOT EXISTS section_idx integer",
    "ALTER TABLE chunks ADD COLUMN IF NOT EXISTS heading_path text",
    "ALTER TABLE files ADD COLUMN IF NOT EXISTS chunker_version"
    " smallint NOT NULL DEFAULT 1",
    "ALTER TABLE files ADD COLUMN IF NOT EXISTS structure_source varchar(16)",
)

# 与 ALTER_STATEMENTS 逐条对应，只用于报告「这次真正加了哪几列」
COLUMNS = (
    ("chunks", "section_idx"),
    ("chunks", "heading_path"),
    ("files", "chunker_version"),
    ("files", "structure_source"),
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
    """加四列；可重复调用。"""
    report = MigrationReport(executed=True)

    async with session_factory() as session:
        for (table, column), statement in zip(COLUMNS, ALTER_STATEMENTS):
            if await _add_column(session, table, column, statement):
                report.columns.append(f"{table}.{column}")

        await session.commit()

    logger.info("migration_021_completed", **asdict(report))
    return report


def main() -> None:
    report = asyncio.run(apply())
    print(json.dumps(asdict(report), ensure_ascii=False, indent=2))
    print(
        "\n结构化切分的四列已就绪：chunks.section_idx / chunks.heading_path / "
        "files.chunker_version（默认 1）/ files.structure_source"
        "（老数据一律留 NULL 或 1，不回填）。"
    )


if __name__ == "__main__":
    main()
