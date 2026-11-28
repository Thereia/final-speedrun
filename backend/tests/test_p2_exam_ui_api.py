"""P2 界面数据面（`spec-p2-exam-bank.md` §7）里与**套卡**有关的那半。

文件详情那一行（`examImportText` / `examUnclassifiedText`）在
`frontend/src/tests/exam-import*.test.ts` 与 `test_notebook_detail_reports_exam_import_state`
里；这里钉「老试卷卡的详情仍然打得开」——卡片进度（`exam_split`）在 S5 删掉了
（新卡不是 `past_exam`，老卡冻结，那个数永远无意义），所以它现在断言**没有**这个字段。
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
async def test_past_exam_card_detail_is_readable_without_split_progress():
    """老试卷卡（`source='past_exam'`，实测 2 张）的详情：200、题目齐、没有 exam_split。

    卡不经过服务层建（那条路已经 400），直接插行——它就是库里那两张卡的样子。
    """
    from services.quiz_set_service import QuizSetService

    user = unique_user("t_p2_ui2")
    async with make_db() as db:
        try:
            notebook_id = await _notebook(db, user)
            exam_file = await seed_exam_file(
                db, user_id=user, notebook_id=notebook_id, pages=4
            )
            await seed_exam_page_chunks(db, file_id=exam_file, pages=4)
            set_id = uuid.uuid4()
            async with db() as session:
                await session.execute(
                    text(
                        """
                        INSERT INTO quiz_sets
                            (id, notebook_id, user_id, title, source, difficulty,
                             requested_count, generated_count, failed_count, status,
                             origin, auto_retries_used, created_at, completed_at,
                             source_file_ids)
                        VALUES (:id, :n, :u, '试卷自测 · 11-20 10:00', 'past_exam',
                                NULL, 1, 1, 0, 'completed', 'generated', 0,
                                now() AT TIME ZONE 'UTC',
                                now() AT TIME ZONE 'UTC',
                                CAST(:files AS jsonb))
                        """
                    ),
                    {
                        "id": set_id,
                        "n": uuid.UUID(notebook_id),
                        "u": user,
                        "files": f'["{exam_file}"]',
                    },
                )
                await session.execute(
                    text(
                        """
                        INSERT INTO quizzes
                            (id, set_id, slot, question, correct_answer, options,
                             created_at, updated_at, source_pages, quiz_type)
                        VALUES (:id, :set_id, 0, '老卡上的一道题', '答案', NULL,
                                now() AT TIME ZONE 'UTC',
                                now() AT TIME ZONE 'UTC',
                                CAST('[1]' AS jsonb), 'fill_blank')
                        """
                    ),
                    {"id": uuid.uuid4(), "set_id": set_id},
                )
                await session.commit()

            detail = await QuizSetService(session_factory=db).detail(str(set_id), user)
            assert detail["source"] == "past_exam"
            assert len(detail["quizzes"]) == 1
            assert detail["knowledge_points"] == []
            assert "exam_split" not in detail, "exam_split 已下线，老卡也不该再给"
        finally:
            await cleanup_user(db, user)
