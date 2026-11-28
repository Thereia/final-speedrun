"""031_message_file_scope：检索范围落库 + 删一个死字段。

两件事，都是「列层面的收尾」：

1. `messages` 加一列 `file_ids jsonb`（可空）：**这条提问当时只在哪些资料里检索**。
2. `user_quiz_history` 删一列 `judge_confidence`：024 建的死字段，从没被写过。

## 为什么范围要落库

上一单把「问答只在这些资料里检索」接通了（`ChatRequest.file_ids` → `AgentState`
→ 三处检索调用），但范围只活在前端那条提问对象里。刷新页面之后历史消息从后端
拉回，**没有一个字段能带回范围**，于是「重新生成」退回「全部资料」——用户问的
还是同一句话，凭什么换一批资料。

同表早就有三个「每条消息带上它当时的上下文」的列（`sources` / `stages` /
`selected_tools`），`file_ids` 是第四个，形状照旧的来：JSONB，可空。

## 语义：`NULL` = 全部，数组 = 当时的范围

请求侧的契约是「省略 / null / 空数组 = 全部已启用资料」（与出题那边同一份）。
落库时把这三者统一写 `NULL`：**「全部」在库里只有一种写法**。存成 `[]` 的话读侧
要判两遍，两种表示迟早有一边漏掉，而 `[]` 被误读成「什么都不查」是最坏的漏法。

## 为什么不回填老行

「范围」这个概念在上一单之前不存在。把老行回填成全部资料（写个 JSON 数组）与
留 `NULL` 同义，只是多一份要维护的真相；老行的 `NULL` 读出来就是「全部」，不报错。

## 为什么删 judge_confidence

024 给 `user_quiz_history` 加了三列判卷信息，其中 `judge_confidence`（0–100 把握）
**一行代码都没读写过**：Q4 实现时没做模型自报把握，用户口径也定成「不做分数，
只看对错」。留着的代价是每个读这张表的人都要猜它是什么意思。`judge_status` /
`judge_reason` 是活的（判卷状态机与判卷理由），一行不动。

`migrations/024_judge_status.py` **不改**：历史迁移冻结，它当初建这列是对的。

## 部署顺序

**先跑 031，再起新代码。** 反过来的顺序（代码先上、库没有列）会让每条
`SELECT … file_ids FROM messages` 都 `UndefinedColumn`，历史与问答全挂，而
`create_all` 只补表不补列。库先改则安全：老代码不读不写这一列。

回滚：`ALTER TABLE messages DROP COLUMN file_ids` + `ALTER TABLE user_quiz_history
ADD COLUMN judge_confidence smallint`（老代码不认这两个变化，回滚不影响运行）。

## 幂等性

`ADD COLUMN IF NOT EXISTS` 与 `DROP COLUMN IF EXISTS` 天然 no-op；第二次运行的
报告是 `column_added: false` / `judge_confidence_dropped: false`。

用法（先备份，再执行）：

    cd backend
    .venv\\\\Scripts\\\\python.exe migrations/031_message_file_scope.py
"""

from __future__ import annotations

import asyncio
import json
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

import structlog
from sqlalchemy import text

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from storage.database import get_session  # noqa: E402

logger = structlog.get_logger()

TABLE = "messages"
COLUMN = "file_ids"

DEAD_TABLE = "user_quiz_history"
DEAD_COLUMN = "judge_confidence"

ADD_COLUMN = f"ALTER TABLE {TABLE} ADD COLUMN IF NOT EXISTS {COLUMN} jsonb"
DROP_DEAD_COLUMN = f"ALTER TABLE {DEAD_TABLE} DROP COLUMN IF EXISTS {DEAD_COLUMN}"


@dataclass
class MigrationReport:
    executed: bool
    column_added: bool = False
    # 死字段这次真的删掉了吗；第二次跑必然是 False
    judge_confidence_dropped: bool = False
    # 目标表不存在时记一句原因，而不是抛 UndefinedTable（新库由 create_all 建表）
    dead_column_skipped: str | None = None
    # 跑完之后的分布：有范围的提问行 / 没范围的（老数据与「全部」）
    scoped: int = 0
    unscoped: int = 0


async def _table_exists(session, table: str) -> bool:
    found = (
        await session.execute(
            text(
                "SELECT 1 FROM information_schema.tables"
                " WHERE table_name = :table"
            ),
            {"table": table},
        )
    ).scalar()
    return found is not None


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


async def _scope_distribution(session) -> tuple[int, int]:
    """有范围 / 没范围的**提问行**各几行（回答行的这一列永远是 NULL，不数它）。"""
    row = (
        await session.execute(
            text(
                f"SELECT count(*) FILTER (WHERE {COLUMN} IS NOT NULL) AS scoped,"
                f"       count(*) FILTER (WHERE {COLUMN} IS NULL) AS unscoped "
                f"FROM {TABLE} WHERE role = 'user'"
            )
        )
    ).one()
    return int(row[0]), int(row[1])


async def apply(session_factory=get_session) -> MigrationReport:
    """加列 → 删死字段；可重复调用。"""
    report = MigrationReport(executed=True)

    async with session_factory() as session:
        if not await _table_exists(session, TABLE):
            # 表都没有就别往下走了：报错信息指向该先跑哪个脚本，比 UndefinedTable 好读
            raise RuntimeError(f"{TABLE} 不存在：请先跑 001_notebooks.py")

        report.column_added = not await _column_exists(session, TABLE, COLUMN)
        await session.execute(text(ADD_COLUMN))

        if not await _table_exists(session, DEAD_TABLE):
            # 新库：create_all 建这张表时 `models.py` 里已经没有这一列了，无需删
            report.dead_column_skipped = f"{DEAD_TABLE} 不存在（新库由 create_all 建表）"
        elif await _column_exists(session, DEAD_TABLE, DEAD_COLUMN):
            await session.execute(text(DROP_DEAD_COLUMN))
            report.judge_confidence_dropped = True

        report.scoped, report.unscoped = await _scope_distribution(session)
        await session.commit()

    logger.info("migration_031_completed", **asdict(report))
    return report


def main() -> None:
    report = asyncio.run(apply())
    print(json.dumps(asdict(report), ensure_ascii=False, indent=2))
    print(
        "\n范围列已就绪：messages.file_ids（jsonb，可空；NULL = 全部资料）。"
        "\nuser_quiz_history.judge_confidence 已删除（024 建的死字段）。"
    )


if __name__ == "__main__":
    main()
