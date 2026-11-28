"""试题集领域层：状态机、重练、补全、改名的集成测试（真实 PostgreSQL）。

钉的是行为，不是实现：

1. transition 只认迁移表里的组合，`completed → running` 返回 False 且库里状态不改；
2. 条件 UPDATE 的并发语义：两个调用方抢同一张 pending，只有一个拿到 True；
3. 重练不调 LLM（把 LLM 两个入口换成会炸的替身，复制照样成功），题目内容一致，
   题 id 是新的，所以做题历史天然各自独立；
4. 补全只算出「还差几道」，不重出已经成功的题；
5. 只有 partial / failed / interrupted 能补全，pending / completed 一律 400。

数据库不可达时整个模块 skip。
"""

from __future__ import annotations

import uuid

import pytest

from notebook_test_utils import (
    cleanup_user,
    db_available,
    fetch_all,
    fetch_scalar,
    make_db,
    requires_db,
    unique_user,
)
from domain import (
    QUIZ_SET_COMPLETED,
    QUIZ_SET_FAILED,
    QUIZ_SET_INTERRUPTED,
    QUIZ_SET_PARTIAL,
    QUIZ_SET_PENDING,
    QUIZ_SET_RUNNING,
)
from exceptions import BadRequestError, NotFoundException, PermissionException
from services.notebook_service import NotebookService
from services.quiz_set_service import QuizSetService

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not db_available(), reason="需要真实 PostgreSQL（状态机与级联要看真约束）"
    ),
]


async def _notebook(db, user: str) -> str:
    notebooks = NotebookService(session_factory=db)
    created = await notebooks.create(user_id=user, title="试题集领域层")
    return created["notebook_id"]


async def _create_set(db, service: QuizSetService, notebook_id: str, user: str, **kwargs) -> dict:
    return await service.create(
        notebook_id=notebook_id,
        user_id=user,
        requested_count=kwargs.pop("requested_count", 3),
        **kwargs,
    )


async def _set_status(db, set_id: str) -> str:
    return await fetch_scalar(
        db, "SELECT status FROM quiz_sets WHERE id = :id", {"id": uuid.UUID(set_id)}
    )


async def _claim(service: QuizSetService, set_id: str) -> int:
    """认领一张卡并拿回令牌：收尾/计数写都必须带它（§6.4）。

    收尾之前必须真的持有一次认领：`finish()` / `update_fields()` 的条件写要求
    「status 仍是 running、令牌相同、租约没过期」。手工 `transition` 推成 running
    的行没有租约，写不进去——这不是测试的麻烦，而是「没有租约就没有持有者」。
    """
    claim = await service.claim(
        set_id, owner="test:1:aaaaaaaa", lease_seconds=60, auto_retry_limit=1
    )
    assert claim is not None, "这张卡本该可认领"
    return claim["lease_token"]


async def _add_quiz(
    db,
    set_id: str,
    question: str,
    answer: str = "答案",
    slot: int = 0,
    *,
    explanation: str | None = None,
    knowledge_point_id: str | None = None,
) -> str:
    """直接塞一道题（重练/补全用不到 LLM，题行用 SQL 造更快也更明确）。

    `slot` 必须给：位置是「这套还缺几道」的唯一口径，两行占同一个位置会被
    `ux_quizzes_set_slot` 当场拒绝。

    `explanation` / `knowledge_point_id` 默认为空：只有「重练要抄哪些列」那类
    用例才需要它们，其它用例少传就是老题的真实形状（老题没有解析也没有知识点）。
    """
    from sqlalchemy import text

    quiz_id = uuid.uuid4()
    async with db() as session:
        await session.execute(
            text(
                """
                INSERT INTO quizzes
                    (id, set_id, slot, question, correct_answer, difficulty,
                     explanation, knowledge_point_id, quiz_type)
                VALUES (:id, :set_id, :slot, :q, :a, 'medium',
                        :explanation, :kp, 'fill_blank')
                """
            ),
            {
                "id": quiz_id,
                "set_id": uuid.UUID(set_id),
                "slot": int(slot),
                "q": question,
                "a": answer,
                "explanation": explanation,
                "kp": uuid.UUID(knowledge_point_id) if knowledge_point_id else None,
            },
        )
        await session.commit()
    return str(quiz_id)


async def _add_knowledge_point(db, set_id: str, user: str) -> str:
    """给这套卡塞一个真知识点行，返回它的 id。

    题目的 `knowledge_point_id` 是有外键的列，要断言「重练把它抄过去了」就得先有
    一行真数据；`file_id` 同样是外键，所以顺带建一行最简 `files`。
    """
    from sqlalchemy import text

    file_id = uuid.uuid4()
    point_id = uuid.uuid4()
    async with db() as session:
        await session.execute(
            text(
                """
                INSERT INTO files
                    (id, user_id, sha256, original_filename, doc_type, category,
                     file_path, size, created_at)
                VALUES (:id, :user_id, :sha256, '编译原理.pdf', 'pdf', 'material',
                        '/tmp/quiz-set-service.pdf', 1, now() AT TIME ZONE 'UTC')
                """
            ),
            {
                "id": file_id,
                "user_id": user,
                # 同一用户同一用途下 sha256 唯一：每个用例给一个新值
                "sha256": uuid.uuid4().hex + uuid.uuid4().hex,
            },
        )
        await session.execute(
            text(
                """
                INSERT INTO quiz_set_knowledge_points
                    (id, set_id, file_id, page, section_idx, chapter, point, created_at)
                VALUES (:id, :set_id, :file_id, 7, 2, '第3章 语法分析',
                        'LR(1) 项目集', now() AT TIME ZONE 'UTC')
                """
            ),
            {"id": point_id, "set_id": uuid.UUID(set_id), "file_id": file_id},
        )
        await session.commit()
    return str(point_id)


async def _record_history(db, quiz_id: str, set_id: str, notebook_id: str, user: str,
                          is_correct: bool = True) -> None:
    """直接写一条做题历史。

    领域层的用例只关心「统计是不是按 quiz_id / set_id 分开算」，做题接口本身
    在兼容层那批用例里覆盖，这里不绕经它，省一次接口装配。
    """
    from sqlalchemy import text

    async with db() as session:
        await session.execute(
            text(
                """
                INSERT INTO user_quiz_history
                    (id, quiz_id, set_id, user_id, notebook_id, user_answer,
                     correct_answer, is_correct, time_spent_seconds, attempt_number)
                VALUES
                    (:id, :quiz_id, :set_id, :uid, :nb, 'x', 'x', :ok, 1, 1)
                """
            ),
            {
                "id": uuid.uuid4(),
                "quiz_id": uuid.UUID(quiz_id),
                "set_id": uuid.UUID(set_id),
                "uid": user,
                "nb": uuid.UUID(notebook_id),
                "ok": is_correct,
            },
        )
        await session.commit()


def _forbid_llm(monkeypatch) -> None:
    """把出题的两个 LLM 入口换成会炸的替身：谁真去生成，用例就当场失败。"""

    def _boom(*args, **kwargs):  # noqa: ARG001
        raise AssertionError("这个用例不允许调用 LLM")

    from services import quiz_generation_service as module

    monkeypatch.setattr(module, "get_chat_client", _boom)


# --------------------------------------------------------------------------
# 状态机
# --------------------------------------------------------------------------


@requires_db
@pytest.mark.asyncio
async def test_transition_rejects_illegal_edge_and_keeps_status():
    """completed → running 必须失败：返回 False，库里状态原样。"""
    user = unique_user("t_qset_tr")
    async with make_db() as db:
        try:
            service = QuizSetService(session_factory=db)
            set_id = (
                await _create_set(db, service, await _notebook(db, user), user)
            )["id"]

            assert await service.transition(set_id, (QUIZ_SET_PENDING,), QUIZ_SET_COMPLETED) is False
            token = await _claim(service, set_id)
            # 终态由产物行数决定（R3）：先真把 3 道题写进去，收尾才会是 completed
            for slot in range(3):
                await _add_quiz(db, set_id, f"第 {slot + 1} 题", slot=slot)
            assert await service.finish(set_id, lease_token=token)
            assert await _set_status(db, set_id) == QUIZ_SET_COMPLETED

            # 表外迁移：即便调用方自己把 completed 放进 allowed_from 也不放行
            refused = await service.transition(
                set_id, (QUIZ_SET_COMPLETED,), QUIZ_SET_RUNNING
            )
            assert refused is False
            assert await _set_status(db, set_id) == QUIZ_SET_COMPLETED
        finally:
            await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_transition_is_a_conditional_update():
    """前态对不上就不写：两个调用方抢同一张卡，只有一个成功。"""
    user = unique_user("t_qset_race")
    async with make_db() as db:
        try:
            service = QuizSetService(session_factory=db)
            set_id = (
                await _create_set(db, service, await _notebook(db, user), user)
            )["id"]

            first = await service.transition(
                set_id, (QUIZ_SET_PENDING,), QUIZ_SET_RUNNING
            )
            second = await service.transition(
                set_id, (QUIZ_SET_PENDING,), QUIZ_SET_RUNNING
            )
            assert (first, second) == (True, False)
            assert await _set_status(db, set_id) == QUIZ_SET_RUNNING
        finally:
            await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_update_fields_refuses_to_touch_status():
    """状态只有一个写入点：绕开 transition 写 status 会直接报错。"""
    user = unique_user("t_qset_w")
    async with make_db() as db:
        try:
            service = QuizSetService(session_factory=db)
            set_id = (
                await _create_set(db, service, await _notebook(db, user), user)
            )["id"]

            with pytest.raises(ValueError):
                await service.update_fields(set_id, status=QUIZ_SET_COMPLETED)
            with pytest.raises(ValueError):
                await service.update_fields(set_id, id=uuid.uuid4())

            assert await _set_status(db, set_id) == QUIZ_SET_PENDING
        finally:
            await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_finish_picks_partial_and_failed_verdicts():
    """收尾判定：1/3 → partial，0/3 → failed（都按产物行数，不按调用方传的数）。"""
    user = unique_user("t_qset_fin")
    async with make_db() as db:
        try:
            service = QuizSetService(session_factory=db)
            notebook_id = await _notebook(db, user)

            partial_id = (
                await _create_set(db, service, notebook_id, user, requested_count=3)
            )["id"]
            partial_token = await _claim(service, partial_id)
            await _add_quiz(db, partial_id, "唯一成功的一题", slot=0)
            await service.finish(partial_id,
                                 error_message="第 2/3 道题生成失败",
                                 lease_token=partial_token)
            assert await _set_status(db, partial_id) == QUIZ_SET_PARTIAL

            failed_id = (
                await _create_set(db, service, notebook_id, user, requested_count=3)
            )["id"]
            failed_token = await _claim(service, failed_id)
            await service.finish(failed_id, error_message="全部失败",
                                 lease_token=failed_token)
            assert await _set_status(db, failed_id) == QUIZ_SET_FAILED
        finally:
            await cleanup_user(db, user)


# --------------------------------------------------------------------------
# 重练
# --------------------------------------------------------------------------


@requires_db
@pytest.mark.asyncio
async def test_duplicate_copies_quizzes_without_touching_llm(monkeypatch):
    """重练：不调 LLM、题目内容一致、新套独立、新套直接 completed。"""
    user = unique_user("t_qset_dup")
    _forbid_llm(monkeypatch)

    async with make_db() as db:
        try:
            service = QuizSetService(session_factory=db)
            notebook_id = await _notebook(db, user)
            origin = await _create_set(db, service, notebook_id, user, requested_count=2)
            origin_token = await _claim(service, origin["id"])
            await _add_quiz(db, origin["id"], "LL(1) 的判定条件？", "无左递归且无公共左因子", slot=0)
            await _add_quiz(db, origin["id"], "第一范式要求什么？", "属性值原子", slot=1)
            await service.finish(origin["id"], lease_token=origin_token)

            clone = await service.duplicate(origin["id"], user)

            assert clone["id"] != origin["id"]
            assert clone["origin"] == "cloned"
            assert clone["status"] == QUIZ_SET_COMPLETED
            assert clone["auto_retries_used"] == 0
            assert clone["requested_count"] == clone["generated_count"] == 2
            assert clone["title"].endswith("（重练）")

            origin_rows = await fetch_all(
                db,
                "SELECT id, question, correct_answer FROM quizzes WHERE set_id = :s "
                "ORDER BY question",
                {"s": uuid.UUID(origin["id"])},
            )
            clone_rows = await fetch_all(
                db,
                "SELECT id, question, correct_answer FROM quizzes WHERE set_id = :s "
                "ORDER BY question",
                {"s": uuid.UUID(clone["id"])},
            )
            assert [(r["question"], r["correct_answer"]) for r in clone_rows] == [
                (r["question"], r["correct_answer"]) for r in origin_rows
            ]
            # 新 id ⇒ 做题历史按 quiz_id 计，两套天然分开
            assert {str(r["id"]) for r in clone_rows}.isdisjoint(
                {str(r["id"]) for r in origin_rows}
            )

            # 历史独立：在复制出来的题上记一次，原套统计不受影响
            clone_quiz_id = str(clone_rows[0]["id"])
            await _record_history(db, clone_quiz_id, clone["id"], notebook_id, user)
            origin_detail = await service.detail(origin["id"], user)
            clone_detail = await service.detail(clone["id"], user)
            assert origin_detail["stats"] == {
                "total": 2,
                "attempted": 0,
                "correct": 0,
                "accuracy": 0.0,
                # 源卡一道没答，「判卷中」与「未判」两格都是 0（Q4 / Q5c 加的）
                "judging": 0,
                "unjudged": 0,
            }
            assert clone_detail["stats"]["attempted"] == 1
            assert clone_detail["stats"]["correct"] == 1
            assert clone_detail["stats"]["accuracy"] == 1.0
        finally:
            await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_duplicate_copies_knowledge_point_explanation_and_quiz_types(monkeypatch):
    """重练要把「考哪个知识点 / 解析 / 允许哪几种题型」一起搬过去。

    这三样各有一个用户能撞到的后果，少一样就不是重练，而是换了一套题：

    - `knowledge_point_id` 是空的：重练答错进不了薄弱节统计（`_weak_sections`
      靠它连到 `(file_id, section_idx)`）；
    - `explanation` 是空的：重练答错看不到解析，和「解析只在作答后返回」的规则
      自相矛盾；
    - 套卡 `quiz_types` 落到库默认：源卡只勾了填空，重练卡会突然变成两种题型。
    """
    user = unique_user("t_qset_dup3")
    _forbid_llm(monkeypatch)

    async with make_db() as db:
        try:
            service = QuizSetService(session_factory=db)
            notebook_id = await _notebook(db, user)
            origin = await _create_set(
                db,
                service,
                notebook_id,
                user,
                requested_count=2,
                quiz_types=["fill_blank"],
            )
            token = await _claim(service, origin["id"])
            point_id = await _add_knowledge_point(db, origin["id"], user)
            await _add_quiz(
                db,
                origin["id"],
                "关系模式至少要满足第几范式才没有部分函数依赖？",
                "第二范式",
                slot=0,
                explanation="部分依赖是候选码的真子集决定非主属性，2NF 才排除它。",
                knowledge_point_id=point_id,
            )
            await _add_quiz(db, origin["id"], "另一道题", slot=1)
            await service.finish(origin["id"], lease_token=token)

            clone = await service.duplicate(origin["id"], user)

            rows = await fetch_all(
                db,
                "SELECT slot, explanation, knowledge_point_id FROM quizzes "
                "WHERE set_id = :s ORDER BY slot",
                {"s": uuid.UUID(clone["id"])},
            )
            assert [row["slot"] for row in rows] == [0, 1]
            assert rows[0]["explanation"] == (
                "部分依赖是候选码的真子集决定非主属性，2NF 才排除它。"
            )
            assert str(rows[0]["knowledge_point_id"]) == point_id
            # 源卡本来没有解析和知识点的位置，副本也不许凭空长出来
            assert rows[1]["explanation"] is None
            assert rows[1]["knowledge_point_id"] is None

            # 套卡级题型按源卡复制：worker 读重练卡时拿到的仍是「只允许填空」
            cloned_snapshot = await service.snapshot(clone["id"])
            assert cloned_snapshot["quiz_types"] == ["fill_blank"]
        finally:
            await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_duplicate_refuses_empty_set():
    """没有题目就没有可复制的：pending 套卡重练要 400，而不是造一张空卡。"""
    user = unique_user("t_qset_dup0")
    async with make_db() as db:
        try:
            service = QuizSetService(session_factory=db)
            set_id = (
                await _create_set(db, service, await _notebook(db, user), user)
            )["id"]
            with pytest.raises(BadRequestError):
                await service.duplicate(set_id, user)
        finally:
            await cleanup_user(db, user)


# --------------------------------------------------------------------------
# 补全失败
# --------------------------------------------------------------------------


@requires_db
@pytest.mark.asyncio
async def test_fill_failures_only_accepts_retryable_states():
    """pending / running / completed 不能补全；partial / failed / interrupted 可以。"""
    user = unique_user("t_qset_fill")
    async with make_db() as db:
        try:
            service = QuizSetService(session_factory=db)
            notebook_id = await _notebook(db, user)

            pending_id = (
                await _create_set(db, service, notebook_id, user, requested_count=2)
            )["id"]
            with pytest.raises(BadRequestError):
                await service.fill_failures(pending_id, user)

            for state in (QUIZ_SET_PARTIAL, QUIZ_SET_FAILED, QUIZ_SET_INTERRUPTED):
                set_id = (
                    await _create_set(db, service, notebook_id, user, requested_count=2)
                )["id"]
                await service.transition(set_id, (QUIZ_SET_PENDING,), QUIZ_SET_RUNNING)
                await service.transition(set_id, (QUIZ_SET_RUNNING,), state)
                # 接口层只做校验：状态不动，交给 worker 的条件 UPDATE 接手
                summary = await service.fill_failures(set_id, user)
                assert summary["status"] == state
                assert await _set_status(db, set_id) == state

            completed_id = (
                await _create_set(db, service, notebook_id, user, requested_count=1)
            )["id"]
            completed_token = await _claim(service, completed_id)
            await _add_quiz(db, completed_id, "唯一的一题", slot=0)
            await service.finish(completed_id, lease_token=completed_token)
            with pytest.raises(BadRequestError):
                await service.fill_failures(completed_id, user)
        finally:
            await cleanup_user(db, user)


# --------------------------------------------------------------------------
# 别名与归属
# --------------------------------------------------------------------------


@requires_db
@pytest.mark.asyncio
async def test_rename_trims_and_reads_back():
    """改名：去首尾空白、回读一致、空标题 400。"""
    user = unique_user("t_qset_rn")
    async with make_db() as db:
        try:
            service = QuizSetService(session_factory=db)
            set_id = (
                await _create_set(db, service, await _notebook(db, user), user)
            )["id"]

            renamed = await service.rename(set_id, user, "  数据库期末冲刺  ")
            assert renamed["title"] == "数据库期末冲刺"
            assert await fetch_scalar(
                db, "SELECT title FROM quiz_sets WHERE id = :id",
                {"id": uuid.UUID(set_id)},
            ) == "数据库期末冲刺"

            with pytest.raises(BadRequestError):
                await service.rename(set_id, user, "   ")
        finally:
            await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_foreign_set_is_not_found_and_foreign_notebook_is_forbidden():
    """按 set_id 定位的接口对别人一律 404；按 notebook_id 定位的一律 403。"""
    owner = unique_user("t_qset_o")
    intruder = unique_user("t_qset_i")
    async with make_db() as db:
        try:
            service = QuizSetService(session_factory=db)
            notebook_id = await _notebook(db, owner)
            set_id = (
                await _create_set(db, service, notebook_id, owner, requested_count=1)
            )["id"]

            for call in (
                service.detail(set_id, intruder),
                service.rename(set_id, intruder, "偷来的"),
                service.fill_failures(set_id, intruder),
                service.duplicate(set_id, intruder),
                service.delete(set_id, intruder),
            ):
                with pytest.raises(NotFoundException):
                    await call

            with pytest.raises(PermissionException):
                await service.list_for_notebook(notebook_id, intruder)
            with pytest.raises(PermissionException):
                await _create_set(db, service, notebook_id, intruder, requested_count=1)
            with pytest.raises(NotFoundException):
                await _create_set(db, service, str(uuid.uuid4()), owner, requested_count=1)
            with pytest.raises(BadRequestError):
                await _create_set(db, service, notebook_id, owner, requested_count=0)
            with pytest.raises(BadRequestError):
                await _create_set(db, service, notebook_id, owner, requested_count=51)
        finally:
            await cleanup_user(db, owner)
            await cleanup_user(db, intruder)


@requires_db
@pytest.mark.asyncio
async def test_delete_cascades_quizzes_and_history():
    """删套卡：题目与做题历史跟着走，不留孤几统计。"""
    user = unique_user("t_qset_del")
    async with make_db() as db:
        try:
            service = QuizSetService(session_factory=db)
            notebook_id = await _notebook(db, user)
            set_id = (
                await _create_set(db, service, notebook_id, user, requested_count=1)
            )["id"]
            token = await _claim(service, set_id)
            quiz_id = await _add_quiz(db, set_id, "题")
            await service.finish(set_id, lease_token=token)

            await _record_history(db, quiz_id, set_id, notebook_id, user)

            await service.delete(set_id, user)

            assert await fetch_scalar(
                db, "SELECT COUNT(*) FROM quizzes WHERE set_id = :s",
                {"s": uuid.UUID(set_id)},
            ) == 0
            assert await fetch_scalar(
                db, "SELECT COUNT(*) FROM user_quiz_history WHERE set_id = :s",
                {"s": uuid.UUID(set_id)},
            ) == 0
        finally:
            await cleanup_user(db, user)
