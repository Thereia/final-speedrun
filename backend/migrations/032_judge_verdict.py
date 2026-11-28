"""032_judge_verdict：判卷结论落一列（加列 + 从 `is_correct` 回填老行）。

## 做什么（两步，都是纯加法）

1. `ALTER TABLE user_quiz_history ADD COLUMN IF NOT EXISTS judge_verdict varchar(16)`
2. **回填**：`is_correct = true → 'correct'`，`false → 'incorrect'`；
   `is_correct IS NULL`（pending / failed）的行**留 NULL**

## 为什么要这一列

判卷本来是两档（对 / 错），落成一个 `is_correct` 就够了。Q4 起是三档
（`correct` / `partial` / `incorrect`），而 `partial` 落库时 `is_correct = false`——
`is_correct` 单独拎不出「小错」与「错」。读侧要按三档分叉（判对/partial 不给参考答案，
判错才给），就得有地方存这个三档值。

**不能**拿 `judge_reason` 的「部分正确：」前缀当协议：那等于把一个状态拆成
「布尔 + 字符串解析」两处，第二处（前缀文案）迟早跟着提示词一起改，改的那一刻
所有历史答疑全部静默降级成「错」。文案是给人看的，列是给机器读的，别混。

## 为什么老行只从 `is_correct` 推，不猜 `partial`

`partial` 这个概念进库是 Q4；回填要回答的是「这行当初判成了什么」，而当初只有两档。
用 `judge_reason` 里有没有「部分正确」去反推，正是上面那条「不许用前缀当协议」的
同一种做法（而且历史行的 reason 文案已经被改写过一次）。

**已知代价**：这一列上线之前判成 `partial` 的老行，回填后是 `incorrect`——它们会
显示参考答案。数量极小（本列上线前只有 Q4 那批测试数据），且这是「宁可多给答案、
不可少给一次」的方向，不另做迁移。

## 为什么可空、没有 DEFAULT

NULL 是有意义的第三态：**这一行还没有判出结论**（`judge_status` 是 `pending` /
`failed`）。给 `DEFAULT 'incorrect'` 会把「没判出来」记成「答错了」，那正是 024 花了
一整条迁移才区分开的两件事。写侧（提交 / 判卷回写 / 重判）显式写它，读侧把 NULL
当「没有 triplet 里的第二档」，不兜底成任何字符串。

## 部署顺序

**先跑 032，再起新代码。** 代码先上会让每条 `SELECT … judge_verdict FROM
user_quiz_history` 都 `UndefinedColumn`（答题历史整页 500），而 `create_all` 只补表
不补列。库先改则安全：老代码不读不写这一列。

回滚：`ALTER TABLE user_quiz_history DROP COLUMN judge_verdict`（老代码不认它）。

## 幂等性

`ADD COLUMN IF NOT EXISTS` 天然 no-op；回填带 `WHERE judge_verdict IS NULL`，第二次
运行 0 行。第二次运行的报告是 `column_added: false` / `backfilled: 0`，只剩分布数字。

用法（先备份，再执行）：

    cd backend
    .venv\\\\Scripts\\\\python.exe migrations/032_judge_verdict.py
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
COLUMN = "judge_verdict"

ADD_COLUMN = f"ALTER TABLE {TABLE} ADD COLUMN IF NOT EXISTS {COLUMN} varchar(16)"

# 回填：老行的三档只可能是两档，`is_correct` 就是它的全部信息。
# `is_correct IS NULL` 的行（pending / failed）不进这条 WHERE：它们本来就没有 verdict。
BACKFILL = f"""
UPDATE {TABLE}
   SET {COLUMN} = CASE WHEN is_correct THEN 'correct' ELSE 'incorrect' END
 WHERE {COLUMN} IS NULL
   AND is_correct IS NOT NULL
"""


@dataclass
class MigrationReport:
    executed: bool
    column_added: bool = False
    # 本次真的回填了几行；重复执行必然是 0
    backfilled: int = 0
    # 跑完之后的分布（verdict → 行数，NULL 归到 "（未判）"）：报告要看得出回填成了什么样
    distribution: dict[str, int] = field(default_factory=dict)


async def _column_exists(session, table: str, column: str) -> bool:
    found = (
        await session.execute(
            text(
                "SELECT 1 FROM information_schema.columns"
                " WHERE table_name = :table AND column_name = :column"
            ),
            {"table": table, "column": column},
        )
    ).scalar()
    return found is not None


async def _distribution(session) -> dict[str, int]:
    """回填后各档的行数；NULL 单独一档（那是还没判出结论的行）。"""
    rows = (
        await session.execute(
            text(
                f"SELECT COALESCE({COLUMN}, '（未判）') AS verdict, count(*) AS n"
                f" FROM {TABLE} GROUP BY 1 ORDER BY 1"
            )
        )
    ).all()
    return {str(verdict): int(count) for verdict, count in rows}


async def apply(session_factory=get_session) -> MigrationReport:
    """加列 → 回填；可重复调用。"""
    report = MigrationReport(executed=True)

    async with session_factory() as session:
        if not await _column_exists(session, TABLE, "is_correct"):
            # 表都没有就别往下走了：报错信息指向该先跑哪个脚本，比 UndefinedTable 好读
            raise RuntimeError(f"{TABLE} 不存在：请先跑 001_notebooks.py 与 016_quiz_sets.py")

        report.column_added = not await _column_exists(session, TABLE, COLUMN)
        await session.execute(text(ADD_COLUMN))

        result = await session.execute(text(BACKFILL))
        report.backfilled = result.rowcount or 0

        report.distribution = await _distribution(session)
        await session.commit()

    logger.info("migration_032_completed", **asdict(report))
    return report


def main() -> None:
    report = asyncio.run(apply())
    print(json.dumps(asdict(report), ensure_ascii=False, indent=2))
    print(
        "\n判卷三档已落库：user_quiz_history.judge_verdict（varchar(16)，可空）。"
        "\n老行按 is_correct 回填成 correct / incorrect；没判出结论的行留 NULL。"
    )


if __name__ == "__main__":
    main()
