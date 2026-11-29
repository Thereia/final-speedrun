"""025_file_knowledge_points：文件级知识点缓存（纯加法，可重复执行）。

## 做什么

| 对象 | 动作 | 说明 |
|---|---|---|
| `file_knowledge_extractions` | 建表 | 一份文件一行：提炼状态、批数进度、截断标记、连续失败次数 |
| `file_knowledge_points` | 建表 | 文件级知识点清单（`point_key` 去重，`order_index` 文档序） |
| `ix_file_knowledge_points_file` | 建索引 | `(file_id, order_index)`：读侧永远按这两列取 |
| `file_knowledge_points.chapter` | 补列（`ADD COLUMN IF NOT EXISTS`） | 刻意超出施工单 §2 的一列，理由见下 |

两表都 `REFERENCES files(id) ON DELETE CASCADE`：资料删掉，它的清单与状态一起走，
不留孤儿行。

## 为什么按文件存，不按套卡

Q2 之前知识点是**出题时按套提炼**的（`quiz_set_knowledge_points`），后果有三条：
同一份课件每套题重算一次（每次都烧模型调用）、只基于每文件 5 段抽样（57 页的课件
是 5/58 块）、用户看不到清单。改成文件级之后这三件事一起解决，代价是「第一次用到
这份资料的那套题变慢」，写在 `docs/archive/plan-q-side.md` §2.1。

**不删也不改 `quiz_set_knowledge_points`**：出题时把文件级的点**复制**进去，
`quizzes.knowledge_point_id` 的外键与下游所有 JOIN 一行不动。

## 为什么多出一列 `chapter`

施工单 §2 的建表语句里没有它，这里是**刻意补的**，理由是施工单自己要求的两件事
必须有人在提炼时记下来：§3.3「`chapter` 优先取该块的 `heading_path`」、§4.2「复制进
`quiz_set_knowledge_points` 时带 `chapter`」。事后再推只能 join 块表猜，而「没有节」
的格式（当前 PDF）根本推不出来——那正是最需要这个字段的文件。

## 为什么 `retry_count` 和 `status` 分开

「还能不能重试」必须是一列可判断的事实，不能编码进 `error_message` 的自由文本里
（那样下一次判断只能靠字符串匹配，且文案一改就静默改变行为）。`status` 说终态，
`retry_count` 说「已经连续失败几次」，`>= 2` 才转 `gave_up`。

`retry_count` 是**连续**计数：一次成功就归零，否则一份很久以前失败过的文件会在
两次无关的偶发失败之后就永久 `gave_up`。

## 为什么不建 `SELECT FOR UPDATE` 那类锁

提炼期间模型调用可能几十秒，那段时间持有行锁正是 R1 拆掉的坑（见 plan §2.3）。
幂等靠 `UNIQUE (file_id, point_key)` + `ON CONFLICT DO NOTHING` 兜底：两个请求同时
首次提炼同一份文件，最坏多花一次调用，落库结果一致。

## 部署顺序

**先跑 025，再起新代码。** `models.py` 里有这两张表、库里没有，出题路径第一次调用
`ensure_file_points` 就会 `UndefinedTable`。反过来的顺序是安全的：老代码不碰这两张表。

新库 / 清库重建**不要**跑它：`init_db()` 的 `create_all` 会按 `models.py` 直接建好
当前形状（本脚本与它必须逐列一致）。

## 幂等性

两条 `CREATE TABLE IF NOT EXISTS`、一条 `CREATE INDEX IF NOT EXISTS` 与一条
`ADD COLUMN IF NOT EXISTS`，第二次运行报告里两张表都是「已存在」。不写任何 UPDATE /
回填，所以重跑不会动数据。

用法（先备份，再执行）：

    cd backend
    .venv\\Scripts\\python.exe migrations/025_file_knowledge_points.py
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

EXTRACTIONS_TABLE = "file_knowledge_extractions"
POINTS_TABLE = "file_knowledge_points"

# 与 `storage/models.py` 的两个模型逐列对应。列顺序也照抄，方便肉眼对账。
# 建表与建索引分两组：报告要说「这次建了哪几张表」，而索引不是表。
CREATE_TABLE_STATEMENTS = (
    # --- 状态表 ---------------------------------------------------------
    f"""
    CREATE TABLE IF NOT EXISTS {EXTRACTIONS_TABLE} (
        file_id        uuid PRIMARY KEY REFERENCES files(id) ON DELETE CASCADE,
        status         varchar(16) NOT NULL,
        extracted_at   timestamptz,
        batch_total    smallint NOT NULL DEFAULT 0,
        batch_done     smallint NOT NULL DEFAULT 0,
        truncated      boolean NOT NULL DEFAULT false,
        retry_count    smallint NOT NULL DEFAULT 0,
        error_message  text
    )
    """,
    # --- 清单表 ---------------------------------------------------------
    f"""
    CREATE TABLE IF NOT EXISTS {POINTS_TABLE} (
        id            uuid PRIMARY KEY,
        file_id       uuid NOT NULL REFERENCES files(id) ON DELETE CASCADE,
        point_key     varchar(200) NOT NULL,
        point         varchar(200) NOT NULL,
        chapter       varchar(200) NOT NULL DEFAULT '未标注',
        section_idx   integer,
        section_key   integer GENERATED ALWAYS AS (COALESCE(section_idx, -1)) STORED,
        page          integer,
        order_index   integer NOT NULL,
        created_at    timestamptz NOT NULL
    )
    """,
)

CREATE_INDEX_STATEMENTS = (
    f"""
    CREATE INDEX IF NOT EXISTS ix_file_knowledge_points_file
        ON {POINTS_TABLE} (file_id, order_index)
    """,
    # 唯一性：文件 + 节 + 归一化名。**不是 (file_id, point_key)**——那会把
    # 「React（前端框架）」与「ReAct（agent 范式）」这类同形不同义的概念合并掉，
    # 后一条静默消失。带上节号之后，不在同一节就各留一条。
    f"""
    CREATE UNIQUE INDEX IF NOT EXISTS uq_file_knowledge_points_file_section_key
        ON {POINTS_TABLE} (file_id, section_key, point_key)
    """,
)

# 与 CREATE_TABLE_STATEMENTS 一一对应，只用于报告「这次真正建了哪几张表」
CREATED_TABLES = (EXTRACTIONS_TABLE, POINTS_TABLE)

# 补列 / 改约束：本脚本第一次落地时是 (file_id, point_key) 的唯一约束、且没有
# chapter 与 section_key。`CREATE TABLE IF NOT EXISTS` 不会给已存在的表补列，
# 所以单独一组 `IF NOT EXISTS` 语句——与 024 处理「库已经建过表」是同一手法。
ALTER_STATEMENTS = (
    f"ALTER TABLE {POINTS_TABLE} ADD COLUMN IF NOT EXISTS chapter"
    " varchar(200) NOT NULL DEFAULT '未标注'",
    f"ALTER TABLE {POINTS_TABLE} ADD COLUMN IF NOT EXISTS section_key integer"
    " GENERATED ALWAYS AS (COALESCE(section_idx, -1)) STORED",
    # 旧唯一约束要让位：换成带节号的那一个（先删后建，顺序不能反）
    f"ALTER TABLE {POINTS_TABLE}"
    " DROP CONSTRAINT IF EXISTS uq_file_knowledge_points_file_key",
)


@dataclass
class MigrationReport:
    executed: bool
    # 本次真正建出来的表（已存在的不算），便于重复执行时肉眼确认幂等
    tables: list[str] = field(default_factory=list)
    # 两张表现在各有几行（只为让人看到「迁移没动数据」）
    rows: dict[str, int] = field(default_factory=dict)


async def _table_exists(session, table: str) -> bool:
    return (
        await session.execute(
            text("SELECT to_regclass(:table)"),
            {"table": f"public.{table}"},
        )
    ).scalar() is not None


async def apply(session_factory=get_session) -> MigrationReport:
    """建两张表 + 一条索引；可重复调用。"""
    report = MigrationReport(executed=True)

    async with session_factory() as session:
        if not await _table_exists(session, "files"):
            # 表都没有就别往下走了：报错信息指向该先跑哪个脚本，比 UndefinedTable 好读
            raise RuntimeError("files 不存在：请先跑 001_notebooks.py 与 011 之后的建库")

        for table, statement in zip(CREATED_TABLES, CREATE_TABLE_STATEMENTS):
            if not await _table_exists(session, table):
                report.tables.append(table)
            await session.execute(text(statement))

        # 先补列再建索引：唯一索引引用 `section_key`，而新库建表时它已经在表里、
        # 老库要靠这几条 ALTER 补上。顺序反了会在老库上报「列不存在」
        for statement in ALTER_STATEMENTS:
            await session.execute(text(statement))

        for statement in CREATE_INDEX_STATEMENTS:
            await session.execute(text(statement))

        for table in CREATED_TABLES:
            report.rows[table] = int(
                (await session.execute(text(f"SELECT count(*) FROM {table}"))).scalar()
                or 0
            )

        await session.commit()

    logger.info("migration_025_completed", **asdict(report))
    return report


def main() -> None:
    report = asyncio.run(apply())
    print(json.dumps(asdict(report), ensure_ascii=False, indent=2))
    print(
        "\n文件级知识点缓存已就绪：file_knowledge_extractions / file_knowledge_points。"
    )


if __name__ == "__main__":
    main()
