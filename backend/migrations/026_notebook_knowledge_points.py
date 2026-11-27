"""026_notebook_knowledge_points：知识点从「文件所有」升到「笔记本所有」（**纯加法**）。

## 一句话

知识点归属从 `files` 换成 `notebooks`，文件降级成证据来源。旧表**这个脚本一张都不删**
（删旧表是 `027_drop_file_knowledge_tables.py`，代码上线并观察一天之后才跑）。

## 做什么

| 步骤 | 对象 | 动作 |
|---|---|---|
| 0 | `file_knowledge_points` / `file_knowledge_extractions` | 导出到 `backend/.backups/026/`（**在任何写操作之前**） |
| 1 | 三张新表 | `CREATE TABLE IF NOT EXISTS`：点 / 证据 / 笔记本级状态 |
| 2 | `quiz_set_knowledge_points.point_id` | `ADD COLUMN IF NOT EXISTS` + 外键（`ON DELETE SET NULL`） |
| 3 | 旧状态表 | 按「文件所属的每本笔记本」展开复制，`chunks_fingerprint` 用当前块**现算回填** |
| 4 | 旧点表 | 点与证据**同事务成对建**；找不回块的整行不建，计数 |
| 5 | `quiz_set_knowledge_points` | 按 `set_id` + 归一化名字回填 `point_id`，匹配不上留 NULL |
| 6 | — | 对账：搬运前行数 / 新点数 / 证据行数 / 跳过行数 |

## 部署顺序（反过来会 500）

```
① 跑本脚本（老代码仍可工作：旧表还在，只是多了新表）
② 上线新代码（读写新表）
③ 观察一天
④ 跑 027 删旧表
```

025 的惯例是「先迁移再起代码」，但那一条成立是因为它是纯加法；**本脚本也刻意不
DROP**，同一个理由：迁移完成到代码上线之间的那段时间里，老代码还在 `SELECT` 旧表。

## 为什么指纹在这里也要算，而且用服务层那个函数

`notebook_knowledge_extractions.chunks_fingerprint` 的读侧语义是「指纹不一致就重提」。
搬家时留 NULL 会让**每一行**在升级后的第一次读写时都重提一遍（一份 57 页课件几十秒）。
所以这里现算回填，而且**调用 `services/file_points_service._chunk_fingerprint`**，
不在这里再写一段 SQL——两侧口径一旦不同，表现是「每读必重提」，而且不报错。

同理，回填 `point_id` 时的名字归一化调 `_point_key`，不在这里手搓一遍。

## 幂等性

- 建表 / 建索引 / 加列全是 `IF NOT EXISTS`，外键用 `pg_constraint` 查一次再建
- 状态复制是 `ON CONFLICT DO NOTHING`，点用 `ON CONFLICT ... DO UPDATE`（别名合并）
- 证据是 `ON CONFLICT DO NOTHING`
- 第二遍跑：状态行与证据行都不新增，点数是同一个数，跳过行数是 0（第一遍已经跳过）

新库（`init_db()` 的 `create_all`）**跳过 3–5 步**：旧表不存在，没什么可搬的；
建表那一步照跑（本来就是 `IF NOT EXISTS`），这样「跑没跑过 026」不影响新库的形状。

用法（先确认备份目录看得见，再执行）：

    cd backend
    .venv\\Scripts\\python.exe migrations/026_notebook_knowledge_points.py
"""

from __future__ import annotations

import asyncio
import json
import sys
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import structlog
from sqlalchemy import text

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from services.file_points_service import (  # noqa: E402
    _chunk_fingerprint,
    _point_key,
)
from storage.database import get_session  # noqa: E402

logger = structlog.get_logger()

POINTS_TABLE = "notebook_knowledge_points"
EVIDENCE_TABLE = "knowledge_point_evidence"
EXTRACTIONS_TABLE = "notebook_knowledge_extractions"
QUIZ_POINTS_TABLE = "quiz_set_knowledge_points"

OLD_POINTS_TABLE = "file_knowledge_points"
OLD_EXTRACTIONS_TABLE = "file_knowledge_extractions"

# 备份目录：`.gitignore` 里有 `backend/.backups/`，导出的 JSON 不入库
BACKUP_DIR = BACKEND_ROOT / ".backups" / "026"

# 与 `storage/models.py` 的三个模型逐列对应。列顺序也照抄，方便肉眼对账。
CREATE_TABLE_STATEMENTS = (
    # --- 点：一本笔记本里一个概念一行 -----------------------------------
    f"""
    CREATE TABLE IF NOT EXISTS {POINTS_TABLE} (
        id            uuid PRIMARY KEY,
        notebook_id   uuid NOT NULL REFERENCES notebooks(id) ON DELETE CASCADE,
        point_key     varchar(200) NOT NULL,
        name          varchar(200) NOT NULL,
        aliases       jsonb NOT NULL DEFAULT '[]'::jsonb,
        created_at    timestamptz NOT NULL,
        CONSTRAINT uq_notebook_knowledge_points_notebook_key
            UNIQUE (notebook_id, point_key)
    )
    """,
    # --- 证据：这个点出现在哪些块里 -------------------------------------
    f"""
    CREATE TABLE IF NOT EXISTS {EVIDENCE_TABLE} (
        id          uuid PRIMARY KEY,
        point_id    uuid NOT NULL
            REFERENCES {POINTS_TABLE}(id) ON DELETE CASCADE,
        chunk_id    uuid NOT NULL REFERENCES chunks(id) ON DELETE CASCADE,
        created_at  timestamptz NOT NULL,
        CONSTRAINT uq_knowledge_point_evidence_point_chunk
            UNIQUE (point_id, chunk_id)
    )
    """,
    # --- 状态：一份资料在一本笔记本里一行 -------------------------------
    f"""
    CREATE TABLE IF NOT EXISTS {EXTRACTIONS_TABLE} (
        notebook_id         uuid NOT NULL
            REFERENCES notebooks(id) ON DELETE CASCADE,
        file_id             uuid NOT NULL REFERENCES files(id) ON DELETE CASCADE,
        status              varchar(16) NOT NULL,
        extracted_at        timestamptz,
        batch_total         smallint NOT NULL DEFAULT 0,
        batch_done          smallint NOT NULL DEFAULT 0,
        truncated           boolean NOT NULL DEFAULT false,
        retry_count         smallint NOT NULL DEFAULT 0,
        chunks_fingerprint  varchar(80),
        error_message       text,
        PRIMARY KEY (notebook_id, file_id)
    )
    """,
)

CREATE_INDEX_STATEMENTS = (
    # 换证据那一步按 chunk_id 删，而外键列不会自动建索引
    f"CREATE INDEX IF NOT EXISTS ix_knowledge_point_evidence_chunk"
    f" ON {EVIDENCE_TABLE} (chunk_id)",
    # 读侧总按「这份文件在这本笔记本里的状态」取；删文件的级联也走它
    f"CREATE INDEX IF NOT EXISTS ix_notebook_knowledge_extractions_file"
    f" ON {EXTRACTIONS_TABLE} (file_id)",
)

CREATED_TABLES = (POINTS_TABLE, EVIDENCE_TABLE, EXTRACTIONS_TABLE)

# 外键名与 `create_all` 给出的 PG 默认名**逐字一致**（`<表>_<列>_fkey`）：
# 走迁移的老库与走 create_all 的新库必须得到同一个约束名，否则
# `DROP CONSTRAINT IF EXISTS <名字>` 这类维护语句在两条路径上行为不同。
POINT_ID_FK = "quiz_set_knowledge_points_point_id_fkey"

ADD_POINT_ID_STATEMENTS = (
    f"ALTER TABLE {QUIZ_POINTS_TABLE} ADD COLUMN IF NOT EXISTS point_id uuid",
    # 外键单独一段 DO：`ADD CONSTRAINT` 没有 `IF NOT EXISTS`
    f"""
    DO $$
    BEGIN
        IF NOT EXISTS (
            SELECT 1 FROM pg_constraint WHERE conname = '{POINT_ID_FK}'
        ) THEN
            ALTER TABLE {QUIZ_POINTS_TABLE}
                ADD CONSTRAINT {POINT_ID_FK}
                FOREIGN KEY (point_id) REFERENCES {POINTS_TABLE}(id)
                ON DELETE SET NULL;
        END IF;
    END $$
    """,
)

# 别名合并：只在「本次进来的写法 ≠ 已存的主名」且「还没记过这个写法」时追加。
#
# `|| EXCLUDED.aliases` 那一版为什么不行：INSERT 侧传的是 `'[]'`，并上永远是原值
# （空操作）；若改成传「本次的 name」，同一写法在两份课件各出现一次（最常见的合并
# 场景）就会把主名记成假别名。
APPEND_ALIAS_SQL = """
    INSERT INTO notebook_knowledge_points AS nkp
        (id, notebook_id, point_key, name, aliases, created_at)
    VALUES
        (:id, :notebook_id, :point_key, :name, '[]'::jsonb, :created_at)
    ON CONFLICT (notebook_id, point_key) DO UPDATE SET
        aliases = CASE
            WHEN nkp.name = EXCLUDED.name THEN nkp.aliases
            WHEN nkp.aliases @> jsonb_build_array(EXCLUDED.name) THEN nkp.aliases
            ELSE nkp.aliases || jsonb_build_array(EXCLUDED.name)
        END
    RETURNING id
"""

# 「找回块」那一句：`(file_id, section_idx, page)` 可能命中多块，取 **MIN(chunk_index)**。
# `IS NOT DISTINCT FROM` 而不是 `=`：无节 PDF 的 `section_idx` 与 DOCX 的 `page_number`
# 都是 NULL，`= NULL` 永远不成立，那样无结构 PDF 的知识点会**全被跳过**。
FIND_CHUNK_SQL = """
    SELECT id
      FROM chunks
     WHERE file_id = :file_id
       AND section_idx IS NOT DISTINCT FROM :section_idx
       AND page_number IS NOT DISTINCT FROM :page
     ORDER BY chunk_index, id
     LIMIT 1
"""

INSERT_EVIDENCE_SQL = f"""
    INSERT INTO {EVIDENCE_TABLE} (id, point_id, chunk_id, created_at)
    VALUES (:id, :point_id, :chunk_id, :created_at)
    ON CONFLICT (point_id, chunk_id) DO NOTHING
"""

COPY_STATE_SQL = f"""
    INSERT INTO {EXTRACTIONS_TABLE}
        (notebook_id, file_id, status, extracted_at, batch_total, batch_done,
         truncated, retry_count, chunks_fingerprint, error_message)
    VALUES
        (:notebook_id, :file_id, :status, :extracted_at, :batch_total, :batch_done,
         :truncated, :retry_count, :fingerprint, :error_message)
    ON CONFLICT (notebook_id, file_id) DO NOTHING
"""


@dataclass
class MigrationReport:
    executed: bool
    # 本次真正建出来的表（已存在的不算），便于重复执行时肉眼确认幂等
    tables: list[str] = field(default_factory=list)
    # 表被加分列了没有（已存在的库上是 false）
    point_id_added: bool = False
    # 备份写到哪（没东西可备份时是空串）
    backup_dir: str = ""
    # 搬了多少行旧状态（× 每本笔记本算一行）
    state_rows_copied: int = 0
    # 对账四项（施工单 §5.1 第 6 条）
    old_point_rows: int = 0
    new_point_rows: int = 0
    evidence_rows: int = 0
    skipped_rows: int = 0
    # 回填了多少行 quiz_set_knowledge_points.point_id
    quiz_points_backfilled: int = 0
    # 没匹配上（留 NULL）的行数
    quiz_points_unmatched: int = 0


async def _table_exists(session, table: str) -> bool:
    return (
        await session.execute(
            text("SELECT to_regclass(:table)"),
            {"table": f"public.{table}"},
        )
    ).scalar() is not None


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


async def _dump_table(session, table: str, path: Path) -> int:
    """整表导出成 JSON（`default=str` 兜住 uuid / datetime）。返回行数。"""
    rows = (
        await session.execute(text(f"SELECT * FROM {table}"))
    ).mappings().all()
    payload = [
        {key: value for key, value in dict(row).items()} for row in rows
    ]
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )
    return len(payload)


async def _backup_old_tables(session) -> str:
    """把两张旧表导出到 `backend/.backups/026/`；两张都不存在时返回空串。

    放在**任何写操作之前**：这次迁移不丢数据，但「回滚回旧代码」的底气只来自这份
    导出，顺序反过来就少了一半（点或状态已被改写）。
    """
    dumps: dict[str, int] = {}
    for table in (OLD_POINTS_TABLE, OLD_EXTRACTIONS_TABLE):
        if not await _table_exists(session, table):
            continue
        dumps[table] = await _dump_table(session, table, BACKUP_DIR / f"{table}.json")
    if not dumps:
        return ""
    logger.info("migration_026_backup_done", **dumps)
    return str(BACKUP_DIR)


def _as_bool(value: object) -> bool:
    return bool(value)


async def _copy_state_rows(session, report: MigrationReport) -> None:
    """旧状态表按「文件所属的每本笔记本」展开复制；指纹用当前块现算。"""
    if not await _table_exists(session, OLD_EXTRACTIONS_TABLE):
        return
    rows = (
        await session.execute(
            text(
                f"SELECT file_id, status, extracted_at, batch_total, batch_done,"
                f"       truncated, retry_count, error_message"
                f"  FROM {OLD_EXTRACTIONS_TABLE}"
            )
        )
    ).mappings().all()
    if not rows:
        return

    owners = await _file_to_notebooks(session)
    for row in rows:
        file_id = row["file_id"]
        fingerprint = await _chunk_fingerprint(session, file_id)
        for notebook_id in owners.get(file_id, ()):
            result = await session.execute(
                text(COPY_STATE_SQL),
                {
                    "notebook_id": notebook_id,
                    "file_id": file_id,
                    "status": row["status"],
                    "extracted_at": row["extracted_at"],
                    "batch_total": int(row["batch_total"] or 0),
                    "batch_done": int(row["batch_done"] or 0),
                    "truncated": _as_bool(row["truncated"]),
                    "retry_count": int(row["retry_count"] or 0),
                    "fingerprint": fingerprint,
                    "error_message": row["error_message"],
                },
            )
            report.state_rows_copied += result.rowcount or 0


async def _file_to_notebooks(session) -> dict[uuid.UUID, list[uuid.UUID]]:
    """`{file_id: [notebook_id, ...]}`：一份文件可以被多本笔记本引用。"""
    if not await _table_exists(session, "notebook_files"):
        return {}
    rows = (
        await session.execute(
            text("SELECT file_id, notebook_id FROM notebook_files")
        )
    ).all()
    owners: dict[uuid.UUID, list[uuid.UUID]] = {}
    for file_id, notebook_id in rows:
        owners.setdefault(file_id, []).append(notebook_id)
    return owners


async def _move_points(session, report: MigrationReport) -> None:
    """旧点表 → 点 + 证据（同事务成对建）。

    「同事务」不是修饰：点没有证据就是孤儿，GC 会在下一次提炼时把它删掉，
    而在那之前它会出现在「这本笔记本有哪些点」的读侧（如果读侧按点表直接列）。
    """
    if not await _table_exists(session, OLD_POINTS_TABLE):
        return
    rows = (
        await session.execute(
            text(
                f"SELECT file_id, point_key, point, section_idx, page"
                f"  FROM {OLD_POINTS_TABLE}"
                f" ORDER BY file_id, order_index, id"
            )
        )
    ).mappings().all()
    report.old_point_rows = len(rows)
    if not rows:
        return

    owners = await _file_to_notebooks(session)
    now = datetime.now(timezone.utc)
    for row in rows:
        file_id = row["file_id"]
        notebooks = owners.get(file_id, ())
        if not notebooks:
            # 文件已经不在任何笔记本里（引用计数归零前留下的行）：没有笔记本可挂
            report.skipped_rows += len(notebooks) or 1
            logger.info(
                "migration_026_skip_no_notebook", file_id=str(file_id)
            )
            continue
        chunk_id = (
            await session.execute(
                text(FIND_CHUNK_SQL),
                {"file_id": file_id, "section_idx": row["section_idx"], "page": row["page"]},
            )
        ).scalar()
        if chunk_id is None:
            # 找不回块 → **整行不建**（施工单 §5.1-3）：点了没有证据，只会变成孤儿
            report.skipped_rows += len(notebooks)
            logger.info(
                "migration_026_skip_no_chunk",
                file_id=str(file_id),
                section_idx=row["section_idx"],
                page=row["page"],
            )
            continue
        # `point_key` 以旧表那一列为准；空值兜底用归一化函数现算（手工插过的行）
        key = row["point_key"] or _point_key(row["point"])
        for notebook_id in notebooks:
            point_id = (
                await session.execute(
                    text(APPEND_ALIAS_SQL),
                    {
                        "id": uuid.uuid4(),
                        "notebook_id": notebook_id,
                        "point_key": key,
                        "name": row["point"],
                        "created_at": now,
                    },
                )
            ).scalar()
            await session.execute(
                text(INSERT_EVIDENCE_SQL),
                {
                    "id": uuid.uuid4(),
                    "point_id": point_id,
                    "chunk_id": chunk_id,
                    "created_at": now,
                },
            )


async def _backfill_quiz_points(session, report: MigrationReport) -> None:
    """`quiz_set_knowledge_points.point_id` 回填：按 `set_id` 所在笔记本 + 归一化名字。

    在 Python 里归一化而不是在 SQL 里：`_point_key` 做的是 NFKC + casefold + 去标点，
    SQL 侧手搓一份必然与它漂移，而漂移的表现是「有些老行永远匹配不上」——静默。
    """
    if not await _table_exists(session, QUIZ_POINTS_TABLE):
        return
    if not await _column_exists(session, QUIZ_POINTS_TABLE, "point_id"):
        return
    index: dict[tuple[uuid.UUID, str], uuid.UUID] = {}
    for point_id, notebook_id, point_key in (
        await session.execute(
            text(
                f"SELECT id, notebook_id, point_key FROM {POINTS_TABLE}"
            )
        )
    ).all():
        index[(notebook_id, point_key)] = point_id
    if not index:
        return

    rows = (
        await session.execute(
            text(
                f"SELECT kp.id, kp.point, qs.notebook_id"
                f"  FROM {QUIZ_POINTS_TABLE} kp"
                f"  JOIN quiz_sets qs ON qs.id = kp.set_id"
                f" WHERE kp.point_id IS NULL"
            )
        )
    ).all()
    for row_id, point, notebook_id in rows:
        point_id = index.get((notebook_id, _point_key(point)))
        if point_id is None:
            report.quiz_points_unmatched += 1
            continue
        await session.execute(
            text(f"UPDATE {QUIZ_POINTS_TABLE} SET point_id = :p WHERE id = :id"),
            {"p": point_id, "id": row_id},
        )
        report.quiz_points_backfilled += 1


async def apply(session_factory=get_session) -> MigrationReport:
    """建表 + 搬家 + 回填；可重复调用。"""
    report = MigrationReport(executed=True)

    async with session_factory() as session:
        if not await _table_exists(session, "files"):
            # 表都没有就别往下走了：报错信息指向该先跑哪个脚本，比 UndefinedTable 好读
            raise RuntimeError("files 不存在：请先跑 001_notebooks.py 与 011 之后的建库")

        # ① 备份必须在任何写操作之前
        if await _table_exists(session, OLD_POINTS_TABLE) or await _table_exists(
            session, OLD_EXTRACTIONS_TABLE
        ):
            BACKUP_DIR.mkdir(parents=True, exist_ok=True)
            report.backup_dir = await _backup_old_tables(session)

        # ② 建三张新表
        for table, statement in zip(CREATED_TABLES, CREATE_TABLE_STATEMENTS):
            if not await _table_exists(session, table):
                report.tables.append(table)
            await session.execute(text(statement))
        for statement in CREATE_INDEX_STATEMENTS:
            await session.execute(text(statement))

        # ③ `quiz_set_knowledge_points.point_id`：先建列再建外键（顺序不能反）
        if await _table_exists(session, QUIZ_POINTS_TABLE):
            if not await _column_exists(session, QUIZ_POINTS_TABLE, "point_id"):
                report.point_id_added = True
            for statement in ADD_POINT_ID_STATEMENTS:
                await session.execute(text(statement))

        # ④ 老库才有的搬运（新库两张旧表都不存在，整段跳过）
        await _copy_state_rows(session, report)
        await _move_points(session, report)
        await _backfill_quiz_points(session, report)

        # ⑤ 对账
        report.new_point_rows = int(
            (await session.execute(text(f"SELECT count(*) FROM {POINTS_TABLE}"))).scalar()
            or 0
        )
        report.evidence_rows = int(
            (
                await session.execute(text(f"SELECT count(*) FROM {EVIDENCE_TABLE}"))
            ).scalar()
            or 0
        )

        await session.commit()

    logger.info("migration_026_completed", **asdict(report))
    return report


def main() -> None:
    report = asyncio.run(apply())
    print(json.dumps(asdict(report), ensure_ascii=False, indent=2))
    print(
        "\n对账（施工单 §5.1-6）：\n"
        f"  搬运前旧点表行数   {report.old_point_rows}\n"
        f"  新点数            {report.new_point_rows}\n"
        f"  证据行数          {report.evidence_rows}\n"
        f"  跳过行数          {report.skipped_rows}\n"
        f"  状态行复制        {report.state_rows_copied}\n"
        f"  回填 point_id     {report.quiz_points_backfilled}"
        f"（匹配不上留 NULL：{report.quiz_points_unmatched}）"
    )
    print(
        "\n笔记本级知识点已就绪：notebook_knowledge_points / knowledge_point_evidence /"
        " notebook_knowledge_extractions。旧表**未删**，跑 027 之前请先上线新代码。"
    )


if __name__ == "__main__":
    main()
