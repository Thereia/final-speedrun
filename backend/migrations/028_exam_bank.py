"""028_exam_bank：试卷变题库（P2）——三张新表 + 证据表扩列 + 两处加列。

## 一句话

试卷不再自己造知识点：切题结果落 `exam_questions`，逐页切题状态与**原始结果**落
`exam_page_extractions`，「这卷在这本笔记本里标过了」落 `exam_classifications`；
知识点的证据从「只能是块」扩成「块**或**题目」。

## 做什么

| 步骤 | 对象 | 动作 |
|---|---|---|
| 0 | `knowledge_point_evidence` | 前置断言：`chunk_id IS NULL` 必须是 0 行 |
| 1 | `exam_questions` | 建表（`(file_id, number, sub_number)` 唯一） |
| 2 | `exam_page_extractions` | 建表（主键 `(file_id, page_number)`，`questions jsonb`） |
| 3 | `exam_classifications` | 建表（主键 `(notebook_id, file_id)`，两个指纹） |
| 4 | `knowledge_point_evidence` | `chunk_id` 放开 NOT NULL + 加 `exam_question_id` + 一条 XOR CHECK + 第二条唯一约束 + 索引 |
| 5 | `files` | 加 `exam_layout` |
| 6 | `quizzes` | 加 `exam_question_id` / `source_question_label` |

## 为什么 `chunk_id` 要先放开 NOT NULL

P1 那一版的 CHECK 只有 `chunk_id` 一个目标；题目证据行没有块（题在页上，不在块里）。
不放开的话第一次写题目证据就是 `23502`，而那条路径在后台跑，用户只看到「题库是空的」。

放开之前必须确认没有脏行：`ALTER COLUMN ... DROP NOT NULL` 本身不校验，但紧接着那条
CHECK 会**全表校验**，违例会报 `23514` 并锁表挡写。所以第 0 步先查一遍，脏行非 0 就
直接 `RuntimeError`，不进入写操作。

## 为什么统用 `DROP CONSTRAINT IF EXISTS` + `ADD`，不照抄 026 的 `to_regclass` 守卫

`to_regclass` 按**表/索引名**查，看不见约束；026 那条外键守卫的 `WHERE conname = '...'`
又没有带 `conrelid`，同名约束在别的表上时它会误判成「已存在」。约束的存在性只有
`pg_constraint` 答得准，而 `DROP CONSTRAINT IF EXISTS` + `ADD` 本来就幂等。

## 幂等性

- 建表 / 建索引 / 加列全是 `IF NOT EXISTS`
- 约束一律先 `DROP ... IF EXISTS` 再 `ADD`（`ADD CONSTRAINT` 没有 `IF NOT EXISTS`）
- 第二遍跑：三张表已存在（`created=[]`），列与约束重建一遍，结果不变

## 回滚（顺序不能换）

```sql
-- ① exam_questions 被 knowledge_point_evidence.exam_question_id 指着，直接 DROP 报 2BP01
DROP TABLE IF EXISTS exam_questions CASCADE;

-- ② CASCADE 带走的是外键，不是列；列要显式删（连带带走 CHECK 与唯一约束）
ALTER TABLE knowledge_point_evidence DROP COLUMN IF EXISTS exam_question_id;

-- ③ 必须排在①之后：还有题目证据行（chunk_id IS NULL）时设 NOT NULL 会 23502
ALTER TABLE knowledge_point_evidence ALTER COLUMN chunk_id SET NOT NULL;

-- ④ 其余
DROP TABLE IF EXISTS exam_classifications;
DROP TABLE IF EXISTS exam_page_extractions;
ALTER TABLE files   DROP COLUMN IF EXISTS exam_layout;
ALTER TABLE quizzes DROP COLUMN IF EXISTS exam_question_id;
ALTER TABLE quizzes DROP COLUMN IF EXISTS source_question_label;
```

用法：

    cd backend
    .venv\\Scripts\\python.exe migrations/028_exam_bank.py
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

QUESTIONS_TABLE = "exam_questions"
PAGES_TABLE = "exam_page_extractions"
CLASSIFICATIONS_TABLE = "exam_classifications"
EVIDENCE_TABLE = "knowledge_point_evidence"

# 约束名与 `create_all` 给出的 PG 默认名**逐字一致**（`<表>_<列>_fkey`）：
# 走迁移的老库与走 create_all 的新库必须得到同一个约束名，否则哪天要
# `DROP CONSTRAINT <名字>` 时两条路径行为不同。
EVIDENCE_QUESTION_FK = "knowledge_point_evidence_exam_question_id_fkey"
EVIDENCE_ONE_TARGET = "ck_knowledge_point_evidence_one_target"
EVIDENCE_POINT_QUESTION = "uq_knowledge_point_evidence_point_question"
QUIZ_QUESTION_FK = "quizzes_exam_question_id_fkey"

CREATE_TABLE_STATEMENTS = (
    # --- 题：一道大题/小问一行 -------------------------------------------
    f"""
    CREATE TABLE IF NOT EXISTS {QUESTIONS_TABLE} (
        id          uuid PRIMARY KEY,
        file_id     uuid NOT NULL REFERENCES files(id) ON DELETE CASCADE,
        number      smallint NOT NULL,
        label       varchar(20) NOT NULL,
        sub_number  smallint NOT NULL,
        stem        text NOT NULL,
        answer      text,
        page_from   smallint NOT NULL,
        page_to     smallint NOT NULL,
        created_at  timestamptz NOT NULL,
        CONSTRAINT uq_exam_questions_file_number_sub
            UNIQUE (file_id, number, sub_number)
    )
    """,
    # --- 逐页切题状态 + 原始结果 ----------------------------------------
    # `questions` 是必须的：只存状态不存结果，「续跑」是假的——被杀后重启只补未完成
    # 的页，已完成页的题只存在死掉的进程内存里，最终题库是半卷且布局写 by_question。
    f"""
    CREATE TABLE IF NOT EXISTS {PAGES_TABLE} (
        file_id       uuid NOT NULL REFERENCES files(id) ON DELETE CASCADE,
        page_number   smallint NOT NULL,
        status        varchar(16) NOT NULL,
        page_role     varchar(16),
        questions     jsonb,
        retry_count   smallint NOT NULL DEFAULT 0,
        extracted_at  timestamptz,
        error_message text,
        PRIMARY KEY (file_id, page_number)
    )
    """,
    # --- 「这卷在这本笔记本里标过了」 ------------------------------------
    # 两个指纹：点集变了要重标，**题集变了也要重标**（重切删旧题会级联删掉映射行，
    # 但令牌行还在；只看点集的话重切一次就把这份卷的题库静默打死）。
    f"""
    CREATE TABLE IF NOT EXISTS {CLASSIFICATIONS_TABLE} (
        notebook_id           uuid NOT NULL
            REFERENCES notebooks(id) ON DELETE CASCADE,
        file_id               uuid NOT NULL REFERENCES files(id) ON DELETE CASCADE,
        points_fingerprint    varchar(80) NOT NULL,
        questions_fingerprint varchar(80) NOT NULL,
        classified_at         timestamptz NOT NULL,
        classified_count      smallint NOT NULL,
        unclassified_count    smallint NOT NULL,
        PRIMARY KEY (notebook_id, file_id)
    )
    """,
)

CREATE_INDEX_STATEMENTS = (
    # 按卷取题：外键列不会自动建索引，缺了它每次切题/出题都是全表扫
    f"CREATE INDEX IF NOT EXISTS ix_exam_questions_file"
    f" ON {QUESTIONS_TABLE} (file_id)",
    # 分类按「哪道题挂过哪个点」反查
    f"CREATE INDEX IF NOT EXISTS ix_knowledge_point_evidence_question"
    f" ON {EVIDENCE_TABLE} (exam_question_id)",
)

ADD_COLUMN_STATEMENTS = (
    f"ALTER TABLE {EVIDENCE_TABLE}"
    f" ADD COLUMN IF NOT EXISTS exam_question_id uuid",
    "ALTER TABLE files ADD COLUMN IF NOT EXISTS exam_layout varchar(16)",
    "ALTER TABLE quizzes ADD COLUMN IF NOT EXISTS exam_question_id uuid",
    "ALTER TABLE quizzes ADD COLUMN IF NOT EXISTS source_question_label varchar(20)",
)

# 放开 `chunk_id` 的 NOT NULL：题目证据行没有块可指
DROP_EVIDENCE_NOT_NULL = (
    f"ALTER TABLE {EVIDENCE_TABLE} ALTER COLUMN chunk_id DROP NOT NULL"
)

# 一条 XOR：**正好一个**目标（块或题目）。两列都空的行谁也解释不了「这个点从哪来」，
# 两列都有值则是两个来源被合成一行，删任何一个目标都会连带删掉另一个的证据。
CONSTRAINT_STATEMENTS = (
    f"ALTER TABLE {EVIDENCE_TABLE}"
    f" DROP CONSTRAINT IF EXISTS {EVIDENCE_QUESTION_FK}",
    f"""
    ALTER TABLE {EVIDENCE_TABLE}
      ADD CONSTRAINT {EVIDENCE_QUESTION_FK}
      FOREIGN KEY (exam_question_id) REFERENCES {QUESTIONS_TABLE}(id)
      ON DELETE CASCADE
    """,
    f"ALTER TABLE {EVIDENCE_TABLE} DROP CONSTRAINT IF EXISTS {EVIDENCE_ONE_TARGET}",
    f"""
    ALTER TABLE {EVIDENCE_TABLE}
      ADD CONSTRAINT {EVIDENCE_ONE_TARGET}
      CHECK ((chunk_id IS NOT NULL) <> (exam_question_id IS NOT NULL))
    """,
    f"ALTER TABLE {EVIDENCE_TABLE}"
    f" DROP CONSTRAINT IF EXISTS {EVIDENCE_POINT_QUESTION}",
    f"""
    ALTER TABLE {EVIDENCE_TABLE}
      ADD CONSTRAINT {EVIDENCE_POINT_QUESTION}
      UNIQUE (point_id, exam_question_id)
    """,
    f"ALTER TABLE quizzes DROP CONSTRAINT IF EXISTS {QUIZ_QUESTION_FK}",
    f"""
    ALTER TABLE quizzes
      ADD CONSTRAINT {QUIZ_QUESTION_FK}
      FOREIGN KEY (exam_question_id) REFERENCES {QUESTIONS_TABLE}(id)
      ON DELETE SET NULL
    """,
)


@dataclass
class MigrationReport:
    executed: bool
    # 本次真正建出来的表（已存在的不算），便于重复执行时肉眼确认幂等
    tables: list[str] = field(default_factory=list)
    # 前置断言读到的脏行数（必须是 0）
    evidence_without_chunk: int = 0
    # 迁移后三张表的行数：不是「搬了多少」，是「跑完之后库里有什么」
    question_rows: int = 0
    page_rows: int = 0
    classification_rows: int = 0


async def _table_exists(session, table: str) -> bool:
    return (
        await session.execute(
            text("SELECT to_regclass(:table)"), {"table": f"public.{table}"}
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


async def _count(session, table: str) -> int:
    return int(
        (await session.execute(text(f"SELECT count(*) FROM {table}"))).scalar() or 0
    )


async def apply(session_factory=get_session) -> MigrationReport:
    """建表 + 扩列 + 加约束；可重复调用（第二遍什么都不新建）。"""
    report = MigrationReport(executed=True)

    async with session_factory() as session:
        # 0. 前置断言：脏行存在时 CHECK 会 23514 并锁表，先自己说清楚。
        #
        # **只在 `exam_question_id` 还不存在的库上校验**：这条列一旦加上，「`chunk_id`
        # 为空」就是题目证据行的正常形状（题在页上、不在块里），再把它当脏数据会让
        # 重跑本脚本直接失败——而那正是「可重复执行」的反面。
        column_added = await _column_exists(
            session, EVIDENCE_TABLE, "exam_question_id"
        )
        if await _table_exists(session, EVIDENCE_TABLE):
            report.evidence_without_chunk = int(
                (
                    await session.execute(
                        text(
                            f"SELECT count(*) FROM {EVIDENCE_TABLE}"
                            " WHERE chunk_id IS NULL"
                        )
                    )
                ).scalar()
                or 0
            )
            if report.evidence_without_chunk and not column_added:
                raise RuntimeError(
                    "knowledge_point_evidence 里有 "
                    f"{report.evidence_without_chunk} 行 chunk_id 为空："
                    "这条 CHECK 会全表校验，先人工确认这些行的来源再跑本脚本"
                )

        # 1–3. 三张新表。先记下「执行前不存在」的：报告里只列本次真建出来的
        existing_before = {
            table
            for table in (QUESTIONS_TABLE, PAGES_TABLE, CLASSIFICATIONS_TABLE)
            if await _table_exists(session, table)
        }
        for statement in CREATE_TABLE_STATEMENTS:
            await session.execute(text(statement))
        report.tables = [
            table
            for table in (QUESTIONS_TABLE, PAGES_TABLE, CLASSIFICATIONS_TABLE)
            if table not in existing_before
        ]

        # 4. 证据表：放开 NOT NULL → 加列 → 约束
        if await _column_exists(session, EVIDENCE_TABLE, "chunk_id"):
            await session.execute(text(DROP_EVIDENCE_NOT_NULL))
        for statement in ADD_COLUMN_STATEMENTS:
            await session.execute(text(statement))
        for statement in CONSTRAINT_STATEMENTS:
            await session.execute(text(statement))

        # 5. 索引
        for statement in CREATE_INDEX_STATEMENTS:
            await session.execute(text(statement))

        await session.commit()

        report.question_rows = await _count(session, QUESTIONS_TABLE)
        report.page_rows = await _count(session, PAGES_TABLE)
        report.classification_rows = await _count(session, CLASSIFICATIONS_TABLE)

    logger.info("migration_028_completed", **asdict(report))
    return report


def main() -> None:
    report = asyncio.run(apply())
    print(json.dumps(asdict(report), ensure_ascii=False, indent=2))
    print(
        "\n迁移 028 完成：exam_questions / exam_page_extractions / "
        "exam_classifications 就位，knowledge_point_evidence 可挂题目证据。"
    )


if __name__ == "__main__":
    main()
