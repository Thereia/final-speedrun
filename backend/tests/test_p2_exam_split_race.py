
from __future__ import annotations

import asyncio
import time
import uuid

import pytest

from exam_test_utils import (
    ScriptedVision,
    StubRenderer,
    install_vision,
    questions_only,
    seed_exam_file,
    vision_settings,
)
from notebook_test_utils import (
    cleanup_user,
    fetch_all,
    fetch_scalar,
    make_db,
    requires_db,
    unique_user,
)

pytestmark = pytest.mark.integration


class _SlowVision(ScriptedVision):

    def __init__(self, script=None, *, delay: float = 0.02) -> None:
        super().__init__(script)
        self.delay = delay

    def text_with_finish_reason(self, messages, *, stage=None, **kwargs):
        if stage != "exam_vision_probe":
            time.sleep(self.delay)
        return super().text_with_finish_reason(messages, stage=stage, **kwargs)


@requires_db
@pytest.mark.asyncio
async def test_background_split_and_quiz_split_do_not_double_write(monkeypatch):
    """#19：后台切 + 另一路同时切同一卷 → 题集合一致、不撞 UNIQUE。"""
    from modules.exam.split import ExamSplitService

    user = unique_user("t_p2_c19")
    async with make_db() as db:
        try:
            vision_settings(monkeypatch)
            install_vision(
                monkeypatch,
                _SlowVision(
                    {1: questions_only(1), 2: questions_only(2), 3: questions_only(3)}
                ),
            )
            from modules.notebook.service import NotebookService

            notebook_id = (
                await NotebookService(session_factory=db).create(
                    user_id=user, title="P2 撞车"
                )
            )["notebook_id"]
            exam_file = await seed_exam_file(
                db, user_id=user, notebook_id=notebook_id, pages=3
            )

            background = ExamSplitService(
                session_factory=db, renderer=StubRenderer(3)
            )
            backfill = ExamSplitService(session_factory=db, renderer=StubRenderer(3))

            barrier = asyncio.Barrier(2)
            original = ExamSplitService._settle

            async def _synced(self, session, file_id, rows, layout):
                await barrier.wait()
                return await original(self, session, file_id, rows, layout)

            monkeypatch.setattr(ExamSplitService, "_settle", _synced)

            await asyncio.gather(
                background.ensure_split(file_id=exam_file),
                backfill.ensure_split(file_id=exam_file),
            )

            rows = await fetch_all(
                db,
                """
                SELECT number, sub_number, count(*) AS rows
                  FROM exam_questions WHERE file_id = :f
                 GROUP BY number, sub_number ORDER BY number, sub_number
                """,
                {"f": uuid.UUID(exam_file)},
            )
            assert rows, "两条路都没切出题"
            assert all(row["rows"] == 1 for row in rows), [
                dict(row) for row in rows
            ]
            layout = await fetch_scalar(
                db, "SELECT exam_layout FROM files WHERE id = :f", {"f": uuid.UUID(exam_file)}
            )
            assert layout == "by_question"

        finally:
            await cleanup_user(db, user)
