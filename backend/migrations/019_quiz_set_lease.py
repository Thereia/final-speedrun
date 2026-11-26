"""019_quiz_set_lease：给套卡加上「认领 + 租约」六列（纯加法，不回填）。

## 做什么

`quiz_sets` 加六列，全部 `ADD COLUMN IF NOT EXISTS`：

| 列 | 作用 |
|---|---|
| `owner` | 认领这张卡的进程身份（`主机名:pid:8位随机`） |
| `lease_token` | 认领代数，每次认领 +1；只做条件写（fencing），不做定位/统计 |
| `lease_expires_at` | 租约到期时刻。**唯一参与过期判定的列** |
| `lease_reclaims` | 被「超租约回收」过几次（防崩溃循环，不是防烧额度） |
| `next_visible_at` | 自动退避的可见时刻（回收时写） |
| `manual_next_visible_at` | 用户手动触发的可见时刻（补全时写，优先级更高） |

## 为什么不回填

迁移里一行 UPDATE 都没有，读侧把 NULL 一律当「无限久以前」：

    COALESCE(lease_expires_at, '-infinity'::timestamptz) < now()

「当有效」等于给升级前在跑的行发一张无限长的租约，那正是要杀的永久卡死换了
个形状；「不判 NULL」更糟（`NULL < now()` 求值是 NULL，这些行既不会收尾也不会
回收，一个字节都不动）。

代价：升级瞬间所有「升级前在跑」的 running 行立刻进候选集，第一轮收敛会先把
题已够数的收尾、其余回收。这不烧额度——出题落库前的查重会挡住重复题；真正
多花的是一次资料准备。

## 部署顺序（反过来会让接口和 worker 一起挂）

先跑 019，再起新代码。`models.py` 里有列、库里没有，任何 `SELECT quiz_sets` 的
语句都会 `UndefinedColumn`。`create_all` 只补表不补列。

## 幂等性

六个 `ADD COLUMN IF NOT EXISTS`，重复执行是 no-op，不建表、不建索引、不删列、
不改类型。索引复用 `ix_quiz_sets_status`：`quiz_sets` 是「几十套到几千套」的量级，
一轮收敛是三条全表顺序扫（亚毫秒）；多一个索引就多维护一个，而且 WHERE 一改
索引会静默失效。

用法（先备份，再执行）：

    cd backend
    .venv\\Scripts\\python.exe migrations/019_quiz_set_lease.py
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

# 六条加列语句，顺序即文档顺序；重复执行全 no-op
ALTER_STATEMENTS = (
    "ALTER TABLE quiz_sets ADD COLUMN IF NOT EXISTS owner varchar(80)",
    "ALTER TABLE quiz_sets ADD COLUMN IF NOT EXISTS lease_token bigint NOT NULL DEFAULT 0",
    "ALTER TABLE quiz_sets ADD COLUMN IF NOT EXISTS lease_expires_at timestamptz",
    "ALTER TABLE quiz_sets ADD COLUMN IF NOT EXISTS lease_reclaims integer NOT NULL DEFAULT 0",
    "ALTER TABLE quiz_sets ADD COLUMN IF NOT EXISTS next_visible_at timestamptz",
    "ALTER TABLE quiz_sets ADD COLUMN IF NOT EXISTS manual_next_visible_at timestamptz",
)

# 与 ALTER_STATEMENTS 逐条对应，只用于报告「这次真正加了哪几列」
COLUMNS = (
    "owner",
    "lease_token",
    "lease_expires_at",
    "lease_reclaims",
    "next_visible_at",
    "manual_next_visible_at",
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
    """加六列；可重复调用。"""
    report = MigrationReport(executed=True)

    async with session_factory() as session:
        for column, statement in zip(COLUMNS, ALTER_STATEMENTS):
            if await _add_column(session, "quiz_sets", column, statement):
                report.columns.append(f"quiz_sets.{column}")

        await session.commit()

    logger.info("migration_019_completed", **asdict(report))
    return report


def main() -> None:
    report = asyncio.run(apply())
    print(json.dumps(asdict(report), ensure_ascii=False, indent=2))
    print(
        "\n租约列已就绪：quiz_sets 挂上 owner / lease_token / lease_expires_at / "
        "lease_reclaims / next_visible_at / manual_next_visible_at"
        "（老数据一律留 NULL / 0，不回填）。"
    )


if __name__ == "__main__":
    main()
