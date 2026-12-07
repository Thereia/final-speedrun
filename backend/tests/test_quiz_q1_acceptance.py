
from __future__ import annotations

import json
import re
import uuid

import pytest
from sqlalchemy import text

from notebook_test_utils import (
    cleanup_user,
    fetch_all,
    fetch_scalar,
    headers_for,
    make_client,
    make_db,
    requires_db,
    unique_user,
)

DIM = 2048

CHOICE_OPTIONS = [
    "属性值必须是原子的",
    "任何字段都不能为空",
    "所有字段都是主键",
    "表必须有外键",
]




def _one_hot(index: int) -> str:
    vector = [0.0] * DIM
    vector[index % DIM] = 1.0
    return "[" + ",".join(repr(value) for value in vector) + "]"


async def _notebook(db, user: str, title: str = "Q1 验收") -> str:
    from modules.notebook.service import NotebookService

    return (
        await NotebookService(session_factory=db).create(user_id=user, title=title)
    )["notebook_id"]


async def _seed_file(
    db,
    *,
    user_id: str,
    notebook_id: str,
    filename: str = "讲义.docx",
    category: str = "material",
    chunks=(),
) -> str:
    file_id = uuid.uuid4()
    async with db() as session:
        await session.execute(
            text(
                """
                INSERT INTO files
                    (id, user_id, sha256, original_filename, doc_type, category,
                     file_path, size, created_at)
                VALUES (:id, :user_id, :sha256, :filename, 'docx', :category,
                        '/tmp/q1-acceptance.docx', 1, now() AT TIME ZONE 'UTC')
                """
            ),
            {
                "id": file_id,
                "user_id": user_id,
                "sha256": uuid.uuid4().hex + uuid.uuid4().hex,
                "filename": filename,
                "category": category,
            },
        )
        await session.execute(
            text(
                """
                INSERT INTO notebook_files
                    (id, notebook_id, file_id, display_name, is_enabled, added_at)
                VALUES (:id, :notebook_id, :file_id, NULL, true,
                        now() AT TIME ZONE 'UTC')
                """
            ),
            {
                "id": uuid.uuid4(),
                "notebook_id": uuid.UUID(str(notebook_id)),
                "file_id": file_id,
            },
        )
        for index, chunk in enumerate(chunks):
            embedded = chunk.get("embedded", True)
            await session.execute(
                text(
                    """
                    INSERT INTO chunks
                        (id, file_id, chunk_index, content, embedding, page_number,
                         section_idx, heading_path, created_at)
                    VALUES (:id, :file_id, :chunk_index, :content,
                            CAST(:embedding AS vector), :page, :section, :heading,
                            now() AT TIME ZONE 'UTC')
                    """
                ),
                {
                    "id": uuid.uuid4(),
                    "file_id": file_id,
                    "chunk_index": index,
                    "content": chunk["content"],
                    "embedding": _one_hot(index) if embedded else None,
                    "page": chunk.get("page"),
                    "section": chunk.get("section"),
                    "heading": chunk.get("heading"),
                },
            )
        await session.commit()
    return str(file_id)


def _section_chunks(count: int, per: int = 2, prefix: str = "第") -> list[dict]:
    chunks: list[dict] = []
    for section in range(count):
        for index in range(per):
            chunks.append(
                {
                    "content": f"{prefix}{section}节第{index + 1}段：这里讲考点{section}",
                    "section": section,
                    "heading": f"{prefix}{section}节",
                }
            )
    return chunks




def _points_from_prompt(prompt: str) -> str:
    fragments = prompt.count("[片段 ")
    points = [
        {"fragment": fragment, "chapter": "未标注", "point": f"考点{fragment}-{slot}"}
        for fragment in range(1, fragments + 1)
        for slot in (1, 2)
    ]
    return json.dumps({"knowledge_points": points}, ensure_ascii=False)


def _file_points_payload(prompt: str) -> str:
    match = re.search(r"《([^》]+)》", prompt)
    title = match.group(1) if match else "资料"
    fragments = prompt.count("[片段 ")
    points = [
        {"fragment": fragment, "point": f"{title}-考点{fragment}-{slot}"}
        for fragment in range(1, fragments + 1)
        for slot in (1, 2)
    ]
    return json.dumps({"knowledge_points": points}, ensure_ascii=False)


def _quiz_payload(
    kind: str,
    number: int,
    *,
    options: list[str] | None = None,
    answer: str | None = None,
    question: str | None = None,
) -> str:
    if kind == "choice":
        options = CHOICE_OPTIONS if options is None else options
        answer = CHOICE_OPTIONS[0] if answer is None else answer
    else:
        options = None if options is None else options
        answer = "属性值必须是原子的" if answer is None else answer
    return json.dumps(
        {
            "question": question or f"第 {number} 道（{uuid.uuid4().hex[:6]}）：这个知识点要求什么？",
            "correct_answer": answer,
            "options": options,
            "explanation": "因为定义就是这么写的",
        },
        ensure_ascii=False,
    )


def _default_quiz(prompt: str, number: int) -> str:
    return _quiz_payload("fill" if "出填空题" in prompt else "choice", number)


class _Chat:

    def __init__(self, quiz=None, points=None) -> None:
        self.calls: list[dict] = []
        self.quiz_calls = 0
        self._quiz = quiz or _default_quiz
        self._points = points or _points_from_prompt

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
        prompt = messages[0]["content"]
        if stage == "file_knowledge_points":
            return _file_points_payload(prompt), "stop"
        self.calls.append({"prompt": prompt, "stage": stage})
        if stage == "knowledge_points":
            return self._points(prompt), "stop"
        self.quiz_calls += 1
        return self._quiz(prompt, self.quiz_calls), "stop"

    def prompts(self, stage: str) -> list[str]:
        return [call["prompt"] for call in self.calls if call["stage"] == stage]

    def replace(self, other: "_Chat") -> "_Chat":
        self._quiz = other._quiz
        self._points = other._points
        self.calls.clear()
        self.quiz_calls = 0
        return self


@pytest.fixture
def chat(monkeypatch):
    """把出题服务的问答客户端换成替身（脚本可用 `chat.replace(...)` 换剧本）。"""
    from modules.quiz import generation as module

    stub = _Chat()
    monkeypatch.setattr(module, "get_chat_client", lambda: stub)
    return stub


@pytest.fixture
def no_worker(monkeypatch):
    """接口用例：生成排期换空实现（只验受理与库内状态）。"""

    async def _noop(set_id: str) -> None:  # noqa: ARG001
        return None

    from modules.quiz import worker as quiz_generation_worker

    monkeypatch.setattr(quiz_generation_worker, "process_quiz_set", _noop)
    return _noop




async def _create_set(db, *, notebook_id, user, file_ids, count, quiz_types=None):
    from modules.quiz.set_service import QuizSetService

    return await QuizSetService(session_factory=db).create(
        notebook_id=notebook_id,
        user_id=user,
        requested_count=count,
        file_ids=file_ids,
        quiz_types=quiz_types,
    )


async def _run_worker(db, set_id: str) -> None:
    from modules.quiz.generation import QuizGenerationService
    from modules.quiz.set_service import QuizSetService
    from modules.quiz.worker import QuizGenerationWorker

    sets = QuizSetService(session_factory=db)
    worker = QuizGenerationWorker(
        session_factory=db,
        sets=sets,
        generation=QuizGenerationService(session_factory=db),
    )
    await worker.process_quiz_set(set_id)


async def _set_row(db, set_id: str):
    return (
        await fetch_all(
            db,
            "SELECT status, failed_count, error_message, quiz_types FROM quiz_sets "
            "WHERE id = :id",
            {"id": uuid.UUID(set_id)},
        )
    )[0]


async def _quiz_rows(db, set_id: str):
    return await fetch_all(
        db,
        """
        SELECT q.slot, q.question, q.correct_answer, q.options, q.explanation,
               kp.section_idx, kp.chapter
          FROM quizzes q
          LEFT JOIN quiz_set_knowledge_points kp ON kp.id = q.knowledge_point_id
         WHERE q.set_id = :set_id
         ORDER BY q.slot
        """,
        {"set_id": uuid.UUID(set_id)},
    )




@requires_db
@pytest.mark.asyncio
async def test_section_plan_spreads_quizzes_across_sections(chat):
    """A1：12 节的资料、要 4 题 → 4 道题落在 4 个**不同**知识点上。

    「铺开到文档两端」在 Q3 不再由等距索引保证，而是由「同一个点出一次就缩水
    0.25」保证：只要候选比题多，4 道题就是 4 个不同的点。点跟着片段走，片段按
    页码 / 块序分层抽样，所以覆盖的是全文而不只是开头。
    """
    user = unique_user("t_q1_a1")
    async with make_db() as db:
        try:
            notebook_id = await _notebook(db, user)
            file_id = await _seed_file(
                db,
                user_id=user,
                notebook_id=notebook_id,
                filename="操作系统第 3 章.docx",
                chunks=_section_chunks(12),
            )
            created = await _create_set(
                db, notebook_id=notebook_id, user=user, file_ids=[file_id], count=4
            )
            await _run_worker(db, created["id"])

            rows = await fetch_all(
                db,
                "SELECT q.knowledge_point_id::text AS point_id, kp.section_idx"
                "  FROM quizzes q"
                "  JOIN quiz_set_knowledge_points kp ON kp.id = q.knowledge_point_id"
                " WHERE q.set_id = :id",
                {"id": uuid.UUID(created["id"])},
            )
            points = [row["point_id"] for row in rows]
            assert len(rows) == 4, "要 4 题就该出 4 题"
            assert len(set(points)) == 4, f"题目挤在少数几个知识点上：{points}"
            assert await fetch_scalar(
                db,
                "SELECT status FROM quiz_sets WHERE id = :id",
                {"id": uuid.UUID(created["id"])},
            ) == "completed"
        finally:
            await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_section_plan_covers_every_file(chat):
    """A2：3 份文件、要 4 题 → 每份文件至少 1 道（勾了就该有题）。

    Q3 由**文件因子**（本套该文件每出 1 题 `×0.5`）保证：4 道题会让 4 个不同的
    文件各降一次分，所以只要文件数 > 题数就会铺开；3 份文件 4 题时，先各落一道，
    第 4 道落在分数还剩最高的那份。
    """
    user = unique_user("t_q1_a2")
    async with make_db() as db:
        try:
            notebook_id = await _notebook(db, user)
            files = [
                await _seed_file(
                    db,
                    user_id=user,
                    notebook_id=notebook_id,
                    filename=f"资料{index}.docx",
                    chunks=_section_chunks(4, prefix=f"文{index}-第"),
                )
                for index in range(3)
            ]
            created = await _create_set(
                db, notebook_id=notebook_id, user=user, file_ids=files, count=4
            )
            await _run_worker(db, created["id"])

            rows = await fetch_all(
                db,
                "SELECT kp.file_id::text AS file_id FROM quizzes q "
                "JOIN quiz_set_knowledge_points kp ON kp.id = q.knowledge_point_id "
                "WHERE q.set_id = :set_id",
                {"set_id": uuid.UUID(created["id"])},
            )
            assert len(rows) == 4
            assert {row["file_id"] for row in rows} == set(files)
        finally:
            await cleanup_user(db, user)




@requires_db
@pytest.mark.asyncio
async def test_create_set_without_difficulty(no_worker, monkeypatch, tmp_path):
    """B1：请求不带 difficulty → 201，响应的 difficulty 是 null。"""
    user = unique_user("t_q1_b1")
    async with make_db() as db:
        try:
            notebook_id = await _notebook(db, user)
            file_id = await _seed_file(
                db,
                user_id=user,
                notebook_id=notebook_id,
                chunks=_section_chunks(3),
            )
            async with make_client(monkeypatch, db, tmp_path / "store") as (client, *_):
                resp = await client.post(
                    "/api/quiz-sets",
                    json={
                        "notebook_id": notebook_id,
                        "requested_count": 2,
                        "source": "material",
                        "file_ids": [file_id],
                    },
                    headers=headers_for(user),
                )
                assert resp.status_code == 201, resp.text
                body = resp.json()
                assert body["difficulty"] is None
                assert await fetch_scalar(
                    db,
                    "SELECT difficulty IS NULL FROM quiz_sets WHERE id = :id",
                    {"id": uuid.UUID(body["id"])},
                ) is True
        finally:
            await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_legacy_difficulty_field_is_ignored(no_worker, monkeypatch, tmp_path):
    """B2：老客户端仍传 difficulty → 不 422，但库里是 NULL（不再落这个值）。"""
    user = unique_user("t_q1_b2")
    async with make_db() as db:
        try:
            notebook_id = await _notebook(db, user)
            file_id = await _seed_file(
                db,
                user_id=user,
                notebook_id=notebook_id,
                chunks=_section_chunks(3),
            )
            async with make_client(monkeypatch, db, tmp_path / "store") as (client, *_):
                resp = await client.post(
                    "/api/quiz-sets",
                    json={
                        "notebook_id": notebook_id,
                        "requested_count": 2,
                        "difficulty": "hard",
                        "source": "material",
                        "file_ids": [file_id],
                    },
                    headers=headers_for(user),
                )
                assert resp.status_code == 201, resp.text
                assert await fetch_scalar(
                    db,
                    "SELECT difficulty IS NULL FROM quiz_sets WHERE id = :id",
                    {"id": uuid.UUID(resp.json()["id"])},
                ) is True
        finally:
            await cleanup_user(db, user)




@requires_db
@pytest.mark.asyncio
async def test_quiz_types_rotation(chat):
    """C1：勾两种、要 5 题 → 选/填/选/填/选（按**绝对 slot** 轮转）。"""
    user = unique_user("t_q1_c1")
    async with make_db() as db:
        try:
            notebook_id = await _notebook(db, user)
            file_id = await _seed_file(
                db,
                user_id=user,
                notebook_id=notebook_id,
                chunks=_section_chunks(6),
            )
            created = await _create_set(
                db,
                notebook_id=notebook_id,
                user=user,
                file_ids=[file_id],
                count=5,
                quiz_types=["single_choice", "fill_blank"],
            )
            await _run_worker(db, created["id"])

            rows = await _quiz_rows(db, created["id"])
            kinds = ["选择" if row["options"] else "填空" for row in rows]
            assert [row["slot"] for row in rows] == [0, 1, 2, 3, 4]
            assert kinds == ["选择", "填空", "选择", "填空", "选择"], kinds
        finally:
            await cleanup_user(db, user)


@pytest.mark.unit
def test_quiz_types_empty_is_400():
    """C2：`quiz_types: []` → 400「至少选一种题型」。"""
    from exceptions import BadRequestError
    from modules.quiz.set_service import normalize_quiz_types

    with pytest.raises(BadRequestError):
        normalize_quiz_types([])


@pytest.mark.unit
def test_short_answer_is_allowed_since_q4():
    """C2：`short_answer` 在 Q4 放行了（Q1 当时是 400「暂不支持简答题」）。

    放行的代价是判卷要改模型判卷——那件事在 Q4 做完，所以这条判定删掉。
    """
    from modules.quiz.set_service import normalize_quiz_types

    assert normalize_quiz_types(["single_choice", "short_answer"]) == [
        "single_choice",
        "short_answer",
    ]


@requires_db
@pytest.mark.asyncio
async def test_quiz_types_400_goes_through_the_api(no_worker, monkeypatch, tmp_path):
    """C2（接口这一层）：空列表仍是 400 且带明确文案；简答不再 400。

    纯函数那条用例只能证明规则写对了；「400 而不是 422」靠的是**不在 Pydantic 里做业务
    判定**这一条结构决定，所以必须走一遍真接口。
    """
    user = unique_user("t_q1_c2_api")
    async with make_db() as db:
        try:
            notebook_id = await _notebook(db, user)
            file_id = await _seed_file(
                db,
                user_id=user,
                notebook_id=notebook_id,
                chunks=_section_chunks(3),
            )
            async with make_client(monkeypatch, db, tmp_path / "store") as (client, *_):
                headers = headers_for(user)

                def _body(quiz_types):
                    return {
                        "notebook_id": notebook_id,
                        "requested_count": 2,
                        "source": "material",
                        "file_ids": [file_id],
                        "quiz_types": quiz_types,
                    }

                empty = await client.post(
                    "/api/quiz-sets", json=_body([]), headers=headers
                )
                assert empty.status_code == 400, empty.text
                assert "至少选一种题型" in empty.text

                short = await client.post(
                    "/api/quiz-sets",
                    json=_body(["single_choice", "short_answer"]),
                    headers=headers,
                )
                assert short.status_code == 201, short.text
                assert await fetch_scalar(
                    db,
                    "SELECT quiz_types FROM quiz_sets WHERE id = :id",
                    {"id": uuid.UUID(short.json()["id"])},
                ) == ["single_choice", "short_answer"]
        finally:
            await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_quiz_types_default_both(chat):
    """C3：省略 quiz_types → 两种都出现（等于现状的可预期版）。"""
    user = unique_user("t_q1_c3")
    async with make_db() as db:
        try:
            notebook_id = await _notebook(db, user)
            file_id = await _seed_file(
                db,
                user_id=user,
                notebook_id=notebook_id,
                chunks=_section_chunks(6),
            )
            created = await _create_set(
                db, notebook_id=notebook_id, user=user, file_ids=[file_id], count=4
            )
            await _run_worker(db, created["id"])

            rows = await _quiz_rows(db, created["id"])
            kinds = {"选择" if row["options"] else "填空" for row in rows}
            assert kinds == {"选择", "填空"}, kinds
            assert await fetch_scalar(
                db,
                "SELECT quiz_types::text FROM quiz_sets WHERE id = :id",
                {"id": uuid.UUID(created["id"])},
            ) == '["single_choice", "fill_blank"]'
        finally:
            await cleanup_user(db, user)


@pytest.mark.unit
def test_type_mismatch_degrades():
    """C4：要选择、模型回 options=null → 当填空题存；反过来当选择题存。"""
    from modules.quiz.generation import _coerce_quiz_type

    want_choice = {"question": "q", "correct_answer": "原子性", "options": None}
    assert _coerce_quiz_type(want_choice, "single_choice")["options"] is None

    want_fill = {
        "question": "q",
        "correct_answer": "原子性",
        "options": ["原子性", "无关项", "凑数甲", "凑数乙"],
    }
    degraded = _coerce_quiz_type(want_fill, "fill_blank")
    assert degraded["options"], "丢了 options 就不是选择题了"


@requires_db
@pytest.mark.asyncio
async def test_quiz_types_stable_across_rerun(chat):
    """C5：先出 3 题、补 3、4 两格 → 补出来的类型仍按 `allowed[slot % n]`。"""
    user = unique_user("t_q1_c5")
    async with make_db() as db:
        try:
            notebook_id = await _notebook(db, user)
            file_id = await _seed_file(
                db,
                user_id=user,
                notebook_id=notebook_id,
                chunks=_section_chunks(8),
            )
            created = await _create_set(
                db,
                notebook_id=notebook_id,
                user=user,
                file_ids=[file_id],
                count=5,
                quiz_types=["single_choice", "fill_blank"],
            )

            def _fail_late(prompt: str, number: int) -> str:
                if number >= 4:
                    raise RuntimeError("网关 502")
                return _default_quiz(prompt, number)

            chat.replace(_Chat(quiz=_fail_late))
            await _run_worker(db, created["id"])
            first = await _quiz_rows(db, created["id"])
            assert [row["slot"] for row in first] == [0, 1, 2]

            chat.replace(_Chat())
            await _run_worker(db, created["id"])

            rows = await _quiz_rows(db, created["id"])
            by_slot = {row["slot"]: ("选择" if row["options"] else "填空") for row in rows}
            assert by_slot == {0: "选择", 1: "填空", 2: "选择", 3: "填空", 4: "选择"}, by_slot
        finally:
            await cleanup_user(db, user)




@requires_db
@pytest.mark.asyncio
async def test_duplicate_question_reasks_once(chat):
    """D1：第二次回同一道题 → 重问一次（prompt 里带「重复」），题最终落库。"""
    user = unique_user("t_q1_d1")
    async with make_db() as db:
        try:
            notebook_id = await _notebook(db, user)
            file_id = await _seed_file(
                db,
                user_id=user,
                notebook_id=notebook_id,
                chunks=_section_chunks(3),
            )
            same = _quiz_payload("choice", 1, question="同一道题干？")

            def _script(prompt: str, number: int) -> str:
                if number <= 2:
                    return same
                return _default_quiz(prompt, number)

            chat.replace(_Chat(quiz=_script))
            created = await _create_set(
                db, notebook_id=notebook_id, user=user, file_ids=[file_id], count=2
            )
            await _run_worker(db, created["id"])

            rows = await _quiz_rows(db, created["id"])
            assert len(rows) == 2, [row["question"] for row in rows]
            assert len({row["question"] for row in rows}) == 2
            prompts = chat.prompts("quiz")
            assert len(prompts) >= 3
            assert "重复" in prompts[2], prompts[2][-400:]
        finally:
            await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_duplicate_twice_fails_the_slot(chat):
    """D2：三次都是同一道题 → 记一次失败，卡片上有「重复」的原因。"""
    user = unique_user("t_q1_d2")
    async with make_db() as db:
        try:
            notebook_id = await _notebook(db, user)
            file_id = await _seed_file(
                db,
                user_id=user,
                notebook_id=notebook_id,
                chunks=_section_chunks(3),
            )
            same = _quiz_payload("choice", 1, question="同一道题干？")
            chat.replace(_Chat(quiz=lambda prompt, number: same))
            created = await _create_set(
                db, notebook_id=notebook_id, user=user, file_ids=[file_id], count=2
            )
            await _run_worker(db, created["id"])

            row = await _set_row(db, created["id"])
            assert row["status"] == "partial"
            assert row["failed_count"] == 1
            assert "重复" in (row["error_message"] or "")
            assert len(await _quiz_rows(db, created["id"])) == 1
        finally:
            await cleanup_user(db, user)




@requires_db
@pytest.mark.asyncio
async def test_submit_with_prefixed_option_is_correct(no_worker, monkeypatch, tmp_path):
    """G1：`options=["A) 原子","B) 分子"]`、答案是「原子」，用户选「A) 原子」→ 判对。

    这是现在就踩得到的 bug：prompt 示例教模型写 `A) …` 前缀，而判分是文本全等。
    """
    user = unique_user("t_q1_g1")
    async with make_db() as db:
        try:
            notebook_id = await _notebook(db, user)
            set_id = uuid.uuid4()
            quiz_id = uuid.uuid4()
            async with db() as session:
                await session.execute(
                    text(
                        """
                        INSERT INTO quiz_sets
                            (id, notebook_id, user_id, title, source, requested_count,
                             generated_count, failed_count, status, origin,
                             auto_retries_used, created_at)
                        VALUES (:id, :notebook_id, :user_id, '带前缀', 'material', 1, 1,
                                0, 'completed', 'generated', 0,
                                now() AT TIME ZONE 'UTC')
                        """
                    ),
                    {"id": set_id, "notebook_id": uuid.UUID(str(notebook_id)),
                     "user_id": user},
                )
                await session.execute(
                    text(
                        """
                        INSERT INTO quizzes
                            (id, set_id, slot, question, correct_answer, options,
                             created_at, updated_at, quiz_type)
                        VALUES (:id, :set_id, 0, '1NF 要求什么？', '原子',
                                CAST(:options AS jsonb),
                                now() AT TIME ZONE 'UTC', now() AT TIME ZONE 'UTC', 'single_choice')
                        """
                    ),
                    {
                        "id": quiz_id,
                        "set_id": set_id,
                        "options": json.dumps(["A) 原子", "B) 分子"]),
                    },
                )
                await session.commit()

            async with make_client(monkeypatch, db, tmp_path / "store") as (client, *_):
                resp = await client.post(
                    f"/api/notebooks/{notebook_id}/quizzes/{quiz_id}/submit",
                    json={"user_answer": "A) 原子", "time_spent_seconds": 5},
                    headers=headers_for(user),
                )
                assert resp.status_code == 200, resp.text
                assert resp.json()["is_correct"] is True, resp.text
        finally:
            await cleanup_user(db, user)


@pytest.mark.unit
def test_normalize_answer_strips_prefix_only_at_start():
    """G2：行首的 `A)` 剥掉，中缀的 `（A）` 不动。"""
    from modules.chat.answer_text import normalize_answer, strip_option_prefix

    assert strip_option_prefix("A) 原子") == "原子"
    assert strip_option_prefix("（A）原子") == "原子"
    assert strip_option_prefix("答案中的（A）不动") == "答案中的（A）不动"
    assert normalize_answer("（A） 原子 性") == normalize_answer("原子性")




@requires_db
@pytest.mark.asyncio
async def test_choice_quiz_options_are_answerable(chat):
    """H1：选项带前缀、`correct_answer` 又不在任何选项里 → 降级成填空题。"""
    user = unique_user("t_q1_h1")
    async with make_db() as db:
        try:
            notebook_id = await _notebook(db, user)
            file_id = await _seed_file(
                db,
                user_id=user,
                notebook_id=notebook_id,
                chunks=_section_chunks(3),
            )

            def _script(prompt: str, number: int) -> str:
                return _quiz_payload(
                    "choice",
                    number,
                    options=["A) 原子性", "B) 分子性", "C) 无关项", "D) 凑数项"],
                    answer="答案根本不在选项里",
                )

            chat.replace(_Chat(quiz=_script))
            created = await _create_set(
                db,
                notebook_id=notebook_id,
                user=user,
                file_ids=[file_id],
                count=1,
                quiz_types=["single_choice"],
            )
            await _run_worker(db, created["id"])

            rows = await _quiz_rows(db, created["id"])
            assert len(rows) == 1
            assert rows[0]["options"] is None, "不可判的选项应当降级成填空题"
            assert rows[0]["correct_answer"] == "答案根本不在选项里"
        finally:
            await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_explanation_hidden_until_answered(chat, monkeypatch, tmp_path):
    """H2：作答前详情不带解析；提交响应带；作答后详情也带。"""
    user = unique_user("t_q1_h2")
    async with make_db() as db:
        try:
            notebook_id = await _notebook(db, user)
            file_id = await _seed_file(
                db,
                user_id=user,
                notebook_id=notebook_id,
                chunks=_section_chunks(3),
            )
            created = await _create_set(
                db, notebook_id=notebook_id, user=user, file_ids=[file_id], count=1
            )
            await _run_worker(db, created["id"])

            async with make_client(monkeypatch, db, tmp_path / "store") as (client, *_):
                headers = headers_for(user)
                detail = await client.get(
                    f"/api/quiz-sets/{created['id']}", headers=headers
                )
                assert detail.status_code == 200, detail.text
                body = detail.json()
                assert body["quizzes"][0]["explanation"] is None
                quiz_id = body["quizzes"][0]["id"]

                submitted = await client.post(
                    f"/api/notebooks/{notebook_id}/quizzes/{quiz_id}/submit",
                    json={"user_answer": "随便写", "time_spent_seconds": 3},
                    headers=headers,
                )
                assert submitted.status_code == 200, submitted.text
                assert submitted.json()["quiz"]["explanation"]

                again = await client.get(
                    f"/api/quiz-sets/{created['id']}", headers=headers
                )
                assert again.json()["quizzes"][0]["explanation"]
        finally:
            await cleanup_user(db, user)


@pytest.mark.unit
def test_prompt_requirements_are_judgeable():
    """H3：选择题的 prompt 三条硬要求都在（4 个选项 / 合理干扰项 / 不写前缀）。"""
    from modules.quiz.generation import _render_quiz_prompt

    prompt = _render_quiz_prompt(
        topic=None,
        evidence=None,
        knowledge_point=None,
        quiz_type="single_choice",
    )
    assert "固定 4 个选项" in prompt
    assert "看起来合理但确实错误" in prompt
    assert "不要写 A)" in prompt

    fill = _render_quiz_prompt(
        topic=None,
        evidence=None,
        knowledge_point=None,
        quiz_type="fill_blank",
    )
    assert "出填空题" in fill
    assert "options 必须是 null" in fill




def _units(file_id: str, count: int, char_total: int = 100) -> list[dict]:
    return [
        {
            "file_id": file_id,
            "section_idx": index,
            "heading_path": f"第{index}节",
            "chunk_count": 2,
            "char_total": char_total,
            "first_index": index * 2,
        }
        for index in range(count)
    ]
