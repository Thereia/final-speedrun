"""试题集接口：7 个端点的契约测试（真实 PostgreSQL，HTTP 走进程内 ASGI）。

形状按前端 parallel 分支确认过的契约钉住，改一处就会让卡片渲染出错：

- `GET  /api/quiz-sets?notebook_id=` → `{quiz_sets: [...]}`
- `POST /api/quiz-sets` → 201 + 实体（status=pending）
- `GET  /api/quiz-sets/{id}` → 实体 + quizzes + stats{total, attempted, correct, accuracy}
- `PATCH /api/quiz-sets/{id}` → 实体
- `POST /api/quiz-sets/{id}/fill-failures` → 实体（partial / failed / interrupted 可用）
- `POST /api/quiz-sets/{id}/duplicate` → 201 + **新建的套卡实体**
- `DELETE /api/quiz-sets/{id}` → 204

生成一律 stub：`workers.quiz_generation_worker.process_quiz_set` 换成空实现，
所以本文件一条 LLM 请求都不发。
"""

from __future__ import annotations

import uuid

import pytest

from notebook_test_utils import (
    cleanup_user,
    db_available,
    docx_bytes,
    execute,
    fetch_scalar,
    headers_for,
    make_client,
    make_db,
    unique_user,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not db_available(), reason="需要真实 PostgreSQL（套卡、级联与统计都在库里）"
    ),
]


@pytest.fixture
def no_worker(monkeypatch):
    """把生成排期换成空实现：接口只受理，用例断言受理后的库内状态。"""

    async def _noop(set_id: str) -> None:  # noqa: ARG001
        return None

    from workers import quiz_generation_worker

    monkeypatch.setattr(quiz_generation_worker, "process_quiz_set", _noop)
    return _noop


async def _create_notebook(client, headers, title="试题集接口", material=True) -> str:
    """建笔记本并（默认）传一份课件。

    课件是「按资料出题」的前置条件：没有可出题的课件时创建套卡会 400（§2.2），
    所以除「没有资料」那条用例外，这里一律先传一份真的 docx（embedding 已 stub）。
    """
    resp = await client.post("/api/notebooks", json={"title": title}, headers=headers)
    assert resp.status_code == 200, resp.text
    notebook_id = resp.json()["notebook_id"]
    if material:
        uploaded = await client.post(
            f"/api/notebooks/{notebook_id}/files",
            headers=headers,
            data={"category": "material"},
            files={
                "file": (
                    "操作系统.docx",
                    docx_bytes(),
                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                )
            },
        )
        assert uploaded.status_code == 200, uploaded.text
    return notebook_id


async def _create_set(client, headers, notebook_id: str, **overrides) -> dict:
    body = {
        "notebook_id": notebook_id,
        "requested_count": 2,
        "source": "material",
    }
    body.update(overrides)
    return await client.post("/api/quiz-sets", json=body, headers=headers)


# --------------------------------------------------------------------------
# 创建 + 列表 + 详情
# --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_create_returns_pending_entity_and_list_uses_notebook(
    no_worker, monkeypatch, tmp_path
):
    """创建 → 201 + pending 实体（已落库）；列表按笔记本返回 {quiz_sets: [...]}。"""
    user = unique_user("t_qsa_create")
    async with make_db() as db:
        try:
            async with make_client(monkeypatch, db, tmp_path / "store") as (client, *_):
                headers = headers_for(user)
                notebook_id = await _create_notebook(client, headers)

                resp = await _create_set(client, headers, notebook_id, requested_count=3)
                assert resp.status_code == 201, resp.text
                body = resp.json()
                assert body["status"] == "pending"
                assert body["notebook_id"] == notebook_id
                assert body["source"] == "material"
                assert body["requested_count"] == 3
                assert body["generated_count"] == 0
                assert body["failed_count"] == 0
                assert body["origin"] == "generated"
                assert body["auto_retries_used"] == 0
                assert body["title"].startswith("课件自测 · ")
                assert body["created_at"]
                assert body["started_at"] is None
                assert body["completed_at"] is None

                # 真落库：status=pending、source/counts 都对，难度是 NULL
                assert await fetch_scalar(
                    db,
                    """
                    SELECT COUNT(*) FROM quiz_sets
                    WHERE id = :id AND status = 'pending'
                      AND source = 'material' AND difficulty IS NULL
                      AND requested_count = 3 AND generated_count = 0
                    """,
                    {"id": uuid.UUID(body["id"])},
                ) == 1

                listed = await client.get(
                    f"/api/quiz-sets?notebook_id={notebook_id}", headers=headers
                )
                assert listed.status_code == 200, listed.text
                items = listed.json()["quiz_sets"]
                assert [item["id"] for item in items] == [body["id"]]
                assert set(items[0]) >= {
                    "id",
                    "notebook_id",
                    "title",
                    "source",
                    "difficulty",
                    "requested_count",
                    "generated_count",
                    "failed_count",
                    "status",
                    "origin",
                    "error_message",
                    "auto_retries_used",
                    "created_at",
                    "started_at",
                    "completed_at",
                }
        finally:
            await cleanup_user(db, user)


@pytest.mark.asyncio
async def test_create_rejects_bad_input_with_400(no_worker, monkeypatch, tmp_path):
    """参数越界 → 400；笔记本不存在 → 404；别人的笔记本 → 403。"""
    owner = unique_user("t_qsa_owner")
    intruder = unique_user("t_qsa_intruder")
    async with make_db() as db:
        try:
            async with make_client(monkeypatch, db, tmp_path / "store") as (client, *_):
                owner_headers = headers_for(owner)
                intruder_headers = headers_for(intruder)
                notebook_id = await _create_notebook(client, owner_headers)

                for count in (0, 51, -1):
                    too_many = await _create_set(
                        client, owner_headers, notebook_id, requested_count=count
                    )
                    assert too_many.status_code == 400, too_many.text

                missing = await _create_set(
                    client, owner_headers, str(uuid.uuid4())
                )
                assert missing.status_code == 404, missing.text

                foreign = await _create_set(
                    client, intruder_headers, notebook_id
                )
                assert foreign.status_code == 403, foreign.text
        finally:
            await cleanup_user(db, owner)
            await cleanup_user(db, intruder)


@pytest.mark.asyncio
async def test_detail_returns_quizzes_and_stats(no_worker, monkeypatch, tmp_path):
    """详情：实体 + quizzes（无 correct_answer）+ stats 四个数。"""
    user = unique_user("t_qsa_detail")
    async with make_db() as db:
        try:
            async with make_client(monkeypatch, db, tmp_path / "store") as (client, *_):
                headers = headers_for(user)
                notebook_id = await _create_notebook(client, headers)
                created = (await _create_set(client, headers, notebook_id)).json()

                # 造两道题（生成由 worker 用例覆盖，这里只验读取形状）
                from sqlalchemy import text

                async with db() as session:
                    for index, question in enumerate(("第一道题", "第二道题")):
                        # options 是 JSONB：裸 SQL 里用字面量 + ::jsonb，不要塞 Python 列表
                        options_sql = "'[\"A\", \"B\"]'::jsonb" if index == 0 else "NULL"
                        await session.execute(
                            text(
                                f"""
                                INSERT INTO quizzes
                                    (id, set_id, slot, question, correct_answer, difficulty, options, quiz_type)
                                VALUES (:id, :set_id, :slot, :q, '答案', 'medium', {options_sql}, :quiz_type)
                                """
                            ),
                            {
                                "id": uuid.uuid4(),
                                "set_id": uuid.UUID(created["id"]),
                                "slot": index,
                                "q": question,
                                "quiz_type": (
                                    "single_choice" if index == 0 else "fill_blank"
                                ),
                            },
                        )
                    await session.commit()

                detail = await client.get(
                    f"/api/quiz-sets/{created['id']}", headers=headers
                )
                assert detail.status_code == 200, detail.text
                body = detail.json()
                assert body["id"] == created["id"]
                # 同一事务里插入的两行 created_at 相同，库里的先后由 id 兜底；
                # 题目之间的相对顺序不属于契约，这里按集合断言
                assert {quiz["question"] for quiz in body["quizzes"]} == {
                    "第一道题",
                    "第二道题",
                }
                # 作答前不给答案
                assert all("correct_answer" not in quiz for quiz in body["quizzes"])
                assert set(body["stats"]) == {
                    "total",
                    "attempted",
                    "correct",
                    "accuracy",
                    # Q5c：「还在判」与「没判出来」是两个数，界面分别显示
                    "judging",
                    "unjudged",
                }
                assert body["stats"] == {
                    "total": 2,
                    "attempted": 0,
                    "correct": 0,
                    "accuracy": 0.0,
                    # 一道没答，也就没有「判卷中 / 未判」的题（Q4 / Q5c）
                    "judging": 0,
                    "unjudged": 0,
                }
                # 没有按资料出题的卡没有知识点：返回空数组而不是缺字段
                assert body["knowledge_points"] == []
                assert all(
                    quiz["knowledge_point_id"] is None for quiz in body["quizzes"]
                )

                # 别人的套卡：404（不区分「存在但无权」）
                denied = await client.get(
                    f"/api/quiz-sets/{created['id']}",
                    headers=headers_for(unique_user("t_qsa_other")),
                )
                assert denied.status_code == 404, denied.text
        finally:
            await cleanup_user(db, user)


@pytest.mark.asyncio
async def test_detail_returns_latest_attempt_per_quiz(no_worker, monkeypatch, tmp_path):
    """详情要回显「这题答过没有」：答过的题带最新一次作答摘要，没答过的是 null。

    回归：详情原来只回 id/question/difficulty/options，页面刷新后作答状态全丢，
    库里有记录却重新出现答题表单（用户报告的现象）。
    同一题答两次只认最后一次，attempt 1 不能盖住 attempt 2。
    """
    from datetime import datetime, timedelta, timezone

    from sqlalchemy import text

    user = unique_user("t_qsa_attempt")
    async with make_db() as db:
        try:
            async with make_client(monkeypatch, db, tmp_path / "store") as (client, *_):
                headers = headers_for(user)
                notebook_id = await _create_notebook(client, headers)
                created = (await _create_set(client, headers, notebook_id)).json()

                answered_quiz = uuid.uuid4()
                untouched_quiz = uuid.uuid4()
                # 时间写死成本机常量：既保证 attempt 2 晚于 attempt 1，也不让服务器钟参与排序
                first_at = datetime(2026, 11, 25, 10, 0, tzinfo=timezone.utc)

                async with db() as session:
                    for slot, (quiz_id, question) in enumerate(
                        (
                            (answered_quiz, "答过的题"),
                            (untouched_quiz, "没答过的题"),
                        )
                    ):
                        await session.execute(
                            text(
                                """
                                INSERT INTO quizzes (id, set_id, slot, question, correct_answer, difficulty, quiz_type)
                                VALUES (:id, :set_id, :slot, :q, '标准答案', 'medium', 'fill_blank')
                                """
                            ),
                            {
                                "id": quiz_id,
                                "set_id": uuid.UUID(created["id"]),
                                "slot": slot,
                                "q": question,
                            },
                        )

                    for attempt, answer, is_correct, verdict in (
                        (1, "错答案", False, "incorrect"),
                        (2, "对答案", True, "correct"),
                    ):
                        await session.execute(
                            text(
                                """
                                INSERT INTO user_quiz_history
                                    (id, quiz_id, set_id, user_id, notebook_id, user_answer,
                                     correct_answer, is_correct, judge_verdict,
                                     time_spent_seconds, attempt_number, created_at)
                                VALUES (:id, :quiz_id, :set_id, :user_id, :notebook_id,
                                        :answer, '标准答案', :is_correct, :verdict, 3,
                                        :attempt, :created_at)
                                """
                            ),
                            {
                                "id": uuid.uuid4(),
                                "quiz_id": answered_quiz,
                                "set_id": uuid.UUID(created["id"]),
                                "user_id": user,
                                "notebook_id": uuid.UUID(notebook_id),
                                "answer": answer,
                                "is_correct": is_correct,
                                "verdict": verdict,
                                "attempt": attempt,
                                "created_at": first_at + timedelta(minutes=attempt),
                            },
                        )
                    await session.commit()

                detail = await client.get(
                    f"/api/quiz-sets/{created['id']}", headers=headers
                )
                assert detail.status_code == 200, detail.text
                by_id = {quiz["id"]: quiz for quiz in detail.json()["quizzes"]}

                # 已作答：最新一次（attempt 2）的摘要，判卷三档一起带回来
                latest = by_id[str(answered_quiz)]["latest_attempt"]
                assert latest is not None
                assert set(latest) == {
                    "user_answer",
                    "correct_answer",
                    "is_correct",
                    # Q5b 补的三项：前端 api/quiz-sets.ts 早就在读它们
                    "judge_status",
                    "judge_verdict",
                    "judge_reason",
                    "attempt_number",
                    "created_at",
                    # Q5c：滞留判据由后端算，前端只读（不自己算第二份）
                    "stale",
                }
                assert latest["user_answer"] == "对答案"
                assert latest["is_correct"] is True
                assert latest["judge_status"] == "done"
                assert latest["judge_verdict"] == "correct"
                # 判对的填空**不给**参考答案（Q5b §1.1）：库里存着，读侧按 verdict 摘掉
                assert latest["correct_answer"] is None
                assert latest["attempt_number"] == 2
                assert latest["created_at"].startswith("2026-11-25T10:02")

                # 没作答：null（前端据此渲染答题表单）
                assert by_id[str(untouched_quiz)]["latest_attempt"] is None

                # 与按套统计同一口径：只算了这一道
                assert detail.json()["stats"] == {
                    "total": 2,
                    "attempted": 1,
                    "correct": 1,
                    "accuracy": 1.0,
                    # 这一次作答判完了，没有判卷中 / 未判的题（Q4 / Q5c 的那两格）
                    "judging": 0,
                    "unjudged": 0,
                }
        finally:
            await cleanup_user(db, user)


@pytest.mark.asyncio
async def test_detail_returns_slot_matching_quiz_type_rotation(
    no_worker, monkeypatch, tmp_path
):
    """详情每题带 `slot`，且它就是题型轮转的那把尺子。

    「题型按**绝对 slot** 取模」（`allowed[slot % len(allowed)]`）决定了每道题的
    题型，但详情原来不返回 slot，API 层根本没法取证「这两道题为什么一个选择一个
    填空」。这里按真实轮转规则反推：`slot % len(quiz_types)` 决定题型，选择题有
    options、填空题没有（题型不落列，从 options 推）。
    """
    from sqlalchemy import text

    user = unique_user("t_qsa_slot")
    async with make_db() as db:
        try:
            async with make_client(monkeypatch, db, tmp_path / "store") as (client, *_):
                headers = headers_for(user)
                notebook_id = await _create_notebook(client, headers)
                created = (
                    await _create_set(
                        client,
                        headers,
                        notebook_id,
                        requested_count=4,
                        quiz_types=["single_choice", "fill_blank"],
                    )
                ).json()

                # 造 4 道题：偶数位是选择题（有选项），奇数位是填空题（options 为 NULL），
                # 与 worker 按 slot 轮转落库的形状一致
                async with db() as session:
                    for slot in range(4):
                        options_sql = (
                            "'[\"A\", \"B\", \"C\", \"D\"]'::jsonb"
                            if slot % 2 == 0
                            else "NULL"
                        )
                        await session.execute(
                            text(
                                f"""
                                INSERT INTO quizzes
                                    (id, set_id, slot, question, correct_answer,
                                     difficulty, options, quiz_type)
                                VALUES (:id, :set_id, :slot, :q, '答案', 'medium',
                                        {options_sql}, :quiz_type)
                                """
                            ),
                            {
                                "id": uuid.uuid4(),
                                "set_id": uuid.UUID(created["id"]),
                                "slot": slot,
                                "q": f"第 {slot + 1} 题",
                                "quiz_type": (
                                    "single_choice" if slot % 2 == 0 else "fill_blank"
                                ),
                            },
                        )
                    await session.commit()

                detail = await client.get(
                    f"/api/quiz-sets/{created['id']}", headers=headers
                )
                assert detail.status_code == 200, detail.text
                quizzes = detail.json()["quizzes"]

                # slot 是本套的绝对位置：0 … n-1 一个不缺、一个不重
                assert sorted(quiz["slot"] for quiz in quizzes) == [0, 1, 2, 3]

                # 题型轮转：slot % len(quiz_types) 决定题型，卷面表现就是有没有选项
                allowed = await fetch_scalar(
                    db,
                    "SELECT quiz_types FROM quiz_sets WHERE id = :id",
                    {"id": uuid.UUID(created["id"])},
                )
                assert list(allowed) == ["single_choice", "fill_blank"]
                for quiz in quizzes:
                    quiz_type = allowed[quiz["slot"] % len(allowed)]
                    has_options = quiz["options"] is not None
                    assert has_options is (quiz_type == "single_choice"), quiz
                    # 落库那一列（迁移 030）与轮转算出来的必须一致：界面按这一列选
                    # 控件，两者漂移就是「选择题渲染成填空框」
                    assert quiz["quiz_type"] == quiz_type, quiz
        finally:
            await cleanup_user(db, user)


@pytest.mark.asyncio
async def test_stats_is_projection_of_latest_attempts(no_worker, monkeypatch, tmp_path):
    """stats 与题目列表同源：统计里的每个数都能在 latest_attempt 里逐条数出来。

    回归：统计原来自己发一条 DISTINCT ON，与 `latest_attempt` 各写一份「每题最后
    一次作答」，改一处忘一处就会出现「统计说已做 1，题目却显示未答」。这里除了
    核对数字，还把 stats 拿去和同一响应里的 latest_attempt 对账：谁再把口径拆成
    两套，这条就挂。

    **对账成立的前提是这批作答全部判完了**（Q5c）：异步判卷之后，统计吃的是
    「最后一次已判的作答」（done 投影），卡片吃的是「最后一次作答（任意状态）」。
    两者在同一批数据上重合，正是这条用例的造数（没有 pending 行）；一旦有 pending，
    `attempted` 会故意不跟卡片走（口径不因「正在判」而波动），那条契约在
    `tests/test_q5c_async_judge.py` 的 #9 里单独钉。
    """
    from datetime import datetime, timedelta, timezone

    from sqlalchemy import text

    user = unique_user("t_qsa_consistency")
    async with make_db() as db:
        try:
            async with make_client(monkeypatch, db, tmp_path / "store") as (client, *_):
                headers = headers_for(user)
                notebook_id = await _create_notebook(client, headers)
                created = (await _create_set(client, headers, notebook_id)).json()

                answered_thrice = uuid.uuid4()
                answered_once = uuid.uuid4()
                untouched = uuid.uuid4()
                base = datetime(2026, 11, 25, 10, 0, tzinfo=timezone.utc)

                async with db() as session:
                    for slot, (quiz_id, question) in enumerate(
                        (
                            (answered_thrice, "答三次的题"),
                            (answered_once, "答一次的题"),
                            (untouched, "没答过的题"),
                        )
                    ):
                        await session.execute(
                            text(
                                """
                                INSERT INTO quizzes (id, set_id, slot, question, correct_answer, difficulty, quiz_type)
                                VALUES (:id, :set_id, :slot, :q, '标准答案', 'medium', 'fill_blank')
                                """
                            ),
                            {
                                "id": quiz_id,
                                "set_id": uuid.UUID(created["id"]),
                                "slot": slot,
                                "q": question,
                            },
                        )

                    # 第 1 题：错、错、对（只认第三次）；第 2 题：一次答对；第 3 题没答
                    attempts = (
                        (answered_thrice, 1, "错答案", False),
                        (answered_thrice, 2, "又错", False),
                        (answered_thrice, 3, "对答案", True),
                        (answered_once, 1, "对答案", True),
                    )
                    for index, (quiz_id, attempt, answer, is_correct) in enumerate(attempts):
                        await session.execute(
                            text(
                                """
                                INSERT INTO user_quiz_history
                                    (id, quiz_id, set_id, user_id, notebook_id, user_answer,
                                     correct_answer, is_correct, time_spent_seconds,
                                     attempt_number, created_at)
                                VALUES (:id, :quiz_id, :set_id, :user_id, :notebook_id,
                                        :answer, '标准答案', :is_correct, 3, :attempt,
                                        :created_at)
                                """
                            ),
                            {
                                "id": uuid.uuid4(),
                                "quiz_id": quiz_id,
                                "set_id": uuid.UUID(created["id"]),
                                "user_id": user,
                                "notebook_id": uuid.UUID(notebook_id),
                                "answer": answer,
                                "is_correct": is_correct,
                                "attempt": attempt,
                                "created_at": base + timedelta(minutes=index),
                            },
                        )
                    await session.commit()

                detail = await client.get(
                    f"/api/quiz-sets/{created['id']}", headers=headers
                )
                assert detail.status_code == 200, detail.text
                body = detail.json()
                by_id = {quiz["id"]: quiz for quiz in body["quizzes"]}

                # 四个数：3 道题，2 道答过且最后一次都对
                stats = body["stats"]
                assert stats == {
                    "total": 3,
                    "attempted": 2,
                    "correct": 2,
                    "accuracy": 1.0,
                    # 四条作答都判完了；判卷中与未判两格都是 0，且都不进分母
                    "judging": 0,
                    "unjudged": 0,
                }

                # 同一响应里的题目：第 1 题认第三次，第 3 题没有作答
                assert by_id[str(answered_thrice)]["latest_attempt"]["attempt_number"] == 3
                assert by_id[str(answered_thrice)]["latest_attempt"]["is_correct"] is True
                assert by_id[str(untouched)]["latest_attempt"] is None

                # 对账：stats 必须是 latest_attempt 的投影，而不是另一套口径
                latests = [quiz["latest_attempt"] for quiz in body["quizzes"]]
                assert (
                    sum(1 for latest in latests if latest is not None)
                    == stats["attempted"]
                )
                assert (
                    sum(
                        1
                        for latest in latests
                        if latest is not None and latest["is_correct"]
                    )
                    == stats["correct"]
                )
        finally:
            await cleanup_user(db, user)


# --------------------------------------------------------------------------
# 改名 / 补全 / 重练 / 删除
# --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_rename_returns_entity(no_worker, monkeypatch, tmp_path):
    """PATCH 改标题 → 200 + 实体；空标题 400。"""
    user = unique_user("t_qsa_rename")
    async with make_db() as db:
        try:
            async with make_client(monkeypatch, db, tmp_path / "store") as (client, *_):
                headers = headers_for(user)
                notebook_id = await _create_notebook(client, headers)
                created = (await _create_set(client, headers, notebook_id)).json()

                renamed = await client.patch(
                    f"/api/quiz-sets/{created['id']}",
                    json={"title": "  期末冲刺  "},
                    headers=headers,
                )
                assert renamed.status_code == 200, renamed.text
                assert renamed.json()["title"] == "期末冲刺"
                assert renamed.json()["status"] == "pending"

                blank = await client.patch(
                    f"/api/quiz-sets/{created['id']}",
                    json={"title": "   "},
                    headers=headers,
                )
                assert blank.status_code == 400, blank.text
        finally:
            await cleanup_user(db, user)


@pytest.mark.asyncio
async def test_fill_failures_accepts_retryable_states_only(
    no_worker, monkeypatch, tmp_path
):
    """partial / failed / interrupted 能补全（前端的「补全」与「重试」都打这里）；
    pending / completed → 400。接口只做受理：返回实体还是原状态，推成 running 靠 worker。
    """
    from services.quiz_set_service import QuizSetService

    user = unique_user("t_qsa_fill")
    async with make_db() as db:
        try:
            async with make_client(monkeypatch, db, tmp_path / "store") as (client, *_):
                headers = headers_for(user)
                notebook_id = await _create_notebook(client, headers)
                sets = QuizSetService(session_factory=db)

                async def _new_set(**overrides) -> dict:
                    return (await _create_set(client, headers, notebook_id, **overrides)).json()

                # pending：还没开始跑，没有「失败的题」可补
                pending = await _new_set()
                resp = await client.post(
                    f"/api/quiz-sets/{pending['id']}/fill-failures", headers=headers
                )
                assert resp.status_code == 400, resp.text

                # 三种可补状态
                for state, generated in (
                    ("partial", 1),
                    ("failed", 0),
                    ("interrupted", 0),
                ):
                    created = await _new_set()
                    claim = await sets.claim(
                        created["id"],
                        owner="test:1:aaaaaaaa",
                        lease_seconds=60,
                        auto_retry_limit=1,
                    )
                    # 终态按产物行数判（R3）：partial 要真有题，failed 才是一道没有
                    if generated:
                        await execute(
                            db,
                            "INSERT INTO quizzes (id, set_id, slot, question, "
                            "correct_answer, difficulty, quiz_type) VALUES "
                            "(:id, :set_id, 0, '半套里的题', '答案', 'medium', 'fill_blank')",
                            {"id": uuid.uuid4(), "set_id": uuid.UUID(created["id"])},
                        )
                    await sets.finish(
                        created["id"],
                        error_message="上次生成中断" if state == "interrupted" else None,
                        lease_token=claim["lease_token"],
                    )
                    if state == "interrupted":
                        await sets.transition(
                            created["id"], ("partial", "failed"), "interrupted"
                        )
                    resp = await client.post(
                        f"/api/quiz-sets/{created['id']}/fill-failures", headers=headers
                    )
                    assert resp.status_code == 200, resp.text
                    assert resp.json()["id"] == created["id"]

                # completed：题都出成了，没什么可补
                done = await _new_set(requested_count=1)
                done_claim = await sets.claim(
                    done["id"], owner="test:1:aaaaaaaa", lease_seconds=60,
                    auto_retry_limit=1,
                )
                await execute(
                    db,
                    "INSERT INTO quizzes (id, set_id, slot, question, "
                    "correct_answer, difficulty, quiz_type) VALUES "
                    "(:id, :set_id, 0, '唯一的一题', '答案', 'medium', 'fill_blank')",
                    {"id": uuid.uuid4(), "set_id": uuid.UUID(done["id"])},
                )
                await sets.finish(
                    done["id"], lease_token=done_claim["lease_token"]
                )
                resp = await client.post(
                    f"/api/quiz-sets/{done['id']}/fill-failures", headers=headers
                )
                assert resp.status_code == 400, resp.text
        finally:
            await cleanup_user(db, user)


@pytest.mark.asyncio
async def test_duplicate_returns_new_entity_without_llm(
    monkeypatch, tmp_path
):
    """重练 → 201 + **新建的套卡实体**（前端直接 unshift 成新卡）。"""

    def _boom(*args, **kwargs):  # noqa: ARG001
        raise AssertionError("重练不允许调用 LLM")

    from services import quiz_generation_service as module

    monkeypatch.setattr(module, "get_chat_client", _boom)

    user = unique_user("t_qsa_dup")
    async with make_db() as db:
        try:
            async with make_client(monkeypatch, db, tmp_path / "store") as (client, *_):
                headers = headers_for(user)
                notebook_id = await _create_notebook(client, headers)
                created = (
                    await _create_set(client, headers, notebook_id, requested_count=2)
                ).json()

                from sqlalchemy import text

                async with db() as session:
                    for slot, question in enumerate(("第一道题", "第二道题")):
                        await session.execute(
                            text(
                                """
                                INSERT INTO quizzes (id, set_id, slot, question, correct_answer, quiz_type)
                                VALUES (:id, :set_id, :slot, :q, '答案', 'fill_blank')
                                """
                            ),
                            {
                                "id": uuid.uuid4(),
                                "set_id": uuid.UUID(created["id"]),
                                "slot": slot,
                                "q": question,
                            },
                        )
                    await session.commit()

                dup = await client.post(
                    f"/api/quiz-sets/{created['id']}/duplicate", headers=headers
                )
                assert dup.status_code == 201, dup.text
                body = dup.json()
                # 响应体是**实体本身**，不是 {set: ...}
                assert body["id"] != created["id"]
                assert body["origin"] == "cloned"
                assert body["status"] == "completed"
                assert body["title"].endswith("（重练）")
                assert body["requested_count"] == body["generated_count"] == 2
                assert body["auto_retries_used"] == 0

                # 新套里真有那两道题
                assert await fetch_scalar(
                    db,
                    "SELECT COUNT(*) FROM quizzes WHERE set_id = :id",
                    {"id": uuid.UUID(body["id"])},
                ) == 2
        finally:
            await cleanup_user(db, user)


@pytest.mark.asyncio
async def test_delete_returns_204_and_cascades(no_worker, monkeypatch, tmp_path):
    """DELETE → 204；题目跟着删，别人的套卡删不到（404）。"""
    user = unique_user("t_qsa_del")
    other = unique_user("t_qsa_del_o")
    async with make_db() as db:
        try:
            async with make_client(monkeypatch, db, tmp_path / "store") as (client, *_):
                headers = headers_for(user)
                notebook_id = await _create_notebook(client, headers)
                created = (
                    await _create_set(client, headers, notebook_id, requested_count=1)
                ).json()

                from sqlalchemy import text

                async with db() as session:
                    await session.execute(
                        text(
                            """
                            INSERT INTO quizzes (id, set_id, slot, question, correct_answer, quiz_type)
                            VALUES (:id, :set_id, 0, '题', '答案', 'fill_blank')
                            """
                        ),
                        {"id": uuid.uuid4(), "set_id": uuid.UUID(created["id"])},
                    )
                    await session.commit()

                denied = await client.delete(
                    f"/api/quiz-sets/{created['id']}", headers=headers_for(other)
                )
                assert denied.status_code == 404, denied.text

                deleted = await client.delete(
                    f"/api/quiz-sets/{created['id']}", headers=headers
                )
                assert deleted.status_code == 204, deleted.text
                assert await fetch_scalar(
                    db,
                    "SELECT COUNT(*) FROM quiz_sets WHERE id = :id",
                    {"id": uuid.UUID(created["id"])},
                ) == 0
                assert await fetch_scalar(
                    db,
                    "SELECT COUNT(*) FROM quizzes WHERE set_id = :id",
                    {"id": uuid.UUID(created["id"])},
                ) == 0
        finally:
            await cleanup_user(db, user)
            await cleanup_user(db, other)
