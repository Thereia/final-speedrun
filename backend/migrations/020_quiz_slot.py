"""020_quiz_slot：给题目加上「逻辑位置」`slot` 与 `(set_id, slot)` 唯一约束。

## 做什么（四步，顺序不能换）

1. `ALTER TABLE quizzes ADD COLUMN IF NOT EXISTS slot integer`（可空）
2. **回填**：老行按 `(created_at, id)` 排出 `0 … n-1`，排在已有的 `max(slot)` 之后
3. `CREATE UNIQUE INDEX IF NOT EXISTS ux_quizzes_set_slot ON quizzes (set_id, slot)`
4. `DO` 块查 `pg_constraint` 后加 `quizzes_slot_non_negative CHECK (slot IS NULL OR slot >= 0)`

索引放在回填之后：回填一旦给出重复位置，建索引当场报错，比事后排查便宜。

## 这是本仓库第一个不是纯加法的迁移

第 2 步是一条 `UPDATE`。收益在施工单 §3.3：留 NULL 等于让「这套还缺几道」有第二
套算法（有位置的按位置算、NULL 按行数算），两套必然漂移，而 R3 的全部价值就是
只有一个口径。具体坏结果：一张老 `partial` 卡（3 行、requested=5、位置全 NULL）
被点「补全」时空位 SQL 认为 0…4 全空 → 补 5 道 → 库里变成 8 行。

回填只写 `slot` 一列、只写一次、可重复执行，失败整个事务回滚。

## `slot` 为什么可空

1. 回滚到 R2 代码后旧 `_save_quiz` 会插不带 `slot` 的行（NOT NULL 会让回滚期间出题全挂）
2. NULL 不参与唯一性（`NULLS DISTINCT`），多条 NULL 不互相冲突
3. 迁移是「先加列、后回填」，中间那一瞬间必须有 NULL 的空间

代价：NULL 是真实的第三态，由不变量 SQL（施工单 §8.2 的
`count(q.id) <> count(q.slot)`）抓出来。

## 回填的「确定性」是假的，别当成保证

`ORDER BY created_at, id` 里 `id` 是 `uuid4`，两行 `created_at` 完全相同时（克隆套
卡的 5 行就是），谁拿 0 谁拿 1 由随机 uuid 决定。这只影响**位置编号本身**，不影响
任何用户可见顺序：详情页仍按 `created_at, id` 排，卡片数字由 `COUNT` 得。回填的
幂等性来自 `WHERE slot IS NULL`，不来自排序稳定。

越界（行数 > `requested_count` 的老缺陷遗留）由 `out_of_range` 报告出来当告警。

## 幂等与部署顺序

重复执行：加列 no-op；回填 `targets` 为空 → 0 行；索引 `IF NOT EXISTS` → no-op；
`CHECK` 由 `pg_constraint` 挡住。

**先跑 020，再起新代码。** 反过来 `_save_quiz` 的新 INSERT 直接 `UndefinedColumn`，
所有出题失败。`create_all` 只补表不补列。测试库就是共享库，跑
`-m integration` 之前必须先把 020 应用到那个库（R1/R2 同样踩过）。

用法（先备份，再执行）：

    cd backend
    .venv\\Scripts\\python.exe migrations/020_quiz_slot.py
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

ADD_COLUMN = "ALTER TABLE quizzes ADD COLUMN IF NOT EXISTS slot integer"

# 回填：老行按 (created_at, id) 排队，起点是这套已有的 max(slot)+1。
#
# 幂等性来自 `WHERE q.slot IS NULL`（第二次执行 targets 为空），**不来自排序稳定**：
# 同刻两行的先后由随机 uuid 决定，见文件头。
BACKFILL = """
WITH targets AS (
  SELECT q.id,
         (SELECT COALESCE(max(slot), -1) FROM quizzes WHERE set_id = q.set_id) AS base,
         row_number() OVER (PARTITION BY q.set_id ORDER BY q.created_at, q.id) AS rn
    FROM quizzes q
   WHERE q.slot IS NULL
)
UPDATE quizzes q
   SET slot = (t.base + t.rn)::int
  FROM targets t
 WHERE q.id = t.id
   AND q.slot IS NULL
"""

CREATE_INDEX = (
    "CREATE UNIQUE INDEX IF NOT EXISTS ux_quizzes_set_slot ON quizzes (set_id, slot)"
)

# CHECK 不能引用别的表，所以上界（slot < requested_count）给不了：它由空位 SQL 的
# generate_series(0, requested_count - 1) 保证。这里只挡住负位置。
ADD_CHECK = """
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'quizzes_slot_non_negative'
    ) THEN
        ALTER TABLE quizzes
          ADD CONSTRAINT quizzes_slot_non_negative CHECK (slot IS NULL OR slot >= 0);
    END IF;
END
$$
"""


@dataclass
class MigrationReport:
    executed: bool
    column_added: bool = False
    # 本次真的写了几行位置；重复执行必然是 0
    backfilled: int = 0
    index_created: bool = False
    constraint_added: bool = False
    # 回填后位置 >= requested_count 的套卡 id：老缺陷遗留，实测应为空
    out_of_range: list[str] = field(default_factory=list)


async def _column_exists(session, table: str, column: str) -> bool:
    found = (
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
    return found is not None


async def _index_exists(session, name: str) -> bool:
    found = (
        await session.execute(
            text("SELECT 1 FROM pg_indexes WHERE indexname = :name"), {"name": name}
        )
    ).scalar()
    return found is not None


async def _out_of_range(session) -> list[str]:
    """回填之后位置越过 `requested_count` 的套卡（行数本来就 > requested 的老数据）。"""
    rows = (
        await session.execute(
            text(
                """
                SELECT DISTINCT q.set_id::text AS set_id
                  FROM quizzes q JOIN quiz_sets s ON s.id = q.set_id
                 WHERE q.slot >= s.requested_count
                 ORDER BY 1
                """
            )
        )
    ).scalars().all()
    return [str(row) for row in rows]


async def apply(session_factory=get_session) -> MigrationReport:
    """加列 → 回填 → 建唯一索引 → 加 CHECK；可重复调用。"""
    report = MigrationReport(executed=True)

    async with session_factory() as session:
        report.column_added = not await _column_exists(session, "quizzes", "slot")
        await session.execute(text(ADD_COLUMN))

        result = await session.execute(text(BACKFILL))
        report.backfilled = result.rowcount or 0

        report.index_created = not await _index_exists(session, "ux_quizzes_set_slot")
        await session.execute(text(CREATE_INDEX))

        constraint = (
            await session.execute(
                text(
                    "SELECT 1 FROM pg_constraint "
                    "WHERE conname = 'quizzes_slot_non_negative'"
                )
            )
        ).scalar()
        report.constraint_added = constraint is None
        await session.execute(text(ADD_CHECK))

        report.out_of_range = await _out_of_range(session)
        await session.commit()

    logger.info("migration_020_completed", **asdict(report))
    return report


def main() -> None:
    report = asyncio.run(apply())
    print(json.dumps(asdict(report), ensure_ascii=False, indent=2))
    if report.out_of_range:
        print(
            f"\n⚠ {len(report.out_of_range)} 套卡的行数超过 requested_count，回填给出了"
            "越界位置：这些位置不计入任何空位、但计入 COUNT，卡片按 n >= requested 收尾。"
        )
    print(
        "\n槽位已就绪：quizzes.slot（可空）+ ux_quizzes_set_slot + "
        "quizzes_slot_non_negative。"
    )


if __name__ == "__main__":
    main()
