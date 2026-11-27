"""P2 c5 验收：界面的三个数据面（`spec-p2-exam-bank.md` §7）。

前端那三条（文件详情一行 / 卡片进度 / 引用）在 `frontend/src/tests/exam-import*.test.ts`；
这里钉**后端给不给那几个数**——界面拿不到数就必然编一个。

======  ==========================================================================
§7      笔记本详情：文件带上 `exam_layout` / 题数 / 页数 / 分类计数
§7      出题卡片：`exam_split = {done, total}`（还在切题时才有）
§7      题目：`source_question_label` / `source_pages`（三级回退的前两级）
======  ==========================================================================
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text

from exam_test_utils import (
    classify,
    seed_exam_file,
    seed_exam_page_chunks,
    seed_exam_questions,
    seed_material_point,
)
from notebook_test_utils import cleanup_user, make_db, requires_db, unique_user

pytestmark = pytest.mark.integration


async def _notebook(db, user: str) -> str:
    from services.notebook_service import NotebookService

    return (
        await NotebookService(session_factory=db).create(user_id=user, title="P2 界面")
    )["notebook_id"]


@requires_db
@pytest.mark.asyncio
async def test_notebook_detail_reports_exam_import_state():
    """笔记本详情里的试卷行带着「按题导入 12 题」需要的全部数字。"""
    from services.notebook_service import NotebookService

    user = unique_user("t_p2_ui1")
    async with make_db() as db:
        try:
            notebook_id = await _notebook(db, user)
            point = await seed_material_point(
                db, user_id=user, notebook_id=notebook_id
            )
            exam_file = await seed_exam_file(
                db, user_id=user, notebook_id=notebook_id, pages=3
            )
            await seed_exam_page_chunks(db, file_id=exam_file, pages=3)
            question_ids = await seed_exam_questions(
                db, file_id=exam_file, questions=[(1, 1), (1, 2), (2, 1)]
            )
            await classify(
                db, point_id=point["point_id"], question_ids=question_ids[:2]
            )
            async with db() as session:
                await session.execute(
                    text(
                        """
                        INSERT INTO exam_classifications
                            (notebook_id, file_id, points_fingerprint,
                             questions_fingerprint, classified_at,
                             classified_count, unclassified_count)
                        VALUES (:n, :f, 'p', 'q', now() AT TIME ZONE 'UTC', 2, 1)
                        ON CONFLICT (notebook_id, file_id) DO UPDATE SET
                            classified_count = 2, unclassified_count = 1
                        """
                    ),
                    {
                        "n": uuid.UUID(notebook_id),
                        "f": uuid.UUID(exam_file),
                    },
                )
                await session.commit()

            detail = await NotebookService(session_factory=db).get(notebook_id, user)
            row = next(
                item for item in detail["files"] if item["file_id"] == exam_file
            )
            assert row["exam_layout"] == "by_question"
            assert row["exam_question_count"] == 3
            assert row["exam_page_count"] == 3
            assert row["exam_classified_count"] == 2
            assert row["exam_unclassified_count"] == 1
        finally:
            await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_quiz_set_reports_split_progress_while_pending():
    """卡片上的「正在整理试卷（2/4）」：还没切完的卷才有这个数。"""
    from services.quiz_set_service import QuizSetService

    user = unique_user("t_p2_ui2")
    async with make_db() as db:
        try:
            notebook_id = await _notebook(db, user)
            exam_file = await seed_exam_file(
                db, user_id=user, notebook_id=notebook_id, pages=4
            )
            await seed_exam_page_chunks(db, file_id=exam_file, pages=4)
            # 已读完两页（ok / empty 都算读完）
            async with db() as session:
                for page, status in ((1, "ok"), (2, "empty")):
                    await session.execute(
                        text(
                            """
                            INSERT INTO exam_page_extractions
                                (file_id, page_number, status, page_role, questions,
                                 retry_count, extracted_at)
                            VALUES (:f, :page, :status, NULL, '[]'::jsonb, 0,
                                    now() AT TIME ZONE 'UTC')
                            """
                        ),
                        {"f": uuid.UUID(exam_file), "page": page, "status": status},
                    )
                await session.commit()

            created = await QuizSetService(session_factory=db).create(
                notebook_id=notebook_id,
                user_id=user,
                requested_count=2,
                source="past_exam",
                file_ids=[exam_file],
            )
            detail = await QuizSetService(session_factory=db).detail(
                created["id"], user
            )
            assert detail["exam_split"] == {"done": 2, "total": 4}

            # 切完了（layout 写了）就不再显示进度
            async with db() as session:
                await session.execute(
                    text("UPDATE files SET exam_layout = 'by_page' WHERE id = :f"),
                    {"f": uuid.UUID(exam_file)},
                )
                await session.commit()
            detail = await QuizSetService(session_factory=db).detail(
                created["id"], user
            )
            assert detail["exam_split"] is None
        finally:
            await cleanup_user(db, user)
