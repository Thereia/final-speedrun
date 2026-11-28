"""Q1 施工单（`docs/archive/spec-q1-quiz-redesign.md` §12）的验收用例。

一条用例钉一条验收项，编号照抄施工单，便于对账：

===========  ============================================================
编号          钉住什么
===========  ============================================================
A1–A4        按节分题：题目铺开、每份文件都有、每节最多 2 题、重跑不填满过的节
B1–B2        难度删掉：请求不带它也 201；老客户端多带被忽略（不 422、库里 NULL）
C1–C5        题型是「允许哪些」：按绝对 slot 轮转、空列表 400、默认两种、不符降级、重跑稳定
D1–D2        重复题重问一次：第一次重问成功，第二次记失败且卡片上看得见原因
E1–E2        试卷按页出题：不落回「数据库系统」，题落在不同页
F1–F4        薄弱节：优先占配额、上限一半、最少 2 次尝试、冷启动不变（+ §7.4 三个例子）
G1–G2        判分归一化：选项带前缀也判对（真踩得到的 bug）、前缀只在行首剥
H1–H3        产物质量：选项可判性守卫、解析作答前不给、prompt 三条硬要求
===========  ============================================================

前端的三条（B3 / B4 / H4）在 `frontend/src/tests/` 里；真链路那条（A6）跑
`scripts/q1_acceptance_a6.py`；B5 是 §5.6 那条 grep 门禁。

LLM 一律在进程里替掉（脚本化替身），一条网络请求都不发。需要真库的用例挂
`@requires_db`（integration 标记），纯函数用例挂 `unit`。
"""

from __future__ import annotations

import json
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


# ==========================================================================
# 造数
# ==========================================================================


def _one_hot(index: int) -> str:
    """单位向量的 pgvector 字面量。"""
    vector = [0.0] * DIM
    vector[index % DIM] = 1.0
    return "[" + ",".join(repr(value) for value in vector) + "]"


async def _notebook(db, user: str, title: str = "Q1 验收") -> str:
    from services.notebook_service import NotebookService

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
    """建一条 files + notebook_files + 若干 chunks，返回 file_id。

    `chunks` 每项是 dict：`content` / `page`（默认 None）/ `section`（默认 None，
    写进 `chunks.section_idx`）/ `heading`（写进 `heading_path`）/ `embedded`
    （默认 True；试卷是 False，它本来就没有向量）。
    """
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
    """`count` 个节、每节 `per` 段的块（DOCX 形状：没有页码）。"""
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


# ==========================================================================
# 模型替身（一条网络请求都不发）
# ==========================================================================


def _points_from_prompt(prompt: str) -> str:
    """按 prompt 里的片段数回知识点：每片段 2 个（正好等于每节上限）。"""
    fragments = prompt.count("[片段 ")
    points = [
        {"fragment": fragment, "chapter": "未标注", "point": f"考点{fragment}-{slot}"}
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
    """一道题的 JSON。kind 只影响默认选项形状（选择给 4 项，填空给 null）。

    题干默认带随机尾巴：同一张卡重跑（补缺额）时，`_save_quiz` 会按题干原文查重，
    固定题干会让第二条用例（C5）变成在验查重而不是在验题型稳定性。
    """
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
    """守约的模型：prompt 要单选就给选项，要填空就给 null。"""
    return _quiz_payload("fill" if "出填空题" in prompt else "choice", number)


class _Chat:
    """脚本化问答客户端：按 stage 分派，记录每次 prompt（断言面）。"""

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
            # Q2 的文件级清单。**这套验收钉的是「按节分题」本身**，文件级缓存由
            # `tests/test_quiz_q2_file_points.py` 覆盖。这里回空清单 → 本套退回按套
            # 提炼，行为与 Q1 落地时逐项相同。
            #
            # 不记进 `self.calls`：本文件断言的是「按套提炼 / 出题」两条流的调用与
            # prompt，多记一条会让按调用次序取剧本的用例错位。
            return json.dumps({"knowledge_points": []}, ensure_ascii=False), "stop"
        self.calls.append({"prompt": prompt, "stage": stage})
        if stage == "knowledge_points":
            return self._points(prompt), "stop"
        self.quiz_calls += 1
        return self._quiz(prompt, self.quiz_calls), "stop"

    def prompts(self, stage: str) -> list[str]:
        return [call["prompt"] for call in self.calls if call["stage"] == stage]

    def replace(self, other: "_Chat") -> "_Chat":
        """换剧本但保留同一个对象（fixture 已经把 `get_chat_client` 指向它）。"""
        self._quiz = other._quiz
        self._points = other._points
        self.calls.clear()
        self.quiz_calls = 0
        return self


@pytest.fixture
def chat(monkeypatch):
    """把出题服务的问答客户端换成替身（脚本可用 `chat.replace(...)` 换剧本）。"""
    from services import quiz_generation_service as module

    stub = _Chat()
    monkeypatch.setattr(module, "get_chat_client", lambda: stub)
    return stub


@pytest.fixture
def no_worker(monkeypatch):
    """接口用例：生成排期换空实现（只验受理与库内状态）。"""

    async def _noop(set_id: str) -> None:  # noqa: ARG001
        return None

    from workers import quiz_generation_worker

    monkeypatch.setattr(quiz_generation_worker, "process_quiz_set", _noop)
    return _noop


# ==========================================================================
# 服务装配
# ==========================================================================


async def _create_set(db, *, notebook_id, user, file_ids, count, source="material",
                      quiz_types=None):
    from services.quiz_set_service import QuizSetService

    return await QuizSetService(session_factory=db).create(
        notebook_id=notebook_id,
        user_id=user,
        requested_count=count,
        source=source,
        file_ids=file_ids,
        quiz_types=quiz_types,
    )


async def _run_worker(db, set_id: str) -> None:
    from services.quiz_generation_service import QuizGenerationService
    from services.quiz_set_service import QuizSetService
    from workers.quiz_generation_worker import QuizGenerationWorker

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
    """按 slot 排的题：section_idx / options / explanation 都在里面。"""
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


# ==========================================================================
# A. 按节分题
# ==========================================================================


@requires_db
@pytest.mark.asyncio
async def test_section_plan_spreads_quizzes_across_sections(chat):
    """A1：12 节、要 4 题 → 4 道题落在 4 个**不同**节，且铺开在文档两端。"""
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

            rows = await _quiz_rows(db, created["id"])
            sections = [row["section_idx"] for row in rows]
            assert len(rows) == 4, [row["question"] for row in rows]
            assert len(set(sections)) == 4, f"题目挤在少数几节：{sections}"
            assert min(sections) <= 1, f"没从文档开头取：{sections}"
            assert max(sections) >= 10, f"没覆盖到文档末尾：{sections}"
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
    """A2：3 份文件、要 4 题 → 每份文件至少 1 节有题（勾了就该有题）。"""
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


@pytest.mark.unit
def test_section_quota_caps_two_quizzes():
    """A3：8 节、要 20 题 → 每节最多 2 题，计划只有 16 道（不硬造）。"""
    from services.quiz_generation_service import (
        _plan_quizzes_by_section,
        _plan_section_quotas,
    )

    sections = _units("f1", 8)
    quotas = _plan_section_quotas(sections, 20, {}, {})
    assert sum(unit["quota"] for unit in quotas) == 16

    points = [
        {"id": f"p{unit['section_idx']}", "file_id": "f1",
         "section_idx": unit["section_idx"]}
        for unit in sections
    ]
    plan = _plan_quizzes_by_section(points, quotas, {})
    assert len(plan) == 16
    per_section = {}
    for point in plan:
        per_section[point["section_idx"]] = per_section.get(point["section_idx"], 0) + 1
    assert max(per_section.values()) == 2


@pytest.mark.unit
def test_section_rerun_skips_saturated_sections():
    """A4：已经出满 2 题的节，补缺额时不再入选（否则后面的节永远没题）。"""
    from services.quiz_generation_service import _plan_section_quotas

    sections = _units("f1", 6)
    used = {("f1", 0): 2, ("f1", 1): 2}
    quotas = _plan_section_quotas(sections, 4, used, {})

    picked = {unit["section_idx"] for unit in quotas if unit["quota"] > 0}
    assert 0 not in picked and 1 not in picked, f"填满过的节又被选中：{picked}"


# ==========================================================================
# B. 删掉难度
# ==========================================================================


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


# ==========================================================================
# C. 题型 = 允许哪些
# ==========================================================================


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
    from services.quiz_set_service import normalize_quiz_types

    with pytest.raises(BadRequestError):
        normalize_quiz_types([])


@pytest.mark.unit
def test_short_answer_is_400():
    """C2：`short_answer` 枚举留位但用就 400（Q4 才做）。"""
    from exceptions import BadRequestError
    from services.quiz_set_service import normalize_quiz_types

    with pytest.raises(BadRequestError) as error:
        normalize_quiz_types(["single_choice", "short_answer"])
    assert "暂不支持简答题" in str(error.value)


@requires_db
@pytest.mark.asyncio
async def test_quiz_types_400s_go_through_the_api(no_worker, monkeypatch, tmp_path):
    """C2（接口这一层）：空列表与 `short_answer` 都是 400，并带明确文案。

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

                reserved = await client.post(
                    "/api/quiz-sets",
                    json=_body(["single_choice", "short_answer"]),
                    headers=headers,
                )
                assert reserved.status_code == 400, reserved.text
                assert "暂不支持简答题" in reserved.text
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
    from services.quiz_generation_service import _coerce_quiz_type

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

            # 第一轮：第 4、5 次出题失败（只留 slot 0/1/2 三道）
            def _fail_late(prompt: str, number: int) -> str:
                if number >= 4:
                    raise RuntimeError("网关 502")
                return _default_quiz(prompt, number)

            chat.replace(_Chat(quiz=_fail_late))
            await _run_worker(db, created["id"])
            first = await _quiz_rows(db, created["id"])
            assert [row["slot"] for row in first] == [0, 1, 2]

            # 补缺额：只有 slot 3、4 空着
            chat.replace(_Chat())
            await _run_worker(db, created["id"])

            rows = await _quiz_rows(db, created["id"])
            by_slot = {row["slot"]: ("选择" if row["options"] else "填空") for row in rows}
            assert by_slot == {0: "选择", 1: "填空", 2: "选择", 3: "填空", 4: "选择"}, by_slot
        finally:
            await cleanup_user(db, user)


# ==========================================================================
# D. 重复题重问一次
# ==========================================================================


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


# ==========================================================================
# E. 试卷按页出题
# ==========================================================================


@requires_db
@pytest.mark.asyncio
async def test_exam_generation_uses_exam_pages(chat):
    """E1：试卷 6 页、无向量 → 有出处、prompt 不落回「数据库系统」、带页号。"""
    user = unique_user("t_q1_e1")
    async with make_db() as db:
        try:
            notebook_id = await _notebook(db, user)
            file_id = await _seed_file(
                db,
                user_id=user,
                notebook_id=notebook_id,
                filename="2023 期末卷.pdf",
                category="exam",
                chunks=[
                    {"content": f"第 {page} 页：第 {page} 题考的是进程调度", "page": page,
                     "embedded": False}
                    for page in range(1, 7)
                ],
            )
            created = await _create_set(
                db,
                notebook_id=notebook_id,
                user=user,
                file_ids=[file_id],
                count=3,
                source="past_exam",
            )
            await _run_worker(db, created["id"])

            rows = await _quiz_rows(db, created["id"])
            assert len(rows) == 3, [row["question"] for row in rows]
            assert await fetch_scalar(
                db,
                "SELECT COUNT(*) FROM quizzes WHERE set_id = :id "
                "AND source_chunk_ids IS NOT NULL",
                {"id": uuid.UUID(created["id"])},
            ) == 3
            prompts = chat.prompts("quiz")
            assert prompts, "一次出题调用都没有"
            assert "数据库系统" not in prompts[0]
            assert "第" in prompts[0] and "页" in prompts[0]
        finally:
            await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_exam_units_are_pages(chat):
    """E2：3 道题来自 3 个**不同**页号（页就是试卷的单元）。"""
    user = unique_user("t_q1_e2")
    async with make_db() as db:
        try:
            notebook_id = await _notebook(db, user)
            file_id = await _seed_file(
                db,
                user_id=user,
                notebook_id=notebook_id,
                filename="2023 期末卷.pdf",
                category="exam",
                chunks=[
                    {"content": f"第 {page} 页：第 {page} 题考的是进程调度", "page": page,
                     "embedded": False}
                    for page in range(1, 7)
                ],
            )
            created = await _create_set(
                db,
                notebook_id=notebook_id,
                user=user,
                file_ids=[file_id],
                count=3,
                source="past_exam",
            )
            await _run_worker(db, created["id"])

            pages = await fetch_all(
                db,
                "SELECT source_pages FROM quizzes WHERE set_id = :id ORDER BY slot",
                {"id": uuid.UUID(created["id"])},
            )
            flat = [page for row in pages for page in (row["source_pages"] or [])]
            assert len(flat) == 3, flat
            assert len(set(flat)) == 3, f"3 道题挤在同一页：{flat}"
        finally:
            await cleanup_user(db, user)


# ==========================================================================
# F. 薄弱节
# ==========================================================================


async def _seed_history(db, *, user, notebook_id, file_id, section_idx, correct, count):
    """给某一节造 `count` 道做过的题（每题最后一次尝试的对错由 correct 定）。"""
    set_id = uuid.uuid4()
    point_id = uuid.uuid4()
    async with db() as session:
        await session.execute(
            text(
                """
                INSERT INTO quiz_sets
                    (id, notebook_id, user_id, title, source, requested_count,
                     generated_count, failed_count, status, origin, auto_retries_used,
                     created_at)
                VALUES (:id, :notebook_id, :user_id, '历史卡', 'material', :count,
                        :count, 0, 'completed', 'generated', 0,
                        now() AT TIME ZONE 'UTC')
                """
            ),
            {
                "id": set_id,
                "notebook_id": uuid.UUID(str(notebook_id)),
                "user_id": user,
                "count": count,
            },
        )
        await session.execute(
            text(
                """
                INSERT INTO quiz_set_knowledge_points
                    (id, set_id, file_id, page, chapter, point, section_idx, created_at)
                VALUES (:id, :set_id, :file_id, NULL, :chapter, :point, :section,
                        now() AT TIME ZONE 'UTC')
                """
            ),
            {
                "id": point_id,
                "set_id": set_id,
                "file_id": uuid.UUID(str(file_id)),
                "chapter": f"第{section_idx}节",
                "point": f"考点{section_idx}",
                "section": section_idx,
            },
        )
        for index in range(count):
            quiz_id = uuid.uuid4()
            await session.execute(
                text(
                    """
                    INSERT INTO quizzes
                        (id, set_id, slot, question, correct_answer, options,
                         created_at, updated_at, knowledge_point_id)
                    VALUES (:id, :set_id, :slot, :question, '答案', NULL,
                            now() AT TIME ZONE 'UTC', now() AT TIME ZONE 'UTC', :point)
                    """
                ),
                {
                    "id": quiz_id,
                    "set_id": set_id,
                    "slot": index,
                    "question": f"历史题 {section_idx}-{index}",
                    "point": point_id,
                },
            )
            await session.execute(
                text(
                    """
                    INSERT INTO user_quiz_history
                        (id, quiz_id, set_id, user_id, notebook_id, user_answer,
                         correct_answer, is_correct, time_spent_seconds,
                         attempt_number, created_at)
                    VALUES (:id, :quiz_id, :set_id, :user_id, :notebook_id, '写错了',
                            '答案', :correct, 3, 1, now() AT TIME ZONE 'UTC')
                    """
                ),
                {
                    "id": uuid.uuid4(),
                    "quiz_id": quiz_id,
                    "set_id": set_id,
                    "user_id": user,
                    "notebook_id": uuid.UUID(str(notebook_id)),
                    "correct": correct,
                },
            )
        await session.commit()


@requires_db
@pytest.mark.asyncio
async def test_weak_sections_prioritized(chat):
    """F1：节 5 错 2 题、节 1 对 2 题 → 节 5 进计划，且排在覆盖轮之后的第一位。"""
    from services.quiz_generation_service import _plan_section_quotas

    user = unique_user("t_q1_f1")
    async with make_db() as db:
        try:
            notebook_id = await _notebook(db, user)
            file_id = await _seed_file(
                db,
                user_id=user,
                notebook_id=notebook_id,
                chunks=_section_chunks(8),
            )
            await _seed_history(
                db, user=user, notebook_id=notebook_id, file_id=file_id,
                section_idx=5, correct=False, count=2,
            )
            await _seed_history(
                db, user=user, notebook_id=notebook_id, file_id=file_id,
                section_idx=1, correct=True, count=2,
            )
            from services.quiz_generation_service import QuizGenerationService

            weak = await QuizGenerationService(session_factory=db)._weak_sections(
                notebook_id=notebook_id, user_id=user, file_ids=[file_id]
            )
            assert (file_id, 5) in weak, weak
            assert (file_id, 1) not in weak, "全对的节不该进薄弱名单"

            sections = [
                {"file_id": file_id, "section_idx": index, "heading_path": f"第{index}节",
                 "chunk_count": 2, "char_total": 100, "first_index": index * 2}
                for index in range(8)
            ]
            quotas = _plan_section_quotas(sections, 4, {}, weak)
            picked = [unit["section_idx"] for unit in quotas if unit["quota"] > 0]
            # §7.4 ①：第 0 步先给这份文件的首节，薄弱节在覆盖轮里占一个名额
            assert picked[0] == 0, picked
            assert 5 in picked, f"薄弱节没被优先：{picked}"
            # 没有历史时的等距计划取 0/1/4/7 —— 薄弱节换掉的正是等距抽到的那一节
            plain = [unit["section_idx"] for unit in _plan_section_quotas(sections, 4, {}, {})]
            assert plain == [0, 1, 4, 7], plain
            assert 5 not in plain
        finally:
            await cleanup_user(db, user)


@pytest.mark.unit
def test_weak_section_share_capped():
    """F2：6 个薄弱节、要 4 题 → 薄弱节最多占 ceil(4/2)=2 个名额。"""
    from services.quiz_generation_service import _plan_section_quotas

    sections = _units("f1", 12)
    weak = {
        ("f1", index): {"attempted": 4, "wrong": 2, "heading_path": ""}
        for index in range(6)
    }
    quotas = _plan_section_quotas(sections, 4, {}, weak)
    picked = [unit["section_idx"] for unit in quotas if unit["quota"] > 0]
    assert len(picked) == 4
    assert len([index for index in picked if index < 6]) <= 2, picked


@pytest.mark.unit
def test_min_attempts_filters_single_attempt():
    """F3：只做过 1 题的节不参与薄弱排序（一次手滑不算证据）。"""
    from services.quiz_generation_service import _plan_section_quotas

    sections = _units("f1", 8)
    weak = {("f1", 5): {"attempted": 1, "wrong": 1, "heading_path": ""}}
    quotas = _plan_section_quotas(sections, 4, {}, weak)
    picked = [unit["section_idx"] for unit in quotas if unit["quota"] > 0]
    assert 5 not in picked, f"1 次尝试的节被当成薄弱节：{picked}"


@pytest.mark.unit
def test_cold_start_plan_matches_v1():
    """F4：没有任何历史 → 计划与不带 weak 入参逐项相等（冷启动不改行为）。"""
    from services.quiz_generation_service import _plan_section_quotas

    sections = _units("f1", 12)
    assert _plan_section_quotas(sections, 5, {}, {}) == _plan_section_quotas(
        sections, 5, {}, None
    )


@pytest.mark.unit
def test_file_priority_with_weak_sections_n_ge_f():
    """§7.4 例子 1：F=3、N=5、薄弱节在文件 2 → 三份文件都有题，薄弱节占 1 个名额。"""
    from services.quiz_generation_service import _plan_section_quotas

    sections = _units("f1", 4) + _units("f2", 8) + _units("f3", 3)
    weak = {("f2", 5): {"attempted": 2, "wrong": 2, "heading_path": ""}}
    quotas = _plan_section_quotas(sections, 5, {}, weak)
    assert sum(unit["quota"] for unit in quotas) == 5
    assert {unit["file_id"] for unit in quotas if unit["quota"] > 0} == {"f1", "f2", "f3"}
    assert (("f2", 5)) in [
        (unit["file_id"], unit["section_idx"]) for unit in quotas if unit["quota"] > 0
    ]


@pytest.mark.unit
def test_file_priority_with_weak_sections_n_lt_f():
    """§7.4 例子 2：F=3、N=2、薄弱节在文件 2 → 文件 2 靠薄弱节入选，文件 3 没题。"""
    from services.quiz_generation_service import _plan_section_quotas

    sections = _units("f1", 4) + _units("f2", 8) + _units("f3", 3)
    weak = {("f2", 5): {"attempted": 2, "wrong": 2, "heading_path": ""}}
    quotas = _plan_section_quotas(sections, 2, {}, weak)
    picked = [
        (unit["file_id"], unit["section_idx"])
        for unit in quotas
        if unit["quota"] > 0
    ]
    assert len(picked) == 2
    assert ("f2", 5) in picked
    assert ("f1", 0) in picked
    assert "f3" not in [file_id for file_id, _ in picked]


@pytest.mark.unit
def test_file_priority_with_weak_sections_single_file():
    """§7.4 例子 3：F=1、N=5、薄弱节是第 3 节 → 第 0 节先占位，第 3 节再占 1 个名额。"""
    from services.quiz_generation_service import _plan_section_quotas

    sections = _units("f1", 8)
    weak = {("f1", 3): {"attempted": 3, "wrong": 2, "heading_path": ""}}
    quotas = _plan_section_quotas(sections, 5, {}, weak)
    picked = [unit["section_idx"] for unit in quotas if unit["quota"] > 0]
    assert picked[0] == 0
    assert 3 in picked
    assert len(picked) == 5, picked


# ==========================================================================
# G. 判分归一化
# ==========================================================================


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
                             created_at, updated_at)
                        VALUES (:id, :set_id, 0, '1NF 要求什么？', '原子',
                                CAST(:options AS jsonb),
                                now() AT TIME ZONE 'UTC', now() AT TIME ZONE 'UTC')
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
    from services.answer_text import normalize_answer, strip_option_prefix

    assert strip_option_prefix("A) 原子") == "原子"
    assert strip_option_prefix("（A）原子") == "原子"
    assert strip_option_prefix("答案中的（A）不动") == "答案中的（A）不动"
    assert normalize_answer("（A） 原子 性") == normalize_answer("原子性")


# ==========================================================================
# H. 产物质量
# ==========================================================================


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
    from services.quiz_generation_service import _render_quiz_prompt

    prompt = _render_quiz_prompt(
        topic=None,
        evidence=None,
        knowledge_point=None,
        quiz_type="single_choice",
        source="material",
    )
    assert "固定 4 个选项" in prompt
    assert "看起来合理但确实错误" in prompt
    assert "不要写 A)" in prompt

    fill = _render_quiz_prompt(
        topic=None,
        evidence=None,
        knowledge_point=None,
        quiz_type="fill_blank",
        source="material",
    )
    assert "出填空题" in fill
    assert "options 必须是 null" in fill


# ==========================================================================
# 小工具：合成单元（纯函数用例用）
# ==========================================================================


def _units(file_id: str, count: int, char_total: int = 100) -> list[dict]:
    """合成 `list_sections` 的形状：文档序、每节 2 块。"""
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
