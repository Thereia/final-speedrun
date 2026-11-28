"""P2 c6 验收：两条路撞在一起（`spec-p2-exam-bank.md` §9 #19）。

上传后的后台切题与存量回填（`scripts/backfill_exam_bank.py`，S5 之前是出题兜底切题）
会**同时**切同一份卷：两个执行者都「先删旧题再写」。要钉的两件事：

1. 题集合一致——两次切题之后，`(file_id, number, sub_number)` 每个只有一行
2. 不撞 UNIQUE——两个执行者都不报唯一约束冲突（按文件的 advisory lock 让「删+插」
   不交错）

模型一律打桩：视觉客户端是替身，一条网络请求都不发。
"""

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
    """每页慢一点再回答：让两个执行者真的交错。

    不加这会怎样：两个 `ensure_split` 在第一个 await 点就排好队，第二个等第一个整份
    跑完才开始，竞态窗口根本没打开——用例会绿，但绿的是一件没被测过的事。
    """

    def __init__(self, script=None, *, delay: float = 0.02) -> None:
        super().__init__(script)
        self.delay = delay

    def text_with_finish_reason(self, messages, *, stage=None, **kwargs):
        if stage != "exam_vision_probe":
            time.sleep(self.delay)  # 给另一个执行者插进来的机会
        return super().text_with_finish_reason(messages, stage=stage, **kwargs)


@requires_db
@pytest.mark.asyncio
async def test_background_split_and_quiz_split_do_not_double_write(monkeypatch):
    """#19：后台切 + 另一路同时切同一卷 → 题集合一致、不撞 UNIQUE。"""
    from services.exam_split_service import ExamSplitService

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
            from services.notebook_service import NotebookService

            notebook_id = (
                await NotebookService(session_factory=db).create(
                    user_id=user, title="P2 撞车"
                )
            )["notebook_id"]
            exam_file = await seed_exam_file(
                db, user_id=user, notebook_id=notebook_id, pages=3
            )

            # ① 两条路同时切同一份卷
            background = ExamSplitService(
                session_factory=db, renderer=StubRenderer(3)
            )
            backfill = ExamSplitService(session_factory=db, renderer=StubRenderer(3))

            # 让两个执行者**同时**进到写库那一步：不加这道闸，谁先谁后全看调度，
            # 用例会在「其实没交错」的情况下变绿。闸放在 `_settle` 开头（事务已开，
            # 还没取锁）——那正是「先删后插」的竞态窗口前门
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
