"""016_quiz_sets：把「一次出题」变成一张试题集卡，题目合并成一张 quizzes。

## 做什么（纯加法）

1. 建 `quiz_sets`：一次出题 = 一行，卡片文案、进度、状态都在这一行上
2. 建 `quizzes`：`material_quiz` + `past_exam_quiz` 合并后的唯一题目表，`set_id` 必填
3. 把两张旧表的行搬进 `quizzes`，按来源表分别挂到一本「迁移归档」试题集上
4. `user_quiz_history` 加 `quiz_id` / `set_id`，按旧的两个 FK 回填
5. 旧表（`material_quiz` / `past_exam_quiz` / `quiz_generation_job`）与两个旧 FK 列
   全部保留，一行不删。删表是 017 的事，且要等新结构跑稳。

## 为什么归档集是「每本笔记本、每个来源」一行而不是全局一行

`source` 在规格里收敛到试题集上（§2.2），题目表自己没有 source 列。旧数据里同一本
笔记本既有课件题也有试卷题，一张集装不下两种来源，所以按 (笔记本, 来源) 分。
`material_quiz.exam_name` 不搬：规格 §2.2 已经把它收敛成试题集上的 `source` + `title`。

## 为什么归档集的 difficulty 是 NULL

`difficulty` 是「这次出题的目标难度」（§2.1）。旧表里的题没有统一目标难度，随便挑一个
填进去等于编造；NULL 表示「这套是档案，难度看各题」。新建的集由接口校验必填。

## 为什么要换掉 user_quiz_history 的 CHECK

旧约束 `quiz_id_exactly_one` 要求两个旧 FK 恰好一个非空，新代码写历史时两个都为空、
只写 `quiz_id`，会被它直接拒掉。换成「三者至少有一个」：既能放行新行，也保留
「旧行里两个 FK 同时非空必须被拒」这条原意。

## 为什么加 heartbeat_at

规格 §3 的租约判定要用心跳（「租约 10 分钟内没有心跳 → interrupted」），§2.1 的字段表
漏列了这一列，但没有它就无法区分「还在跑的长任务」和「进程被杀留下的死行」。

## 幂等性

建表/建索引一律 IF NOT EXISTS；归档集 id 由 (笔记本, 来源) 经 uuid5 推导，搬题与回填
都带 ON CONFLICT / IS NULL 守卫；约束先 DROP IF EXISTS 再 ADD。重复执行不新增任何行。

用法（先备份，再执行）：

    cd backend
    .venv\\Scripts\\python.exe migrations/016_quiz_sets.py
"""

from __future__ import annotations

import asyncio
import json
import sys
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path

import structlog
from sqlalchemy import text

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from storage.database import get_session  # noqa: E402

logger = structlog.get_logger()

# 归档集 id 的命名空间：固定常量，换掉它等于换一套 id，重复执行会再造一份归档。
# 这是 uuid5 的标准用法（RFC 4122 的 name-based UUID）。
ARCHIVE_NAMESPACE = uuid.UUID("6f1a9b52-5d4c-4e1e-9a8b-0f2f4b3c7d10")

ARCHIVE_TITLE = "迁移归档 · 旧题目"

CREATE_STATEMENTS = (
    (
        "quiz_sets",
        """
        CREATE TABLE IF NOT EXISTS quiz_sets (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            notebook_id uuid NOT NULL
                REFERENCES notebooks(id) ON DELETE CASCADE,
            user_id varchar(255) NOT NULL,
            title varchar(200) NOT NULL,
            source varchar(20) NOT NULL
                CHECK (source IN ('material', 'past_exam')),
            difficulty varchar(10)
                CHECK (difficulty IN ('easy', 'medium', 'hard')),
            requested_count integer NOT NULL,
            generated_count integer NOT NULL DEFAULT 0,
            failed_count integer NOT NULL DEFAULT 0,
            status varchar(20) NOT NULL
                CHECK (status IN ('pending', 'running', 'completed',
                                  'partial', 'failed', 'interrupted')),
            origin varchar(20) NOT NULL DEFAULT 'generated'
                CHECK (origin IN ('generated', 'cloned')),
            error_message text,
            auto_retries_used integer NOT NULL DEFAULT 0,
            created_at timestamptz NOT NULL DEFAULT now(),
            started_at timestamptz,
            completed_at timestamptz,
            heartbeat_at timestamptz
        )
        """,
    ),
    (
        "quizzes",
        """
        CREATE TABLE IF NOT EXISTS quizzes (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            set_id uuid NOT NULL REFERENCES quiz_sets(id) ON DELETE CASCADE,
            question text NOT NULL,
            correct_answer text NOT NULL,
            options jsonb,
            difficulty varchar(10)
                CHECK (difficulty IN ('easy', 'medium', 'hard')),
            source_chunk_ids jsonb,
            source_pages jsonb,
            created_at timestamptz NOT NULL DEFAULT now(),
            updated_at timestamptz NOT NULL DEFAULT now()
        )
        """,
    ),
)

INDEX_STATEMENTS = (
    "CREATE INDEX IF NOT EXISTS idx_quiz_sets_notebook ON quiz_sets(notebook_id)",
    "CREATE INDEX IF NOT EXISTS idx_quiz_sets_user ON quiz_sets(user_id)",
    # worker 轮询「待跑」与启动扫描「超租约的 running」都按 status 起手
    "CREATE INDEX IF NOT EXISTS idx_quiz_sets_status ON quiz_sets(status)",
    "CREATE INDEX IF NOT EXISTS idx_quizzes_set ON quizzes(set_id)",
    "CREATE INDEX IF NOT EXISTS idx_quizzes_difficulty ON quizzes(difficulty)",
    "CREATE INDEX IF NOT EXISTS idx_user_quiz_history_quiz ON user_quiz_history(quiz_id)",
    "CREATE INDEX IF NOT EXISTS idx_user_quiz_history_set ON user_quiz_history(set_id)",
    # 旧唯一约束 (user_id, material_quiz_id, past_exam_quiz_id, attempt_number) 对新行
    # 无效：两个旧 FK 都是 NULL 时 PG 认为互不相等，约束形同虚设。新行按 quiz_id 再钉一次。
    """
    CREATE UNIQUE INDEX IF NOT EXISTS uq_user_quiz_history_quiz_attempt
    ON user_quiz_history(user_id, quiz_id, attempt_number)
    WHERE quiz_id IS NOT NULL
    """,
)

ALTER_STATEMENTS = (
    """
    ALTER TABLE user_quiz_history
    ADD COLUMN IF NOT EXISTS quiz_id uuid REFERENCES quizzes(id) ON DELETE CASCADE
    """,
    """
    ALTER TABLE user_quiz_history
    ADD COLUMN IF NOT EXISTS set_id uuid REFERENCES quiz_sets(id) ON DELETE CASCADE
    """,
    # 旧约束要换掉：新行只写 quiz_id，两个旧 FK 都为 NULL，会被它拒掉
    "ALTER TABLE user_quiz_history DROP CONSTRAINT IF EXISTS quiz_id_exactly_one",
    "ALTER TABLE user_quiz_history DROP CONSTRAINT IF EXISTS user_quiz_history_has_quiz",
    """
    ALTER TABLE user_quiz_history ADD CONSTRAINT user_quiz_history_has_quiz CHECK (
        quiz_id IS NOT NULL
        OR (material_quiz_id IS NOT NULL AND past_exam_quiz_id IS NULL)
        OR (material_quiz_id IS NULL AND past_exam_quiz_id IS NOT NULL)
    )
    """,
)

# 每本笔记本、每个来源各一行归档集；两张旧表的字段差异只有 exam_name，不参与搬运
LEGACY_SOURCES = ("material_quiz", "past_exam_quiz")

SOURCE_BY_TABLE = {"material_quiz": "material", "past_exam_quiz": "past_exam"}


@dataclass
class MigrationReport:
    executed: bool
    created: list[str] = field(default_factory=list)
    # 处理了几本归档集（每本笔记本、每个来源各一份）
    archive_sets: int = 0
    # 有多少题行指向了归档集（重复执行时会再次全部命中，数据不变）
    quizzes_linked: int = 0
    history_linked: int = 0


def _archive_set_id(notebook_id, source: str) -> uuid.UUID:
    """归档集 id 由 (笔记本, 来源) 推导：重复执行拿到同一个 id，不会造第二份归档。"""
    return uuid.uuid5(ARCHIVE_NAMESPACE, f"archive:{notebook_id}:{source}")


async def _archive_legacy_quizzes(session) -> tuple[int, int]:
    """把两张旧表的行搬进 quizzes，并各挂到一本归档集上。

    按 (笔记本, 来源表) 分组：source 住在套卡上，所以一本笔记本的课件题与试卷题
    必须分两张集。user_id 取组内最小值，只用于归属展示（套卡的归属本来就由
    notebook_id 决定；同一本笔记本出现两个 user_id 是脏数据，不该因此多造一套）。

    **030 之后这一支还要给 `quiz_type` 一个值**：那列 NOT NULL 且没有默认值，搬家
    不带它就会被库拒掉，而 016 必须保持「可重复执行」（test_migration_016 每次都
    重跑它）。判据与 030 的回填同一条——只看 `options` 有没有，不看 slot 轮转——
    并且**先问列在不在**：在一个还没跑 030 的旧库上，这一列不存在，语句不能提它。
    """
    has_quiz_type = (
        await session.execute(
            text(
                "SELECT 1 FROM information_schema.columns"
                " WHERE table_name = 'quizzes' AND column_name = 'quiz_type'"
            )
        )
    ).scalar() is not None

    type_column = ", quiz_type" if has_quiz_type else ""
    type_value = (
        ",\n                           CASE"
        " WHEN options IS NOT NULL AND jsonb_array_length(options) > 0"
        " THEN 'single_choice' ELSE 'fill_blank' END"
        if has_quiz_type
        else ""
    )

    sets_touched = 0
    linked = 0

    for table in LEGACY_SOURCES:
        source = SOURCE_BY_TABLE[table]
        groups = (
            await session.execute(
                text(
                    f"""
                    SELECT notebook_id, MIN(user_id) AS user_id, COUNT(*) AS n,
                           MIN(created_at) AS first_at, MAX(created_at) AS last_at
                    FROM {table}
                    GROUP BY notebook_id
                    """
                )
            )
        ).mappings().all()

        for group in groups:
            set_id = _archive_set_id(group["notebook_id"], source)
            # 计数口径：档案里的题全部是「已生成」，没有失败。
            # DO UPDATE 让重复执行（含早先跑错一次的库）收敛到正确计数。
            await session.execute(
                text(
                    """
                    INSERT INTO quiz_sets (
                        id, notebook_id, user_id, title, source, difficulty,
                        requested_count, generated_count, failed_count,
                        status, origin, created_at, completed_at
                    )
                    VALUES (
                        :id, :nb, :uid, :title, :source, NULL,
                        :n, :n, 0, 'completed', 'generated', :created_at, :completed_at
                    )
                    ON CONFLICT (id) DO UPDATE SET
                        user_id = EXCLUDED.user_id,
                        requested_count = EXCLUDED.requested_count,
                        generated_count = EXCLUDED.generated_count
                    """
                ),
                {
                    "id": set_id,
                    "nb": group["notebook_id"],
                    "uid": group["user_id"],
                    "title": ARCHIVE_TITLE,
                    "source": source,
                    "n": group["n"],
                    "created_at": group["first_at"],
                    "completed_at": group["last_at"],
                },
            )
            sets_touched += 1

            # 题 id 原样搬：uuid 全局唯一，重复执行靠主键收敛。
            # WHERE notebook_id 不能省：不带就是每组建一份全表，结果 14 道题全挤进
            # 第一本归档集（实测踩过）。ON CONFLICT DO UPDATE 顺带把早先跑错的
            # set_id 改正过来，所以这支迁移既能重复执行，也能修自己的历史。
            result = await session.execute(
                text(
                    f"""
                    INSERT INTO quizzes (
                        id, set_id, question, correct_answer, options, difficulty,
                        source_chunk_ids, source_pages, created_at, updated_at{type_column}
                    )
                    SELECT id, :set_id, question, correct_answer, options, difficulty,
                           source_chunk_ids, source_pages, created_at, updated_at{type_value}
                    FROM {table}
                    WHERE notebook_id = :nb
                    ON CONFLICT (id) DO UPDATE SET set_id = EXCLUDED.set_id
                    """
                ),
                {"set_id": set_id, "nb": group["notebook_id"]},
            )
            linked += result.rowcount or 0

    return sets_touched, linked


async def _link_history(session) -> int:
    """按旧的两个 FK 回填 quiz_id / set_id，并把不一致的行改正。

    条件写成「不一致就改」而不是「只碰 quiz_id 为空的行」：早先跑错一次的库里，
    历史行已经挂上了 quiz_id 但 set_id 指向错的归档集，只认 NULL 就永远修不回来。
    已挂的行以 quiz_id 为准（COALESCE 的第一项），所以不会把新行改回旧表口径。
    """
    result = await session.execute(
        text(
            """
            UPDATE user_quiz_history AS h
            SET quiz_id = q.id, set_id = q.set_id
            FROM quizzes AS q
            WHERE q.id = COALESCE(h.quiz_id, h.material_quiz_id, h.past_exam_quiz_id)
              AND (h.quiz_id IS DISTINCT FROM q.id
                   OR h.set_id IS DISTINCT FROM q.set_id)
            """
        )
    )
    return result.rowcount or 0


async def apply(session_factory=get_session) -> MigrationReport:
    """建表、搬家、回填；可重复调用。"""
    report = MigrationReport(executed=True)

    async with session_factory() as session:
        for table, statement in CREATE_STATEMENTS:
            existed = (
                await session.execute(
                    text("SELECT to_regclass(:name)"), {"name": table}
                )
            ).scalar()
            await session.execute(text(statement))
            if existed is None:
                report.created.append(table)

        for statement in ALTER_STATEMENTS:
            await session.execute(text(statement))

        for statement in INDEX_STATEMENTS:
            await session.execute(text(statement))

        report.archive_sets, report.quizzes_linked = await _archive_legacy_quizzes(
            session
        )
        report.history_linked = await _link_history(session)

        await session.commit()

    logger.info("migration_016_completed", **asdict(report))
    return report


def main() -> None:
    report = asyncio.run(apply())
    print(json.dumps(asdict(report), ensure_ascii=False, indent=2))
    print(
        "\n试题集表已就绪：quiz_sets / quizzes 建好，旧题目已归档，"
        "做题历史已挂上 quiz_id 与 set_id（旧表与旧列未动）。"
    )


if __name__ == "__main__":
    main()
