"""030_quiz_type：题目落一列题型（加列 → 按 `options` 回填 → 装 NOT NULL）。

## 做什么（三步，顺序不能换）

1. `ALTER TABLE quizzes ADD COLUMN IF NOT EXISTS quiz_type varchar(20)`（可空）
2. **回填**：只认「有没有选项」
3. `ALTER TABLE quizzes ALTER COLUMN quiz_type SET NOT NULL`

顺序反了会 23502（NOT NULL 拦下还没有值的行），所以回填必须夹在中间。

## 为什么要这一列

Q4 之前题型不落库：前端靠 `options.length > 0` 猜「有选项 = 选择题，否则填空」。
简答题加进来之后这条推断就废了——`fill_blank` 与 `short_answer` **都是
`options IS NULL`**，猜不出来。列还必须显式写死：题型原本由 worker 的
`allowed[slot % len(quiz_types)]` 算，依赖「这套的题型列表从没改过」，是隐式耦合。

## 回填为什么只认 `options`，**不能**写 `slot % len(quiz_types)`

022 之前根本没有 `quiz_types` 列，题型是模型自己挑的；022 给老套卡补的
`DEFAULT '["single_choice","fill_blank"]'` 意思是「两种都允许」，**不是**「按 slot
轮转」。照着 `slot % len()` 回填会把老数据写错：一条 `slot=1`、模型当时出成选择题
（`options` 有值）的行，`1 % 2 = 1` → 被写成 `fill_blank`。共享库上就有这种行
（2026-11-28 实测：`slot=1` 的 6 行里 3 行带选项）。

030 之前只剩两种可能（`short_answer` 历史上不存在）：`options` 非空数组的是选择题，
其余（NULL 或空数组）是填空题。**「有没有 options」是无损且唯一正确的判据。**

（顺带记一笔：`quiz_types` 是 JSONB，`s.quiz_types[idx]` 这种方括号下标返回带双引号
的 jsonb，写进 `varchar(20)` 会存成 `"single_choice"`。要用 `->>`。这条回填里不用。）

## 为什么没有 DEFAULT

列的值必须由写侧说清楚：`_save_quiz` 与 `duplicate` 都显式写它。给一个
`DEFAULT 'single_choice'` 会让「忘了写」变成「静默记成选择题」——填空题和简答题
都会被记错，而且没有任何地方会报错。老行由回填兜住，新行由写侧兜住，中间不需要
第三种真相。

代价：任何直接 `INSERT INTO quizzes` 而没写这一列的调用方（测试里的造数、别的
分支上的老代码）会撞 NOT NULL。**这是有意的**：迁移先跑、代码后上（见下）。

## 部署顺序

**先跑 030，再起新代码。** 反过来的顺序（代码先上、库没有列）会让每一条
`SELECT quizzes` / `INSERT INTO quizzes` 都 `UndefinedColumn`，出题与做题全挂，
而 `create_all` 只补表不补列。库先改则安全：老代码不读不写这一列，插入会被
NOT NULL 拒——这也是它比「先上代码」更容易被发现的一点。

回滚：`ALTER TABLE quizzes ALTER COLUMN quiz_type DROP NOT NULL` 然后
`DROP COLUMN`（老代码不认它）。

## 幂等性

`ADD COLUMN IF NOT EXISTS` 天然 no-op；回填 `WHERE quiz_type IS NULL` 第二次 0 行；
`SET NOT NULL` 先查 `information_schema.columns.is_nullable`，已经是 `NO` 就不执行。
第二次运行的报告是 `backfilled: 0`、两个 `*_added: false`，只剩分布数字。

用法（先备份，再执行）：

    cd backend
    .venv\\\\Scripts\\\\python.exe migrations/030_quiz_type.py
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

TABLE = "quizzes"
COLUMN = "quiz_type"

ADD_COLUMN = f"ALTER TABLE {TABLE} ADD COLUMN IF NOT EXISTS {COLUMN} varchar(20)"

# 回填：**只认「有没有 options」**。`options` 是非空数组 → 选择题，其余 → 填空题。
# 判据写在一处、只写一次、幂等性来自 `WHERE quiz_type IS NULL`。
# `jsonb_array_length` 只在数组上有意义：库里 `options` 只有「数组」与「NULL」两种
# 形状（2026-11-28 实测 15 数组 + 9 NULL），所以不必先判 `jsonb_typeof`。
BACKFILL = f"""
UPDATE {TABLE}
   SET {COLUMN} = CASE
         WHEN options IS NOT NULL AND jsonb_array_length(options) > 0
           THEN 'single_choice'
         ELSE 'fill_blank'
       END
 WHERE {COLUMN} IS NULL
"""

SET_NOT_NULL = f"ALTER TABLE {TABLE} ALTER COLUMN {COLUMN} SET NOT NULL"


@dataclass
class MigrationReport:
    executed: bool
    column_added: bool = False
    # 本次真的回填了几行；重复执行必然是 0
    backfilled: int = 0
    not_null_added: bool = False
    # 跑完之后的分布（题型 → 行数）：迁移的报告要给得出「回填成了什么样」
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


async def _is_nullable(session, table: str, column: str) -> bool:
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


async def _distribution(session) -> dict[str, int]:
    """回填后各题型的行数（按题型名排序），跑完能一眼看出「15 选择 / 9 填空」。"""
    rows = (
        await session.execute(
            text(f"SELECT {COLUMN}, count(*) AS n FROM {TABLE} GROUP BY 1 ORDER BY 1")
        )
    ).all()
    return {str(name): int(count) for name, count in rows}


async def apply(session_factory=get_session) -> MigrationReport:
    """加列 → 回填 → 装 NOT NULL；可重复调用。"""
    report = MigrationReport(executed=True)

    async with session_factory() as session:
        if not await _column_exists(session, TABLE, "options"):
            # 表都没有就别往下走了：报错信息指向该先跑哪个脚本，比 UndefinedTable 好读
            raise RuntimeError(f"{TABLE} 不存在：请先跑 016_quiz_sets.py 与 022")

        report.column_added = not await _column_exists(session, TABLE, COLUMN)
        await session.execute(text(ADD_COLUMN))

        result = await session.execute(text(BACKFILL))
        report.backfilled = result.rowcount or 0

        if await _is_nullable(session, TABLE, COLUMN):
            await session.execute(text(SET_NOT_NULL))
            report.not_null_added = True

        report.distribution = await _distribution(session)
        await session.commit()

    logger.info("migration_030_completed", **asdict(report))
    return report


def main() -> None:
    report = asyncio.run(apply())
    print(json.dumps(asdict(report), ensure_ascii=False, indent=2))
    print(
        "\n题型列已就绪：quizzes.quiz_type（varchar(20)，NOT NULL）。"
        "老行按「有没有 options」回填成 single_choice / fill_blank，"
        "没有按 slot 轮转推断。"
    )


if __name__ == "__main__":
    main()
