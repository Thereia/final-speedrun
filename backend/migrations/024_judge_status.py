"""024_judge_status：答题记录允许「还没判」（纯加法 + 放松两个 NOT NULL，可重复执行）。

## 做什么

| 对象 | 动作 | 说明 |
|---|---|---|
| `user_quiz_history.is_correct` | `DROP NOT NULL` | NULL = 还没判出对错（判卷是异步的，提交那一刻未知） |
| `user_quiz_history.correct_answer` | `DROP NOT NULL` | 简答题可能没有可逐字比对的标准答案串 |
| `user_quiz_history.judge_status` | 新增 `varchar(10) NOT NULL DEFAULT 'done'` | `pending` / `done` / `failed` |
| `user_quiz_history.judge_reason` | 新增 `text` | 判卷给的理由（可空） |
| `user_quiz_history.judge_confidence` | 新增 `smallint` | 0–100（可空）：判卷模型自报的把握 |

## 为什么要改口径

异步判卷下，「提交」与「判出对错」是两件事：Q4 的简答题在提交那一刻模型还没判，
`is_correct` 必须是 NULL，而原来的 `NOT NULL` 让这一行插不进去。三个 `judge_*`
列是这条记录的判卷状态机：`pending → done`（判成）或 `pending → failed`（判卷失败，
可重判）。**口径先改，后面 Q2/Q3/Q4 全部建在这份契约上**，不在各自的 PR 里再改一次。

## 为什么老数据不需要 UPDATE

`DEFAULT 'done'` 就是老数据的语义：024 之前的库只有即时判分一条路径，每一行的
`is_correct` 都是当场算出来的。PG 11+ 加带默认值的 `NOT NULL` 列是元数据操作，
不回写表，36 行历史一秒内跑完，行内容也不变（幂等见下）。

## 为什么 `judge_status` 给默认值而不是 NULL

「没有判卷记录」与「已判完」是同一件事：写这一行的人当场就知道对错。给 NULL 会
多出一个「状态未知」的第四态，读侧每次都得把 `NULL` 当 `done` 兜一遍——那正是
`022` 里 `quiz_types` 走 `DEFAULT` 的同一个理由。`models.py` 用
`server_default="done"` 与新库的 `create_all` 对齐，两条路得到同一个默认值。

## 为什么 0–100 的把握用 `smallint`

足够（`smallint` 到 32767），零成本；不写成 `numeric` 是因为读侧只有「高/低」两种用法，
多存小数位没人为它买单。

## 不做什么

- 不建索引：三列都只按行读（详情页拿一条作答记录）或按 `set_id` / `user_id`
  的小结果集过滤，现有索引覆盖。
- 不加 `judge_status IN (...)` 的 CHECK：Q4 还要落「用户申诉」等状态，枚举在这一步
  钉死会让 Q4 再改一次表；值域由 `models.py` 与写侧共同约束。
- 不回填、不改 `is_correct` 语义、不碰 `quizzes.correct_answer`（出题表的口径在 Q4 里定）。

## 部署顺序

**先跑 024，再起新代码。** `models.py` 里有列、库里没有，任何
`SELECT user_quiz_history` 都会 `UndefinedColumn`，而 `create_all` 只补表不补列。
反过来的顺序是安全的：老代码不写这三列（走默认值），不读它们，`DROP NOT NULL`
也不影响它原来插的那些非空值——库可以先改。

## 幂等性

`ADD COLUMN IF NOT EXISTS` 天然 no-op；两条 `DROP NOT NULL` 先查
`information_schema.columns.is_nullable`，已经是 `YES` 就不执行。第二次运行的报告
三项全空（`--` 之外没有别的输出）。

用法（先备份，再执行）：

    cd backend
    .venv\\Scripts\\python.exe migrations/024_judge_status.py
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

TABLE = "user_quiz_history"

# 加列语句，顺序即文档顺序；重复执行全 no-op
ADD_COLUMN_STATEMENTS = (
    f"ALTER TABLE {TABLE} ADD COLUMN IF NOT EXISTS judge_status"
    " varchar(10) NOT NULL DEFAULT 'done'",
    f"ALTER TABLE {TABLE} ADD COLUMN IF NOT EXISTS judge_reason text",
    f"ALTER TABLE {TABLE} ADD COLUMN IF NOT EXISTS judge_confidence smallint",
)

# 与 ADD_COLUMN_STATEMENTS 逐条对应，只用于报告「这次真正加了哪几列」
ADDED_COLUMNS = (
    (TABLE, "judge_status"),
    (TABLE, "judge_reason"),
    (TABLE, "judge_confidence"),
)

# 要放松的 NOT NULL 列：未判时 is_correct 为 NULL，简答题可以没有标准答案串
RELAXED_COLUMNS = (TABLE, "is_correct"), (TABLE, "correct_answer")


@dataclass
class MigrationReport:
    executed: bool
    # 本次真正加上的列（已存在的不算），便于重复执行时肉眼确认幂等
    columns: list[str] = field(default_factory=list)
    # 本次真正放松的 NOT NULL 列（本来就可空的不算）
    nullable: list[str] = field(default_factory=list)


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


async def _is_nullable(session, table: str, column: str) -> bool:
    """列现在是否可空；列不存在时返回 False，让后续 DROP NOT NULL 报出真错。"""
    value = (
        await session.execute(
            text(
                "SELECT is_nullable FROM information_schema.columns"
                " WHERE table_name = :table AND column_name = :column"
            ),
            {"table": table, "column": column},
        )
    ).scalar()
    return value == "YES"


async def apply(session_factory=get_session) -> MigrationReport:
    """加三列 + 放松两个 NOT NULL；可重复调用。"""
    report = MigrationReport(executed=True)

    async with session_factory() as session:
        if not await _column_exists(session, TABLE, "is_correct"):
            # 表都没有就别往下走了：报错信息指向该先跑哪个脚本，比 UndefinedColumn 好读
            raise RuntimeError(
                f"{TABLE} 不存在：请先跑 001_notebooks.py 与 016_quiz_sets.py"
            )

        for (table, column), statement in zip(ADDED_COLUMNS, ADD_COLUMN_STATEMENTS):
            if not await _column_exists(session, table, column):
                report.columns.append(f"{table}.{column}")
            await session.execute(text(statement))

        for table, column in RELAXED_COLUMNS:
            if await _is_nullable(session, table, column):
                continue
            await session.execute(
                text(f"ALTER TABLE {table} ALTER COLUMN {column} DROP NOT NULL")
            )
            report.nullable.append(f"{table}.{column}")

        await session.commit()

    logger.info("migration_024_completed", **asdict(report))
    return report


def main() -> None:
    report = asyncio.run(apply())
    print(json.dumps(asdict(report), ensure_ascii=False, indent=2))
    print(
        "\n判卷口径已就绪：未判的行 is_correct 为 NULL / judge_status='pending'；"
        "老数据保持 'done'，不回填。"
    )


if __name__ == "__main__":
    main()
