"""027_drop_file_knowledge_tables：删掉 Q2 的两张文件级旧表（**代码上线后再跑**）。

> **状态：已在共享库执行（2026-11-27 17:32）**。删前两张表各 0 行，导出在
> `backend/.backups/027/`；`storage/models.py` 里那两个 ORM 类同一天删掉，所以
> `create_all` 不会再建出空壳。连跑第二遍输出 `dropped=[]`（本脚本可重复执行）。
> 这份文件留着是记录「为什么分成 026 + 027 两步」，不是为了再跑一遍。

## 一句话

`026` 只做加法（建新表、搬数据、留旧表），本脚本才是「把旧表删掉」的那一半。
两个脚本分开的理由不是洁癖，是**部署顺序**：

```
① 跑 026          老代码仍可工作：旧表还在，只是多了新表
② 上线新代码        读写新表
③ 观察一天          出问题还能回滚到旧代码（旧表还在，数据也还在）
④ 跑本脚本          这时删表才没有回滚价值
```

反过来（026 里顺手 DROP）会让「迁移完成到代码上线」之间的老代码 `UndefinedTable`：
025 的惯例是「先迁移再起代码」，但那条成立是因为它是**纯加法**。

## 为什么每条都带 `IF EXISTS`

新库（`init_db()` 的 `create_all`）本来就没有这两张表：它建的是 `models.py` 当前
的形状，而新库的建库路径根本不经过迁移。少了 `IF EXISTS`，本脚本在新库上直接报错，
而新库恰恰是最不需要它的地方。

## 跑之前请确认

1. **`026` 已经跑过**（搬过数据）。没跑就删表等于把 Q2 的积累直接丢掉。脚本自己
   也守这一条：`notebook_knowledge_points` 不存在就直接 `RuntimeError`，一行都不删。
   守卫的边界要看清：它认的是「新表在不在」，挡得住「老库里 026 没跑」；挡不住
   「新库由 `create_all` 建了那三张表、而旧表恰好也还在」这种手工造出来的库
2. **新代码已经上线并稳定**：删表之后回滚到旧代码会 500
3. **两张旧表已经导出**。2026-11-27 那次执行前的导出在 `backend/.backups/027/`；
   `backend/.backups/026/` 里的那份导出**当时并不存在**（本机从没跑过 026 的备份
   分支），所以「回滚依据」在那次执行时实际只有 027 自己这份

## 本脚本不做什么

- 不动 `notebook_knowledge_points` / `knowledge_point_evidence` /
  `notebook_knowledge_extractions`（新表是新代码在用的）
- 不动 `quiz_set_knowledge_points` 与它的 `point_id` 列
- 不改 `storage/models.py`。**顺序是刻意的**：迁移脚本先落地、代码改动单独一个提交，
  回滚时各自独立。两个旧 ORM 类在 027 执行之后单独删掉；反过来的话（类还在就先删表），
  下一次 `create_all` 立刻把两张空表建回来，等于白删一遍

用法（`026` 跑过、新代码上线之后）：

    cd backend
    .venv\\Scripts\\python.exe migrations/027_drop_file_knowledge_tables.py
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

# 删表顺序无所谓（两张表之间没有外键），按「先点后状态」写，与 026 的建表顺序相反
DROPPED_TABLES = ("file_knowledge_points", "file_knowledge_extractions")


@dataclass
class MigrationReport:
    executed: bool
    # 本次真正删掉的表（本来就不存在的不算）
    dropped: list[str] = field(default_factory=list)
    # 删之前各有几行（留个数字，方便事后回答「删了多少」）
    rows: dict[str, int] = field(default_factory=dict)


async def _table_exists(session, table: str) -> bool:
    return (
        await session.execute(
            text("SELECT to_regclass(:table)"),
            {"table": f"public.{table}"},
        )
    ).scalar() is not None


async def apply(session_factory=get_session) -> MigrationReport:
    """删两张旧表；可重复调用（第二遍什么都不删）。"""
    report = MigrationReport(executed=True)

    async with session_factory() as session:
        if not await _table_exists(session, "notebook_knowledge_points"):
            # 新表都没有就说明 026 没跑过：这时删旧表等于丢数据
            raise RuntimeError(
                "notebook_knowledge_points 不存在：请先跑 026_notebook_knowledge_points.py"
            )

        for table in DROPPED_TABLES:
            if not await _table_exists(session, table):
                continue
            report.rows[table] = int(
                (await session.execute(text(f"SELECT count(*) FROM {table}"))).scalar()
                or 0
            )
            await session.execute(text(f"DROP TABLE IF EXISTS {table}"))
            report.dropped.append(table)

        await session.commit()

    logger.info("migration_027_completed", **asdict(report))
    return report


def main() -> None:
    report = asyncio.run(apply())
    print(json.dumps(asdict(report), ensure_ascii=False, indent=2))
    if not report.dropped:
        print("\n两张旧表都不存在：本脚本没什么可删的（新库或已经删过）。")
        return
    print(
        "\n文件级旧表已删除："
        + " / ".join(report.dropped)
        + "\n此后回滚到 Q2 的代码会 500。删前导出的两份 JSON 在 backend/.backups/027/。"
    )


if __name__ == "__main__":
    main()
