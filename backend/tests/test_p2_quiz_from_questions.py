"""P2 c3 验收：出题改造——按文件分两条路径（`spec-p2-exam-bank.md` §6/§9）。

一条用例钉一条验收项：

======  ==========================================================================
#9      出题（有课件）：引用是「第 N 题」，`exam_question_id` 与
        `source_question_label` 均非空，题干来自 `exam_questions`
#10     出题（无课件 / 切不出题）：页路径，与现状一致
#11     规划内不重复：一套题里同一个 `exam_question_id` 不出现两次
#22     不回归：试卷按页出题的行为不变（E1/E2 在 `test_quiz_q1_acceptance.py`；
        这里钉「布局为 NULL 时仍走页路径」这一条新分派的分支）
======  ==========================================================================

模型一律打桩（`ScriptedVision` 只负责「切题」；出题那条模型的替身是 `_Chat`）。
"""

from __future__ import annotations

import json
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
from notebook_test_utils import (
    cleanup_user,
    fetch_all,
    make_db,
    requires_db,
    unique_user,
)

pytestmark = pytest.mark.integration


def _quiz_payload(prompt: str) -> str:
    """出题模型的替身输出：题干里带一个随机尾巴，免得撞上「同套查重」。"""
    return json.dumps(
        {
            "question": f"关于 DFS 与 NFA 的题（{uuid.uuid4().hex[:6]}）：下列说法哪个正确？",
            "correct_answer": "子集构造法可以得到等价 DFA",
            "options": [
                "子集构造法可以得到等价 DFA",
                "NFA 一定比 DFA 慢",
                "DFA 不能转成 NFA",
                "两者不等价",
            ],
            "explanation": "子集构造法是标准做法",
        },
        ensure_ascii=False,
    )


class _Chat:
    """出题用的脚本化客户端：记录 prompt（断言面），按调用次序回一道题。"""

    def __init__(self) -> None:
        self.prompts: list[str] = []

    def text_with_finish_reason(
        self,
        messages,
        *,
        session_id=None,
        temperature=None,
        max_tokens=None,
        deadline_at=None,
        stage=None,
    ):
        real = messages[0]["content"]
        prompt = real if isinstance(real, str) else real[0]["text"]
        if stage == "knowledge_points":
            # 页路径会提炼考点：回一条空清单 → 走「按页证据降级出题」那条
            return json.dumps({"knowledge_points": []}, ensure_ascii=False), "stop"
        self.prompts.append(prompt)
        return _quiz_payload(prompt), "stop"


@pytest.fixture
def chat(monkeypatch):
    """出题模型替身 + 分类器关掉（分类由 `test_p2_exam_classify.py` 覆盖）。

    关掉是刻意的：这套用例钉的是「出题怎么用分类结果」，证据行由用例直接造。不关的话
    真分类器会先跑一遍模型调用，而那是另一条链（也不该在 CI 里发请求）。
    """
    from services import quiz_generation_service as module
    from services.exam_classify_service import ExamClassifyService

    async def _no_classify(self, **_kwargs):
        return {}

    monkeypatch.setattr(ExamClassifyService, "ensure_classified", _no_classify)
    stub = _Chat()
    monkeypatch.setattr(module, "get_chat_client", lambda: stub)
    return stub


async def _notebook(db, user: str) -> str:
    from services.notebook_service import NotebookService

    return (
        await NotebookService(session_factory=db).create(user_id=user, title="P2 出题")
    )["notebook_id"]


async def _run(db, set_id: str) -> None:
    from services.quiz_generation_service import QuizGenerationService
    from services.quiz_set_service import QuizSetService
    from workers.quiz_generation_worker import QuizGenerationWorker

    worker = QuizGenerationWorker(
        session_factory=db,
        sets=QuizSetService(session_factory=db),
        generation=QuizGenerationService(session_factory=db),
    )
    await worker.process_quiz_set(set_id)


async def _create_set(db, *, notebook_id, user, file_ids, count):
    from services.quiz_set_service import QuizSetService

    return await QuizSetService(session_factory=db).create(
        notebook_id=notebook_id,
        user_id=user,
        requested_count=count,
        source="past_exam",
        file_ids=file_ids,
    )


async def _quiz_rows(db, set_id: str):
    return await fetch_all(
        db,
        """
        SELECT slot, question, exam_question_id, source_question_label,
               source_pages, knowledge_point_id, source_file_id
          FROM quizzes WHERE set_id = :set_id ORDER BY slot
        """,
        {"set_id": uuid.UUID(set_id)},
    )


# ==========================================================================
# #9 按题出题（有课件）
# ==========================================================================


@requires_db
@pytest.mark.asyncio
async def test_quiz_comes_from_exam_question(chat):
    """#9：引用是「第 N 题」，两个出处字段非空，题干来自 `exam_questions`。"""
    user = unique_user("t_p2_q9")
    async with make_db() as db:
        try:
            notebook_id = await _notebook(db, user)
            point = await seed_material_point(
                db, user_id=user, notebook_id=notebook_id
            )
            exam_file = await seed_exam_file(
                db, user_id=user, notebook_id=notebook_id, pages=3
            )
            question_ids = await seed_exam_questions(
                db, file_id=exam_file, questions=[(1, 1), (1, 2), (2, 1)]
            )
            await classify(db, point_id=point["point_id"], question_ids=question_ids)

            created = await _create_set(
                db,
                notebook_id=notebook_id,
                user=user,
                file_ids=[exam_file],
                count=2,
            )
            await _run(db, created["id"])

            rows = await _quiz_rows(db, created["id"])
            assert len(rows) == 2, [dict(row) for row in rows]
            assert all(row["exam_question_id"] for row in rows)
            assert all(row["source_question_label"] for row in rows)
            assert all(
                row["source_question_label"].startswith("第 ") for row in rows
            )
            # 引用文案进 prompt：按题出题写「第 N 题」，不再是「第 N 页」
            assert any("试卷第 1 题" in prompt for prompt in chat.prompts), chat.prompts
            assert not any("试卷第 2 页" in prompt for prompt in chat.prompts)
            # 题干来自 exam_questions（切题那一行），不是页原文
            assert any("简述 DFA 与 NFA 的等价性" in prompt for prompt in chat.prompts)
            # 知识点指向套卡表那一行（不是笔记本级那一行）：否则「每点 ≤2 题」数不到
            point_rows = await fetch_all(
                db,
                "SELECT id FROM quiz_set_knowledge_points WHERE set_id = :set_id",
                {"set_id": uuid.UUID(created["id"])},
            )
            assert {str(row["id"]) for row in point_rows} == {
                str(row["knowledge_point_id"]) for row in rows
            }
        finally:
            await cleanup_user(db, user)


# ==========================================================================
# #11 规划内不重复
# ==========================================================================


@requires_db
@pytest.mark.asyncio
async def test_one_question_is_used_at_most_once(chat):
    """#11：一套 3 题里同一个 `exam_question_id` 不出现两次。

    规划一次算完、题行之后才插，所以去重必须是**内存集合**：循环里查
    `NOT EXISTS (SELECT 1 FROM quizzes …)` 永远为真，同一道题会被出两次。

    两个知识点各 2 道题：每点上限 2 题（§8），所以「3 题」只有在规划内去重生效时才
    凑得出来且三道各不相同。
    """
    user = unique_user("t_p2_q11")
    async with make_db() as db:
        try:
            notebook_id = await _notebook(db, user)
            first = await seed_material_point(
                db, user_id=user, notebook_id=notebook_id, point_name="子集构造法"
            )
            second = await seed_material_point(
                db,
                user_id=user,
                notebook_id=notebook_id,
                point_name="正规式与有限自动机",
                heading="第3章 词法分析 > 3.3 正规式",
                section=3,
            )
            exam_file = await seed_exam_file(
                db, user_id=user, notebook_id=notebook_id, pages=2
            )
            question_ids = await seed_exam_questions(
                db,
                file_id=exam_file,
                questions=[(1, 1), (1, 2), (2, 1), (2, 2)],
            )
            await classify(
                db, point_id=first["point_id"], question_ids=question_ids[:2]
            )
            await classify(
                db, point_id=second["point_id"], question_ids=question_ids[2:]
            )

            created = await _create_set(
                db,
                notebook_id=notebook_id,
                user=user,
                file_ids=[exam_file],
                count=3,
            )
            await _run(db, created["id"])

            rows = await _quiz_rows(db, created["id"])
            used = [str(row["exam_question_id"]) for row in rows]
            assert len(used) == 3, [dict(row) for row in rows]
            assert len(set(used)) == len(used), f"同一道题出了两次：{used}"
            assert set(used) <= set(question_ids)
        finally:
            await cleanup_user(db, user)


# ==========================================================================
# #10 / #22 页路径不回归
# ==========================================================================


@requires_db
@pytest.mark.asyncio
async def test_exam_without_questions_still_uses_pages(chat):
    """#10/#22：布局为 NULL（没切过题）→ 页路径，引用仍是页码，出处字段为 NULL。"""
    user = unique_user("t_p2_q10")
    async with make_db() as db:
        try:
            notebook_id = await _notebook(db, user)
            exam_file = await seed_exam_file(
                db, user_id=user, notebook_id=notebook_id, pages=4
            )
            await seed_exam_page_chunks(db, file_id=exam_file, pages=4)

            created = await _create_set(
                db,
                notebook_id=notebook_id,
                user=user,
                file_ids=[exam_file],
                count=2,
            )
            await _run(db, created["id"])

            rows = await _quiz_rows(db, created["id"])
            assert len(rows) == 2, [dict(row) for row in rows]
            assert all(row["exam_question_id"] is None for row in rows)
            assert all(row["source_question_label"] is None for row in rows)
            assert all(row["source_pages"] for row in rows)
            prompts = chat.prompts
            assert prompts, "一次出题调用都没有"
            assert all("数据库系统" not in prompt for prompt in prompts)
            assert any("试卷第" in prompt and "页" in prompt for prompt in prompts)
        finally:
            await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_detail_and_duplicate_carry_the_source_label(chat):
    """详情与重练都带着出处：`_quiz_item` 返回值里有 `source_question_label`，
    重练卡的两列出处一起抄（不抄的话重练卡有题但不显示「第 3 题」）。"""
    from services.quiz_set_service import QuizSetService

    user = unique_user("t_p2_qsrc")
    async with make_db() as db:
        try:
            notebook_id = await _notebook(db, user)
            point = await seed_material_point(
                db, user_id=user, notebook_id=notebook_id, point_name="子集构造法"
            )
            exam_file = await seed_exam_file(
                db, user_id=user, notebook_id=notebook_id
            )
            question_ids = await seed_exam_questions(
                db, file_id=exam_file, questions=[(3, 2)]
            )
            await classify(db, point_id=point["point_id"], question_ids=question_ids)

            created = await _create_set(
                db,
                notebook_id=notebook_id,
                user=user,
                file_ids=[exam_file],
                count=1,
            )
            await _run(db, created["id"])

            sets = QuizSetService(session_factory=db)
            detail = await sets.detail(created["id"], user)
            item = detail["quizzes"][0]
            assert item["source_question_label"] == "第 3 题（第 2 问）", item
            assert item["source_pages"] == [2]

            clone = await sets.duplicate(created["id"], user)
            cloned = await _quiz_rows(db, clone["id"])
            assert cloned[0]["exam_question_id"] == uuid.UUID(question_ids[0])
            assert cloned[0]["source_question_label"] == "第 3 题（第 2 问）"
        finally:
            await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_both_paths_share_the_slot_budget(chat):
    """两份卷各走一条路（一份切得出题、一份切不动）→ 两边都出到题。"""
    user = unique_user("t_p2_qmix")
    async with make_db() as db:
        try:
            notebook_id = await _notebook(db, user)
            point = await seed_material_point(
                db, user_id=user, notebook_id=notebook_id, point_name="子集构造法"
            )
            other = await seed_material_point(
                db,
                user_id=user,
                notebook_id=notebook_id,
                point_name="正规式与有限自动机",
                heading="第3章 词法分析 > 3.3 正规式",
                section=3,
            )
            cut_file = await seed_exam_file(
                db, user_id=user, notebook_id=notebook_id, filename="切得出的卷.pdf"
            )
            question_ids = await seed_exam_questions(
                db, file_id=cut_file, questions=[(1, 1), (1, 2), (2, 1)]
            )
            await classify(
                db, point_id=point["point_id"], question_ids=question_ids[:2]
            )
            await classify(
                db, point_id=other["point_id"], question_ids=question_ids[2:]
            )

            page_file = await seed_exam_file(
                db, user_id=user, notebook_id=notebook_id, filename="切不动的卷.pdf"
            )
            async with db() as session:
                await session.execute(
                    text("UPDATE files SET exam_layout = 'by_page' WHERE id = :id"),
                    {"id": uuid.UUID(page_file)},
                )
                await session.commit()
            await seed_exam_page_chunks(db, file_id=page_file, pages=3)

            created = await _create_set(
                db,
                notebook_id=notebook_id,
                user=user,
                file_ids=[cut_file, page_file],
                count=3,
            )
            await _run(db, created["id"])

            rows = await _quiz_rows(db, created["id"])
            assert len(rows) == 3, [dict(row) for row in rows]
            from_questions = [row for row in rows if row["exam_question_id"]]
            from_pages = [row for row in rows if not row["exam_question_id"]]
            assert from_questions and from_pages, (
                f"两条路径没有各出到题：{[(row['slot'], row['exam_question_id']) for row in rows]}"
            )
        finally:
            await cleanup_user(db, user)
