"""P2 四个缺陷的验收（真链路验证 `docs/p2-byquestion-verify.txt` 查出来的）。

==  ==========================================================================
①   文字密的页：8000 的预算被思考吃光 → 这一页读不出字 → 整卷不落结论；
    预算 16000 才切得出题（真卷实测 reasoning_tokens=6565 + 正文 1033）
②   只传试卷、按题路径 0 道 → 退回页路径出题（施工单 §6.5）
③   补缺额的规划把名额给「题都出过」的点 → 0 道（共用题把名额吃掉）；
    应从还有题的点出
④   试卷卡的文案：不能说「课件」，数字要用真实的分类结果
==  ==========================================================================

模型一律打桩：`ScriptedVision`（视觉切题）+ `_Chat`（提炼 / 出题），不调真模型。
每条用例的 docstring 第一句就是它钉的那个现象。
"""

from __future__ import annotations

import json
import uuid

import pytest

from exam_test_utils import (
    CANNED_PAGE_1,
    ScriptedVision,
    StubRenderer,
    classify,
    install_vision,
    seed_exam_file,
    seed_exam_page_chunks,
    seed_exam_questions,
    seed_material_point,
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

# 一页「文字密」的卷面要多少预算：真卷 `9942df26` 第 2 页实测 6565（思考）+ 1033（正文）
DENSE_PAGE_TOKENS = 16000


# ==========================================================================
# 共用夹具
# ==========================================================================


def _extraction_payload(prompt: str) -> str:
    """提炼模型替身：试卷页上给出一个考点（页路径的输入）。"""
    return json.dumps(
        {"knowledge_points": [{"fragment": 1, "point": "进程调度"}]},
        ensure_ascii=False,
    )


def _quiz_payload() -> str:
    """出题模型替身：题干带随机尾巴，免得撞上「同套查重」。"""
    return json.dumps(
        {
            "question": f"关于进程调度的题（{uuid.uuid4().hex[:6]}）：下列说法哪个正确？",
            "correct_answer": "时间片轮转属于抢占式调度",
            "options": [
                "时间片轮转属于抢占式调度",
                "FCFS 一定最快",
                "调度与进程无关",
                "以上都不对",
            ],
            "explanation": "时间片到点就换，属于抢占式",
        },
        ensure_ascii=False,
    )


class _Chat:
    """出题 / 提炼的脚本化客户端：记录 prompt（断言面），按 stage 回固定形状。"""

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
        raw = messages[0]["content"]
        prompt = raw if isinstance(raw, str) else raw[0]["text"]
        if stage == "knowledge_points":
            return _extraction_payload(prompt), "stop"
        self.prompts.append(prompt)
        return _quiz_payload(), "stop"


@pytest.fixture
def chat(monkeypatch):
    """出题模型替身 + 分类器关掉（分类由 `test_p2_exam_classify.py` 覆盖）。

    关掉是刻意的：这几条用例钉的是「拿到分类结果之后怎么排、怎么说」，证据行由
    用例直接造；真分类器会先花一次模型调用，而那是另一条链。
    """
    from services import quiz_generation_service as module
    from services.exam_classify_service import ExamClassifyService

    async def _no_classify(self, **_kwargs):
        return {}

    monkeypatch.setattr(ExamClassifyService, "ensure_classified", _no_classify)
    stub = _Chat()
    monkeypatch.setattr(module, "get_chat_client", lambda: stub)
    return stub


async def _notebook(db, user: str, title: str = "P2 缺陷") -> str:
    from services.notebook_service import NotebookService

    return (
        await NotebookService(session_factory=db).create(user_id=user, title=title)
    )["notebook_id"]


async def _create_set(db, *, notebook_id, user, file_ids, count):
    from services.quiz_set_service import QuizSetService

    return await QuizSetService(session_factory=db).create(
        notebook_id=notebook_id,
        user_id=user,
        requested_count=count,
        source="past_exam",
        file_ids=file_ids,
    )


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


async def _quiz_rows(db, set_id: str):
    return await fetch_all(
        db,
        """
        SELECT slot, exam_question_id, source_question_label, source_pages,
               knowledge_point_id
          FROM quizzes WHERE set_id = :set_id ORDER BY slot
        """,
        {"set_id": uuid.UUID(set_id)},
    )


async def _card(db, set_id: str, column: str):
    return await fetch_scalar(
        db,
        f"SELECT {column} FROM quiz_sets WHERE id = :id",
        {"id": uuid.UUID(set_id)},
    )


# ==========================================================================
# ① 每页预算：8000 装不下「思考 + 正文」
# ==========================================================================


@requires_db
@pytest.mark.asyncio
async def test_dense_page_needs_the_16000_budget(monkeypatch):
    """①：真卷 `9942df26` 第 2、3 页在 8000 下 4 次尝试全空正文，16000 才读出字。

    替身按「预算够不够」决定回空正文还是回题：8000 那条分支就是库里的真现象
    （`finish_reason=length` + 正文 None → 「视觉返回空正文」→ 这一页 failed →
    整卷不落结论，永久退回按页）。所以这条用例的红绿直接钉住常量值。
    """
    from services import exam_vision
    from services.exam_split_service import ExamSplitService

    user = unique_user("t_p2fx_dense")
    async with make_db() as db:
        try:
            vision_settings(monkeypatch)
            client = ScriptedVision()
            # 预算不够 → 正文被思考吃光（空串）；够 → 正常切出 3 道题
            client.script[1] = lambda _page: (
                "" if client.budgets[-1] < DENSE_PAGE_TOKENS else CANNED_PAGE_1
            )
            install_vision(monkeypatch, client)
            notebook_id = await _notebook(db, user)
            file_id = await seed_exam_file(
                db, user_id=user, notebook_id=notebook_id, pages=1
            )

            layout = await ExamSplitService(
                session_factory=db, renderer=StubRenderer(1)
            ).ensure_split(file_id=file_id)

            assert client.budgets, "一次视觉调用都没发"
            assert client.budgets[0] == exam_vision.PAGE_MAX_TOKENS
            assert exam_vision.PAGE_MAX_TOKENS >= DENSE_PAGE_TOKENS, (
                f"预算 {exam_vision.PAGE_MAX_TOKENS} 装不下这一页的思考 + 正文"
            )
            assert layout == "by_question", (
                f"预算 {client.budgets[0]} 下第 1 页读不出字"
                "（真实卷同参数 4 次尝试全空正文）"
            )
        finally:
            await cleanup_user(db, user)


# ==========================================================================
# ② 按题路径 0 道 → 退回页路径
# ==========================================================================


@requires_db
@pytest.mark.asyncio
async def test_questions_path_falls_back_to_pages(chat):
    """②：只传试卷、按题路径 0 道时，这一批卷要当页用再走一遍页路径。

    现场是「用户只传试卷、没传课件」：笔记本里没有可对上的点 → 闭集分类给全空
    映射 → 按题 0 道；而这份卷的 layout 是 by_question，`by_page` 是空列表，页
    路径进都进不去 → 0 道 + failed（施工单 §6.5 要求兜底，之前没实现）。
    """
    user = unique_user("t_p2fx_fallback")
    async with make_db() as db:
        try:
            notebook_id = await _notebook(db, user)
            exam_file = await seed_exam_file(
                db, user_id=user, notebook_id=notebook_id, pages=1
            )
            # 切得出题（layout=by_question）但题没对上任何知识点；页原文在库里
            await seed_exam_questions(
                db, file_id=exam_file, questions=[(1, 1), (1, 2)]
            )
            await seed_exam_page_chunks(db, file_id=exam_file, pages=1)

            created = await _create_set(
                db, notebook_id=notebook_id, user=user, file_ids=[exam_file], count=2
            )
            await _run(db, created["id"])

            rows = await _quiz_rows(db, created["id"])
            assert len(rows) == 2, [dict(row) for row in rows]
            # 页路径出的题没有题目引用，证据是页
            assert all(row["exam_question_id"] is None for row in rows)
            assert all(row["source_pages"] for row in rows)
            assert any(
                "试卷第" in prompt and "页" in prompt for prompt in chat.prompts
            ), chat.prompts
            assert await _card(db, created["id"], "status") == "completed"
        finally:
            await cleanup_user(db, user)


# ==========================================================================
# ③ 名额要给「还有未用题」的点
# ==========================================================================


@requires_db
@pytest.mark.asyncio
async def test_fill_draws_from_a_point_that_still_has_questions(chat):
    """③：共用题让「题都出过」的点排到最前，名额空转成 0 道。

    真链路里「FIRST 集合」与「FOLLOW 集合」共用第 2 题（第 3 问）：出一道题之后，
    另一个点还在 `eligible` 里、`used` 却是 0，于是补缺额的规划把它排在第一位，
    循环里 `if not candidates: continue` 直接跳过、不回填 → `planned: 0`。
    """
    from services.quiz_set_service import QuizSetService

    user = unique_user("t_p2fx_shared")
    async with make_db() as db:
        try:
            notebook_id = await _notebook(db, user)
            first = await seed_material_point(
                db, user_id=user, notebook_id=notebook_id, point_name="FIRST集合及其构造"
            )
            second = await seed_material_point(
                db,
                user_id=user,
                notebook_id=notebook_id,
                point_name="FOLLOW集合及其构造",
                heading="第4章 语法分析 > 4.2 FIRST 与 FOLLOW",
                section=4,
            )
            third = await seed_material_point(
                db,
                user_id=user,
                notebook_id=notebook_id,
                point_name="LR(1)项目集规范族",
                heading="第4章 语法分析 > 4.4 LR(1)",
                section=5,
            )
            spare = await seed_material_point(
                db,
                user_id=user,
                notebook_id=notebook_id,
                point_name="闭包(closure)的定义",
                heading="第4章 语法分析 > 4.4 LR(1)",
                section=6,
            )

            exam_file = await seed_exam_file(
                db, user_id=user, notebook_id=notebook_id, pages=2
            )
            shared, own, spare_a, spare_b = await seed_exam_questions(
                db,
                file_id=exam_file,
                questions=[(1, 1), (2, 3), (3, 2), (4, 1)],
            )
            # 前两个点共用同一道题（真链路最常见的一种映射）
            await classify(db, point_id=first["point_id"], question_ids=[shared])
            await classify(db, point_id=second["point_id"], question_ids=[shared])
            await classify(db, point_id=third["point_id"], question_ids=[own])
            await classify(
                db, point_id=spare["point_id"], question_ids=[spare_a, spare_b]
            )

            created = await _create_set(
                db, notebook_id=notebook_id, user=user, file_ids=[exam_file], count=4
            )
            await _run(db, created["id"])

            rows = await _quiz_rows(db, created["id"])
            assert len(rows) == 3, (
                "前提没成立：4 个点、共用一道题，第一轮只该出到 3 道"
                f"（实际 {[dict(row) for row in rows]}）"
            )

            sets = QuizSetService(session_factory=db)
            await sets.fill_failures(created["id"], user)
            await _run(db, created["id"])

            rows = await _quiz_rows(db, created["id"])
            assert len(rows) == 4, [dict(row) for row in rows]
            # 第 4 道只能来自「还有未用题」的那个点，且用它唯一剩下的那道题
            assert str(rows[3]["exam_question_id"]) == spare_b, dict(rows[3])
            assert await _card(db, created["id"], "status") == "completed"
        finally:
            await cleanup_user(db, user)


# ==========================================================================
# ④ 试卷卡的文案
# ==========================================================================


@requires_db
@pytest.mark.asyncio
async def test_exam_card_message_speaks_of_exam_with_real_numbers(chat):
    """④：试卷卡不能说「课件里」，数字要取真实的分类结果。

    真链路那一轮：`error_message` 写着「试卷里只有 **0** 道题对上了知识点」，而同一
    时刻 `exam_classifications.classified_count=5`；后半句还是「**课件**里只提炼出 …」
    —— 一张 `source=past_exam` 的卡。
    """
    user = unique_user("t_p2fx_words")
    async with make_db() as db:
        try:
            notebook_id = await _notebook(db, user)
            point = await seed_material_point(
                db, user_id=user, notebook_id=notebook_id, point_name="子集构造法"
            )
            exam_file = await seed_exam_file(
                db, user_id=user, notebook_id=notebook_id, pages=1
            )
            question_ids = await seed_exam_questions(
                db,
                file_id=exam_file,
                questions=[(1, 1), (1, 2), (2, 1), (2, 2), (3, 1)],
            )
            await classify(db, point_id=point["point_id"], question_ids=question_ids)

            created = await _create_set(
                db, notebook_id=notebook_id, user=user, file_ids=[exam_file], count=3
            )
            await _run(db, created["id"])

            rows = await _quiz_rows(db, created["id"])
            assert len(rows) == 2, "前提没成立：一个点最多 2 题"
            message = await _card(db, created["id"], "error_message")
            assert "课件" not in message, message
            # 真实数字：5 道题都对上了知识点（分类结果），本次只出 2 道
            assert "试卷 5 道题里 5 道对上了知识点" in message, message
            assert "只有 2 道题对上" not in message, message
        finally:
            await cleanup_user(db, user)
