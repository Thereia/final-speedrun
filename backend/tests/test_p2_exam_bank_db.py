"""P2 迁移 028：三张新表 + 证据表扩列 + 两处加列（`docs/archive/spec-p2-exam-bank.md` §3）。

一条用例钉一条验收项：

=====================  ==========================================================
编号                    钉住什么
=====================  ==========================================================
#13                    CHECK 生效：两列都空报错、两列都有值报错
#21                    迁移幂等：连跑两次无报错、第二次不重复建
（§3.7）                `storage/models.py` 与迁移后的库形状一致（新库走 create_all
                       时不能因为 `chunk_id NOT NULL` / 缺 CHECK 而假绿）
（§3.1）                `sub_number` 用 0 不用 NULL：同号重跑撞唯一约束，不出双份题
=====================  ==========================================================

这一单没有搬数据（三张都是新表），所以这里只管**形状**与**幂等**。
"""

from __future__ import annotations

import importlib.util
import sys
import uuid
from pathlib import Path

import pytest
from sqlalchemy import CheckConstraint, UniqueConstraint, text
from sqlalchemy.exc import IntegrityError

from notebook_test_utils import (
    cleanup_user,
    fetch_all,
    make_db,
    requires_db,
    unique_user,
)

pytestmark = pytest.mark.integration

BACKEND_ROOT = Path(__file__).resolve().parents[1]


def _load_migration():
    """按文件路径加载迁移模块（`migrations/` 不是包，不能直接 import）。"""
    name = "migration_028_exam_bank"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(
            name, BACKEND_ROOT / "migrations" / "028_exam_bank.py"
        )
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    return sys.modules[name]


# 迁移与 models.py 必须同形的几张表：多一列少一列、可空性不同，都会让「老库」与
# 「create_all 的新库」走出两种行为，而测试只覆盖其中一种。
TOUCHED_MODELS = (
    "ExamQuestion",
    "ExamPageExtraction",
    "ExamClassification",
    "KnowledgePointEvidence",
    "Quiz",
    "DocumentFile",
)


async def _seed_exam_with_question(db, user: str) -> dict:
    """一本笔记本 + 一份 exam 文件 + 一道题 + 一个笔记本级知识点。"""
    from services.notebook_service import NotebookService

    notebook_id = (
        await NotebookService(session_factory=db).create(user_id=user, title="028")
    )["notebook_id"]
    file_id = uuid.uuid4()
    question_id = uuid.uuid4()
    point_id = uuid.uuid4()
    async with db() as session:
        await session.execute(
            text(
                """
                INSERT INTO files
                    (id, user_id, sha256, original_filename, doc_type, category,
                     file_path, size, created_at)
                VALUES (:id, :user_id, :sha256, '期中.pdf', 'pdf', 'exam',
                        '/tmp/m028.pdf', 1, now() AT TIME ZONE 'UTC')
                """
            ),
            {"id": file_id, "user_id": user, "sha256": uuid.uuid4().hex * 2},
        )
        await session.execute(
            text(
                """
                INSERT INTO exam_questions
                    (id, file_id, number, label, sub_number, stem, answer,
                     page_from, page_to, created_at)
                VALUES (:id, :file_id, 3, '三、', 2, '求最小生成树', NULL, 2, 3,
                        now() AT TIME ZONE 'UTC')
                """
            ),
            {"id": question_id, "file_id": file_id},
        )
        await session.execute(
            text(
                """
                INSERT INTO notebook_knowledge_points
                    (id, notebook_id, point_key, name, aliases, created_at)
                VALUES (:id, :notebook_id, 'kruskal', 'Kruskal 算法',
                        '[]'::jsonb, now() AT TIME ZONE 'UTC')
                """
            ),
            {"id": point_id, "notebook_id": uuid.UUID(notebook_id)},
        )
        await session.commit()
    return {
        "notebook_id": notebook_id,
        "file_id": file_id,
        "question_id": question_id,
        "point_id": point_id,
    }


async def _seed_chunk(db, file_id) -> uuid.UUID:
    chunk_id = uuid.uuid4()
    async with db() as session:
        await session.execute(
            text(
                """
                INSERT INTO chunks (id, file_id, chunk_index, content, created_at)
                VALUES (:id, :file_id, 0, '第 2 页：最小生成树',
                        now() AT TIME ZONE 'UTC')
                """
            ),
            {"id": chunk_id, "file_id": file_id},
        )
        await session.commit()
    return chunk_id


@requires_db
@pytest.mark.asyncio
async def test_migration_028_is_idempotent(monkeypatch):
    """#21：连跑两次都成功，第二次一张表都不建。

    第二次必须**在已经有「题目证据行」的库上**跑通：那类行 `chunk_id` 是空的，而
    「chunk_id 为空即脏数据」这条前置断言只在 028 之前成立。把它写成无条件校验，
    重跑会直接 `RuntimeError`——「可重复执行」当场破。
    """
    migration = _load_migration()
    user = unique_user("t_p2_m21")

    async with make_db() as db:
        try:
            seeded = await _seed_exam_with_question(db, user)
            async with db() as session:
                await session.execute(
                    text(
                        """
                        INSERT INTO knowledge_point_evidence
                            (id, point_id, chunk_id, exam_question_id, created_at)
                        VALUES (:id, :point_id, NULL, :question_id,
                                now() AT TIME ZONE 'UTC')
                        """
                    ),
                    {
                        "id": uuid.uuid4(),
                        "point_id": seeded["point_id"],
                        "question_id": seeded["question_id"],
                    },
                )
                await session.commit()

            await migration.apply(session_factory=db)
            second = await migration.apply(session_factory=db)

            # 028 会把 `quizzes.exam_question_id` / `source_question_label` **加回来**，
            # 而 029（S5）删的正是这两列。这条用例跑完把库还原成迁移后的形状，否则
            # 后面的用例看到的是「028 与 029 之间」的中间态（S5 的验收 #4 就栽在这上面）。
            async with db() as session:
                await session.execute(
                    text(
                        "ALTER TABLE quizzes"
                        " DROP COLUMN IF EXISTS exam_question_id,"
                        " DROP COLUMN IF EXISTS source_question_label"
                    )
                )
                await session.commit()

            assert second.tables == [], f"第二次仍建了表：{second.tables}"
            assert second.evidence_without_chunk >= 1, "题目证据行被当成脏数据了"

            tables = await fetch_all(
                db,
                """
                SELECT table_name FROM information_schema.tables
                 WHERE table_name IN ('exam_questions', 'exam_page_extractions',
                                      'exam_classifications')
                """,
            )
            assert {row["table_name"] for row in tables} == {
                "exam_questions",
                "exam_page_extractions",
                "exam_classifications",
            }

            columns = await fetch_all(
                db,
                """
                SELECT table_name, column_name FROM information_schema.columns
                 WHERE (table_name = 'files' AND column_name = 'exam_layout')
                    OR (table_name = 'knowledge_point_evidence'
                        AND column_name = 'exam_question_id')
                """,
            )
            # `quizzes.exam_question_id` / `source_question_label` 是 028 加的、
            # 029（S5）删掉的：这里只钉还活着的那三项。
            assert {(row["table_name"], row["column_name"]) for row in columns} == {
                ("files", "exam_layout"),
                ("knowledge_point_evidence", "exam_question_id"),
            }
        finally:
            await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_one_target_check_rejects_null_and_double():
    """#13：`knowledge_point_evidence` 的两列必须**正好一个**非空。"""
    user = unique_user("t_p2_m13")
    async with make_db() as db:
        seeded = await _seed_exam_with_question(db, user)

        async def _insert(chunk_id, question_id, point_id) -> None:
            async with db() as session:
                await session.execute(
                    text(
                        """
                        INSERT INTO knowledge_point_evidence
                            (id, point_id, chunk_id, exam_question_id, created_at)
                        VALUES (:id, :point_id, :chunk_id, :question_id,
                                now() AT TIME ZONE 'UTC')
                        """
                    ),
                    {
                        "id": uuid.uuid4(),
                        "point_id": point_id,
                        "chunk_id": chunk_id,
                        "question_id": question_id,
                    },
                )
                await session.commit()

        try:
            # 两列都空：这个点从哪来解释不了
            with pytest.raises(IntegrityError, match="one_target"):
                await _insert(None, None, seeded["point_id"])

            # 两列都有值：两个来源被合成一行，删一个目标会连带删另一个的证据
            chunk_id = await _seed_chunk(db, seeded["file_id"])
            with pytest.raises(IntegrityError, match="one_target"):
                await _insert(chunk_id, seeded["question_id"], seeded["point_id"])

            # 只有题目：合法（这正是 P2 新增的那条路）
            await _insert(None, seeded["question_id"], seeded["point_id"])
            stored = await fetch_all(
                db,
                "SELECT chunk_id, exam_question_id FROM knowledge_point_evidence "
                "WHERE point_id = :point_id",
                {"point_id": seeded["point_id"]},
            )
            assert len(stored) == 1
            assert stored[0]["chunk_id"] is None
            assert stored[0]["exam_question_id"] == seeded["question_id"]
        finally:
            await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_sub_number_zero_prevents_duplicate_questions():
    """§3.1：`sub_number` 用 0 不用 NULL，同号重跑撞唯一约束，不会产生双份题。"""
    user = unique_user("t_p2_sub0")
    async with make_db() as db:
        seeded = await _seed_exam_with_question(db, user)
        try:
            with pytest.raises(IntegrityError, match="uq_exam_questions_file_number_sub"):
                async with db() as session:
                    await session.execute(
                        text(
                            """
                            INSERT INTO exam_questions
                                (id, file_id, number, label, sub_number, stem,
                                 page_from, page_to, created_at)
                            VALUES (:id, :file_id, 3, '三、', 2, '重复题', 1, 1,
                                    now() AT TIME ZONE 'UTC')
                            """
                        ),
                        {"id": uuid.uuid4(), "file_id": seeded["file_id"]},
                    )
                    await session.commit()
        finally:
            await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_models_match_the_migrated_schema():
    """§3.7：`models.py` 必须与迁移后的库同形。

    新库由 `create_all` 建、老库由迁移改，两条路径必须得到同一张表。不同形的两种典型
    假绿：`chunk_id` 还是 NOT NULL（第一次写题目证据就 23502）、没有 CHECK（两列都空
    也能插）。所以这里比的是 ORM 声明与库里实际列的**可空性**，以及那两条约束在不在。
    """
    from storage import models

    async with make_db() as db:
        rows = await fetch_all(
            db,
            """
            SELECT table_name, column_name, is_nullable
              FROM information_schema.columns
             WHERE table_schema = 'public'
            """,
        )
        actual = {
            (row["table_name"], row["column_name"]): row["is_nullable"]
            for row in rows
        }

        problems: list[str] = []
        for name in TOUCHED_MODELS:
            table = getattr(models, name).__table__
            for column in table.columns:
                key = (table.name, column.name)
                if key not in actual:
                    problems.append(f"{table.name}.{column.name} 在库里不存在")
                    continue
                expected = "YES" if column.nullable else "NO"
                if actual[key] != expected:
                    problems.append(
                        f"{table.name}.{column.name} 可空性不一致："
                        f"库={actual[key]} ORM={expected}"
                    )
        assert problems == [], problems

        expected_constraints: set[str] = set()
        for name in TOUCHED_MODELS:
            table = getattr(models, name).__table__
            for constraint in table.constraints:
                if isinstance(constraint, (CheckConstraint, UniqueConstraint)):
                    expected_constraints.add(constraint.name)
        stored = await fetch_all(
            db,
            "SELECT conname FROM pg_constraint WHERE conname = ANY(:names)",
            {"names": sorted(expected_constraints)},
        )
        assert {row["conname"] for row in stored} == expected_constraints, (
            "约束缺失：新库走 create_all 时会少一条 CHECK / 唯一约束"
        )
