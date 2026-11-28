"""B 阶段题目集：表结构 + 提交/统计/权限的集成测试（真实 PostgreSQL）。

验收对应（原 B 阶段题目集规格（已随 016 迁移废弃））：
- 迁移后 4 张表、difficulty 列、索引、CHECK 约束都在；
- 同一题提交 3 次，attempt_number 依次 1/2/3；
- 统计用「每题最后一次尝试」：先错后对 → 该题算对，unique_quizzes 不重复计数；
- 权限：别人的笔记本不能提交，/user/quiz-history 忽略 ?user_id 参数。

数据库不可达时整个模块 skip。
"""

import uuid

import pytest

from notebook_test_utils import (
    cleanup_user,
    db_available,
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
        not db_available(), reason="需要真实 PostgreSQL（验证 DDL、FK、统计窗口函数）"
    ),
]


async def _create_notebook(client, headers, title="题目集测试") -> str:
    resp = await client.post("/api/notebooks", json={"title": title}, headers=headers)
    assert resp.status_code == 200, resp.text
    return resp.json()["notebook_id"]


async def _insert_quiz(
    db,
    notebook_id: str,
    user: str,
    question: str,
    answer: str,
    difficulty="medium",
    source="material",
) -> str:
    """造一道题：016 之后题目必须挂在套卡上，所以先建一张已完成的套卡再挂题。

    题型固定 `single_choice`：这批用例验的是作答次数 / 统计口径 / 越权，它们都靠
    「提交当场就判出对错」才成立；填空题现在过模型（`test_fill_blank_judge.py`），
    用它当「一道简单的题」会顺带调一次真模型。
    """
    set_id = uuid.uuid4()
    quiz_id = uuid.uuid4()
    async with db() as session:
        from sqlalchemy import text

        await session.execute(
            text(
                """
                INSERT INTO quiz_sets (
                    id, notebook_id, user_id, title, source, difficulty,
                    requested_count, generated_count, failed_count, status, origin
                )
                VALUES (
                    :set_id, :nb, :uid, '测试套卡', :source, :d,
                    1, 1, 0, 'completed', 'generated'
                )
                """
            ),
            {
                "set_id": set_id,
                "nb": uuid.UUID(notebook_id),
                "uid": user,
                "source": source,
                "d": difficulty,
            },
        )
        await session.execute(
            text(
                """
                INSERT INTO quizzes (id, set_id, slot, question, correct_answer, difficulty, quiz_type)
                VALUES (:id, :set_id, 0, :q, :a, :d, 'single_choice')
                """
            ),
            {"id": quiz_id, "set_id": set_id, "q": question, "a": answer, "d": difficulty},
        )
        await session.commit()
    return str(quiz_id)


async def _submit(client, headers, notebook_id, quiz_id, answer, seconds=30, quiz_type="material_quiz"):
    return await client.post(
        f"/api/notebooks/{notebook_id}/quizzes/{quiz_id}/submit?quiz_type={quiz_type}",
        json={"user_answer": answer, "time_spent_seconds": seconds},
        headers=headers,
    )


@pytest.mark.asyncio
async def test_schema_objects_exist():
    """016 之后：新表在、旧表与旧列也还在、历史行只能指向一道题。"""
    async with make_db() as db:
        # 新结构
        tables = await fetch_scalar(
            db,
            """
            SELECT COUNT(*) FROM pg_tables
            WHERE schemaname = 'public'
              AND tablename IN ('quiz_sets', 'quizzes')
            """,
        )
        assert tables == 2, f"缺少新表，只有 {tables} 张"

        # 016 是纯加法：旧表与旧的两列必须还在（017 才清理）
        legacy = await fetch_scalar(
            db,
            """
            SELECT COUNT(*) FROM pg_tables
            WHERE schemaname = 'public'
              AND tablename IN ('material_quiz', 'past_exam_quiz', 'quiz_generation_job')
            """,
        )
        assert legacy == 3, "016 不许删旧表"

        for column in ("quiz_id", "set_id", "material_quiz_id", "past_exam_quiz_id"):
            has_col = await fetch_scalar(
                db,
                """
                SELECT COUNT(*) FROM information_schema.columns
                WHERE table_name = 'user_quiz_history' AND column_name = :c
                """,
                {"c": column},
            )
            assert has_col == 1, f"user_quiz_history 缺 {column} 列"

        has_col = await fetch_scalar(
            db,
            """
            SELECT COUNT(*) FROM information_schema.columns
            WHERE table_name = 'quizzes' AND column_name = 'set_id'
            """,
        )
        assert has_col == 1, "quizzes 缺 set_id 列"

        # 「三者至少有一个」：两个旧 FK 同时给值必须被数据库拒绝
        bad = None
        try:
            await execute(
                db,
                """
                INSERT INTO user_quiz_history
                  (id, material_quiz_id, past_exam_quiz_id, user_id, notebook_id,
                   user_answer, correct_answer, is_correct, time_spent_seconds,
                   attempt_number, created_at)
                VALUES (:id, :m, :m, 'x', :nb, 'a', 'b', false, 1, 1, now())
                """,
                {"id": uuid.uuid4(), "m": uuid.uuid4(), "nb": uuid.uuid4()},
            )
        except Exception as exc:  # noqa: BLE001 —— 只关心「数据库拒绝」
            bad = exc
        assert bad is not None, "material_quiz_id 与 past_exam_quiz_id 同时非空应被 CHECK 拒绝"


@pytest.mark.asyncio
async def test_attempt_number_increments_and_last_attempt_wins(monkeypatch, tmp_path):
    """同一题做 3 次：attempt_number 1/2/3，统计只认最后一次（先错后对 → 算对）。"""
    user = unique_user("t_quiz")
    store = tmp_path / "store"
    async with make_db() as db:
        try:
            async with make_client(monkeypatch, db, store) as (client, _nb, _fs, _stub):
                headers = headers_for(user)
                notebook_id = await _create_notebook(client, headers)
                quiz_id = await _insert_quiz(db, notebook_id, user, "LL(1) 的判定条件？", "无左递归且无公共左因子")

                first = await _submit(client, headers, notebook_id, quiz_id, "不知道")
                assert first.status_code == 200, first.text
                assert first.json()["attempt_number"] == 1
                assert first.json()["is_correct"] is False

                second = await _submit(client, headers, notebook_id, quiz_id, "还是不知道")
                assert second.status_code == 200, second.text
                assert second.json()["attempt_number"] == 2

                third = await _submit(client, headers, notebook_id, quiz_id, "无左递归且无公共左因子")
                assert third.status_code == 200, third.text
                assert third.json()["attempt_number"] == 3
                assert third.json()["is_correct"] is True
                # 提交后才回答案；quiz 里带得出类型
                assert third.json()["quiz"]["type"] == "material_quiz"
                assert third.json()["correct_answer"] == "无左递归且无公共左因子"

                # 数据库里真的有 3 条
                rows = await fetch_scalar(
                    db,
                    "SELECT COUNT(*) FROM user_quiz_history WHERE quiz_id = :q",
                    {"q": uuid.UUID(quiz_id)},
                )
                assert rows == 3

                # 统计：3 条记录 / 1 道题 / 该题算对（最后一次对了）
                history = await client.get("/api/user/quiz-history", headers=headers)
                assert history.status_code == 200, history.text
                summary = history.json()["summary"]
                assert summary["total_attempts"] == 3
                assert summary["unique_quizzes"] == 1
                assert summary["total_correct"] == 1
                assert summary["overall_accuracy"] == 1.0
                assert summary["by_difficulty"]["medium"]["unique_quizzes"] == 1

                # 历史里三条都返回，前端才有得展开
                assert len(history.json()["history"]) == 3

                # 旧列表接口现在读 quizzes + quiz_sets，形状不变（quiz_type 由
                # 套卡的 source 推导），前端产物区照旧能用
                listed = await client.get(
                    f"/api/quizzes?notebook_id={notebook_id}&difficulty=medium",
                    headers=headers,
                )
                assert listed.status_code == 200, listed.text
                items = listed.json()["quizzes"]
                assert [item["id"] for item in items] == [quiz_id]
                assert items[0]["quiz_type"] == "material_quiz"
                assert items[0]["question"] == "LL(1) 的判定条件？"
                assert listed.json()["pagination"]["total"] == 1
        finally:
            await cleanup_user(db, user)


@pytest.mark.asyncio
async def test_history_summary_is_one_aggregate_of_latest_attempts(monkeypatch, tmp_path):
    """整体统计与按难度统计必须是同一批「每题最后一次」，逐项对得上。

    回归：这两块以前各写一份「每题最后一次」（DISTINCT ON 一份、ROW_NUMBER 一份），
    改一处忘一处就会出现「整体说 2 道题答对、按难度加起来只有 1 道」。这里造 5 条
    记录覆盖两种情况（同一题做多次、跨难度），再拿 summary 和同一响应里的 history
    对账：口径一旦被拆开，这三条断言必有一条挂。
    """
    from datetime import datetime, timedelta, timezone

    user = unique_user("t_quiz_summary")
    async with make_db() as db:
        try:
            async with make_client(monkeypatch, db, tmp_path / "store") as (
                client,
                _nb,
                _fs,
                _stub,
            ):
                headers = headers_for(user)
                notebook_id = await _create_notebook(client, headers)

                easy = await _insert_quiz(
                    db, notebook_id, user, "入栈出栈顺序？", "ABC", difficulty="easy"
                )
                medium = await _insert_quiz(
                    db, notebook_id, user, "LL(1) 判定条件？", "无冲突", difficulty="medium"
                )
                hard = await _insert_quiz(
                    db, notebook_id, user, "LR(1) 与 SLR(1) 的区别？", "向前看符集合", difficulty="hard"
                )

                base = datetime(2026, 11, 25, 9, 0, tzinfo=timezone.utc)
                # (题、第几次、答案、对错、几分钟后)：
                # easy 先错后对（算对）、medium 先对后错（算错）、hard 只答一次（算对）
                attempts = (
                    (easy, 1, "错的", False, 0),
                    (easy, 2, "ABC", True, 1),
                    (medium, 1, "无冲突", True, 2),
                    (medium, 2, "有冲突", False, 3),
                    (hard, 1, "向前看符集合", True, 4),
                )
                for quiz_id, attempt_number, answer, is_correct, minutes in attempts:
                    # set_id 从 quizzes 取：016 之后历史行按题挂套卡，测试不必自己拼
                    await execute(
                        db,
                        """
                        INSERT INTO user_quiz_history
                            (id, quiz_id, set_id, user_id, notebook_id, user_answer,
                             correct_answer, is_correct, time_spent_seconds,
                             attempt_number, created_at)
                        SELECT :id, q.id, q.set_id, :user_id, :nb, :answer,
                               q.correct_answer, :is_correct, 5, :attempt_number,
                               :created_at
                        FROM quizzes q
                        WHERE q.id = :quiz_id
                        """,
                        {
                            "id": uuid.uuid4(),
                            "quiz_id": uuid.UUID(quiz_id),
                            "user_id": user,
                            "nb": uuid.UUID(notebook_id),
                            "answer": answer,
                            "is_correct": is_correct,
                            "attempt_number": attempt_number,
                            "created_at": base + timedelta(minutes=minutes),
                        },
                    )

                resp = await client.get("/api/user/quiz-history", headers=headers)
                assert resp.status_code == 200, resp.text
                body = resp.json()
                summary = body["summary"]

                # 整体：5 条记录 / 3 道题 / 最后一次答对的是 2 道
                assert summary["total_attempts"] == 5
                assert summary["unique_quizzes"] == 3
                assert summary["total_correct"] == 2
                assert summary["overall_accuracy"] == 0.667

                # 按难度：同一题做两次只算 1 道题，但记录数照报（前端要显示 2 条）
                assert summary["by_difficulty"] == {
                    "easy": {
                        "total_attempts": 2,
                        "unique_quizzes": 1,
                        "correct": 1,
                        "accuracy": 1.0,
                    },
                    "medium": {
                        "total_attempts": 2,
                        "unique_quizzes": 1,
                        "correct": 0,
                        "accuracy": 0.0,
                    },
                    "hard": {
                        "total_attempts": 1,
                        "unique_quizzes": 1,
                        "correct": 1,
                        "accuracy": 1.0,
                    },
                }

                # 对账：整体 == 按难度求和，记录数 == 列表长度 == 分页 total
                by_difficulty = summary["by_difficulty"]
                assert summary["total_attempts"] == len(body["history"])
                assert summary["total_attempts"] == body["pagination"]["total"]
                assert summary["unique_quizzes"] == sum(
                    item["unique_quizzes"] for item in by_difficulty.values()
                )
                assert summary["total_correct"] == sum(
                    item["correct"] for item in by_difficulty.values()
                )
                assert summary["total_attempts"] == sum(
                    item["total_attempts"] for item in by_difficulty.values()
                )
        finally:
            await cleanup_user(db, user)


@pytest.mark.asyncio
async def test_deprecated_generation_job_forwards_to_quiz_sets(monkeypatch, tmp_path):
    """弃用的生成任务端点：内部转发成一张 pending 套卡，响应形状不变。

    job_id 现在就是套卡 id；状态按旧词表映射；别人的卡读不到。
    不在这里触发真实生成（会调 LLM + GLM，联网且慢），把 worker 的
    process_quiz_set 换成空实现：本用例验的是「受理与查询」这段，
    生成逻辑由 worker 自己的用例覆盖。
    """
    owner = unique_user("t_quiz_j")
    intruder = unique_user("t_quiz_ji")
    store = tmp_path / "store"

    from workers import quiz_generation_worker

    async def _noop(set_id: str) -> None:  # noqa: ARG001 —— 只关心「不被调度」
        return None

    monkeypatch.setattr(quiz_generation_worker, "process_quiz_set", _noop)

    async with make_db() as db:
        try:
            async with make_client(monkeypatch, db, store) as (client, _nb, _fs, _stub):
                owner_headers = headers_for(owner)
                intruder_headers = headers_for(intruder)
                notebook_id = await _create_notebook(client, owner_headers)

                created = await client.post(
                    f"/api/notebooks/{notebook_id}/quizzes/generate-job",
                    json={
                        "count": 3,
                        "difficulty": "medium",
                        "quiz_type": "material_quiz",
                    },
                    headers=owner_headers,
                )
                assert created.status_code == 200, created.text
                job_id = created.json()["job_id"]
                assert created.json()["status"] == "pending"

                # 真落库了：落在 quiz_sets 上（旧 quiz_generation_job 不再被写）
                rows = await fetch_scalar(
                    db,
                    "SELECT COUNT(*) FROM quiz_sets WHERE id = :id",
                    {"id": uuid.UUID(job_id)},
                )
                assert rows == 1
                pending = await fetch_scalar(
                    db,
                    """
                    SELECT COUNT(*) FROM quiz_sets
                    WHERE id = :id AND status = 'pending'
                      AND requested_count = 3 AND generated_count = 0
                      AND source = 'material' AND difficulty IS NULL
                    """,
                    {"id": uuid.UUID(job_id)},
                )
                assert pending == 1

                # 查状态：还是 pending，进度按请求量初始化，题目列表为空
                status = await client.get(
                    f"/api/notebooks/{notebook_id}/quizzes/generate-job/{job_id}",
                    headers=owner_headers,
                )
                assert status.status_code == 200, status.text
                body = status.json()
                assert body["job_id"] == job_id
                assert body["status"] == "pending"
                assert body["progress"] == {"total": 3, "completed": 0, "failed": 0}
                assert body["quizzes"] == []
                assert body["created_at"]
                assert body["completed_at"] is None

                # 别人的卡：即使知道 id 也读不到（404，不区分「存在但无权」）
                denied = await client.get(
                    f"/api/notebooks/{notebook_id}/quizzes/generate-job/{job_id}",
                    headers=intruder_headers,
                )
                assert denied.status_code == 404, denied.text

                # 不存在的 job 与不存在的笔记本同口径
                missing = await client.get(
                    f"/api/notebooks/{notebook_id}/quizzes/generate-job/{uuid.uuid4()}",
                    headers=owner_headers,
                )
                assert missing.status_code == 404, missing.text
        finally:
            await cleanup_user(db, owner)
            await cleanup_user(db, intruder)


@pytest.mark.asyncio
async def test_other_user_cannot_submit_or_read_history(monkeypatch, tmp_path):
    """别人的笔记本不能提交；/user/quiz-history 忽略 ?user_id，看不到他人数据。"""
    owner = unique_user("t_quiz_o")
    intruder = unique_user("t_quiz_i")
    store = tmp_path / "store"
    async with make_db() as db:
        try:
            async with make_client(monkeypatch, db, store) as (client, _nb, _fs, _stub):
                owner_headers = headers_for(owner)
                intruder_headers = headers_for(intruder)

                notebook_id = await _create_notebook(client, owner_headers)
                quiz_id = await _insert_quiz(db, notebook_id, owner, "LR(0) 有冲突怎么办？", "用 SLR(1) 或 LR(1)")

                ok = await _submit(client, owner_headers, notebook_id, quiz_id, "用 SLR(1) 或 LR(1)")
                assert ok.status_code == 200, ok.text

                denied = await _submit(client, intruder_headers, notebook_id, quiz_id, "随便")
                assert denied.status_code in (403, 404), denied.text

                # 越权读：即使显式传 owner 的 user_id 也只回自己的
                sneaky = await client.get(
                    f"/api/user/quiz-history?user_id={owner}", headers=intruder_headers
                )
                assert sneaky.status_code == 200, sneaky.text
                assert sneaky.json()["history"] == []
                assert sneaky.json()["summary"]["total_attempts"] == 0

                # 越权列题：/quizzes?notebook_id=别人的笔记本 必须 403，不能 500
                # （这里曾 raise 一个不存在的异常名，NameError 被兜成 500）
                listed = await client.get(
                    f"/api/quizzes?notebook_id={notebook_id}", headers=intruder_headers
                )
                assert listed.status_code == 403, listed.text
        finally:
            await cleanup_user(db, owner)
            await cleanup_user(db, intruder)
