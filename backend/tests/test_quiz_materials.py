
from __future__ import annotations

import json
import time
import uuid
from types import SimpleNamespace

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
from modules.quiz import generation as module
from modules.notebook.service import NotebookService
from modules.quiz.generation import QuizGenerationService
from modules.quiz.set_service import QuizSetService
from modules.quiz.worker import QuizGenerationWorker

DIM = 2048




def one_hot(index: int) -> str:
    vector = [0.0] * DIM
    vector[index] = 1.0
    return "[" + ",".join(repr(value) for value in vector) + "]"


async def _seed_file(
    db,
    *,
    user_id: str,
    notebook_id: str,
    filename: str = "讲义.pdf",
    category: str = "material",
    enabled: bool = True,
    chunks: list[tuple[str, int | None, bool]] = (),
) -> str:
    file_id = uuid.uuid4()
    async with db() as session:
        await session.execute(
            text(
                """
                INSERT INTO files
                    (id, user_id, sha256, original_filename, doc_type, category,
                     file_path, size, created_at)
                VALUES (:id, :user_id, :sha256, :filename, 'pdf', :category,
                        '/tmp/quiz-materials.pdf', 1, now() AT TIME ZONE 'UTC')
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
                VALUES (:id, :notebook_id, :file_id, NULL, :enabled,
                        now() AT TIME ZONE 'UTC')
                """
            ),
            {
                "id": uuid.uuid4(),
                "notebook_id": uuid.UUID(str(notebook_id)),
                "file_id": file_id,
                "enabled": enabled,
            },
        )
        for index, (content, page, embedded) in enumerate(chunks):
            await session.execute(
                text(
                    """
                    INSERT INTO chunks
                        (id, file_id, chunk_index, content, embedding, page_number,
                         created_at)
                    VALUES (:id, :file_id, :chunk_index, :content,
                            CAST(:embedding AS vector), :page,
                            now() AT TIME ZONE 'UTC')
                    """
                ),
                {
                    "id": uuid.uuid4(),
                    "file_id": file_id,
                    "chunk_index": index,
                    "content": content,
                    "embedding": one_hot(index) if embedded else None,
                    "page": page,
                },
            )
        await session.commit()
    return str(file_id)


async def _seed_message(db, *, notebook_id: str, role: str, content: str, tools=None):
    async with db() as session:
        await session.execute(
            text(
                """
                INSERT INTO messages
                    (id, notebook_id, role, content, selected_tools, status, created_at)
                VALUES (:id, :notebook_id, :role, :content,
                        CAST(:tools AS jsonb), 'ok', now() AT TIME ZONE 'UTC')
                """
            ),
            {
                "id": uuid.uuid4(),
                "notebook_id": uuid.UUID(str(notebook_id)),
                "role": role,
                "content": content,
                "tools": json.dumps(tools) if tools else None,
            },
        )
        await session.commit()


async def _notebook(db, user: str, title: str = "按资料出题") -> str:
    return (
        await NotebookService(session_factory=db).create(user_id=user, title=title)
    )["notebook_id"]


QUIZ_JSON = json.dumps(
    {
        "question": "LR(1) 项目集的闭包如何计算？",
        "correct_answer": "对点后为非终结符的项目加入其产生式的新项目",
        "options": ["A) 直接照抄", "B) 加入产生式的新项目", "C) 求交集"],
        "explanation": "闭包按 FOLLOW 集的思路扩展。",
    },
    ensure_ascii=False,
)


class _ScriptedChat:

    def __init__(self, script: list[tuple[str, str]]) -> None:
        self.calls: list[dict] = []
        self._script = script

    def text_with_finish_reason(
        self, messages, *, session_id=None, temperature=None, max_tokens=None,
        deadline_at=None, stage=None
    ):
        if stage == "file_knowledge_points":
            return json.dumps({"knowledge_points": []}, ensure_ascii=False), "stop"
        self.calls.append(
            {
                "prompt": messages[0]["content"],
                "session_id": session_id,
                "max_tokens": max_tokens,
                "temperature": temperature,
            }
        )
        index = min(len(self.calls) - 1, len(self._script) - 1)
        content, reason = self._script[index]
        return _with_unique_question(content, len(self.calls)), reason

    @property
    def budgets(self) -> list[int]:
        return [call["max_tokens"] for call in self.calls]


def _with_unique_question(content: str, call_no: int) -> str:
    try:
        payload = json.loads(content)
    except (TypeError, ValueError):
        return content
    if not isinstance(payload, dict) or "question" not in payload:
        return content
    payload["question"] = f"{payload['question']}（第 {call_no} 道）"
    return json.dumps(payload, ensure_ascii=False)




@requires_db
@pytest.mark.asyncio
async def test_validate_file_ids_rejects_four_kinds():
    """越权 / 未启用 / 没向量 / 试卷 → 400（四类各一条，文案分开）。

    试卷那一条是 S5 的兜底：界面只列课件，勾不到试卷；后端仍要拦住老前端与直调
    接口传进来的 exam 文件，文案说清「试卷不能作为出题来源」。
    """
    from exceptions import BadRequestError

    user = unique_user("t_qm_validate")
    other = unique_user("t_qm_other")
    async with make_db() as db:
        try:
            notebook_id = await _notebook(db, user)
            other_notebook = await _notebook(db, other)

            usable = await _seed_file(
                db,
                user_id=user,
                notebook_id=notebook_id,
                filename="可用课件.pdf",
                chunks=[("时间片轮转", 3, True)],
            )
            disabled = await _seed_file(
                db,
                user_id=user,
                notebook_id=notebook_id,
                filename="停用的课件.pdf",
                enabled=False,
                chunks=[("死锁条件", 7, True)],
            )
            no_vector = await _seed_file(
                db,
                user_id=user,
                notebook_id=notebook_id,
                filename="没向量化的课件.pdf",
                chunks=[("页表结构", 5, False)],
            )
            exam = await _seed_file(
                db,
                user_id=user,
                notebook_id=notebook_id,
                filename="2023期末.pdf",
                category="exam",
                chunks=[("一、选择题", None, False)],
            )
            foreign = await _seed_file(
                db,
                user_id=other,
                notebook_id=other_notebook,
                filename="别人的课件.pdf",
                chunks=[("分页置换", 1, True)],
            )

            service = QuizGenerationService(session_factory=db)

            assert await service.validate_file_ids(
                notebook_id=notebook_id,
                user_id=user,
                file_ids=[usable],
            ) == [usable]

            with pytest.raises(BadRequestError):
                await service.validate_file_ids(
                    notebook_id=notebook_id,
                    user_id=user,
                    file_ids=[foreign],
                )

            with pytest.raises(BadRequestError):
                await service.validate_file_ids(
                    notebook_id=notebook_id,
                    user_id=user,
                    file_ids=[disabled],
                )

            with pytest.raises(BadRequestError):
                await service.validate_file_ids(
                    notebook_id=notebook_id,
                    user_id=user,
                    file_ids=[no_vector],
                )

            with pytest.raises(BadRequestError) as rejected:
                await service.validate_file_ids(
                    notebook_id=notebook_id,
                    user_id=user,
                    file_ids=[exam],
                )
            assert "试卷不能作为出题来源" in str(rejected.value)

            assert await service.validate_file_ids(
                notebook_id=notebook_id, user_id=user, file_ids=None
            ) == [usable]
        finally:
            await cleanup_user(db, user)
            await cleanup_user(db, other)


@requires_db
@pytest.mark.asyncio
async def test_create_rejects_file_ids_with_400_and_empty_notebook(
    monkeypatch, tmp_path
):
    """接口层：非法 file_ids → 400；一本没有课件的笔记本 → 400「没有可出题的课件」。

    接口只负责把服务层的异常翻成状态码，但这条仍是端到端验的：前端拿到的是
    400 而不是 500/422。试卷那一条（勾了 exam 文件）同理——它是 S5 之后**唯一**
    会被「类别不符」挡下的情形。
    """

    async def _noop(set_id: str) -> None:  # noqa: ARG001
        return None

    from modules.quiz import worker as quiz_generation_worker

    monkeypatch.setattr(quiz_generation_worker, "process_quiz_set", _noop)

    user = unique_user("t_qm_api")
    async with make_db() as db:
        try:
            async with make_client(monkeypatch, db, tmp_path / "store") as (client, *_):
                headers = headers_for(user)
                created = await client.post(
                    "/api/notebooks", json={"title": "没资料"}, headers=headers
                )
                empty_notebook = created.json()["notebook_id"]

                pipe = await client.post(
                    "/api/quiz-sets",
                    json={
                        "notebook_id": empty_notebook,
                        "requested_count": 2,
                        "source": "material",
                    },
                    headers=headers,
                )
                assert pipe.status_code == 400, pipe.text
                assert "没有可出题的课件" in pipe.text

                exam = await _seed_file(
                    db,
                    user_id=user,
                    notebook_id=empty_notebook,
                    filename="2023期末.pdf",
                    category="exam",
                    chunks=[("一、选择题", None, False)],
                )
                mixed = await client.post(
                    "/api/quiz-sets",
                    json={
                        "notebook_id": empty_notebook,
                        "requested_count": 2,
                        "source": "material",
                        "file_ids": [exam],
                    },
                    headers=headers,
                )
                assert mixed.status_code == 400, mixed.text

                rejected = await client.post(
                    "/api/quiz-sets",
                    json={
                        "notebook_id": empty_notebook,
                        "requested_count": 2,
                        "source": "material",
                        "file_ids": [exam],
                    },
                    headers=headers,
                )
                assert rejected.status_code == 400, rejected.text
                assert "试卷不能作为出题来源" in rejected.text
        finally:
            await cleanup_user(db, user)




@requires_db
@pytest.mark.asyncio
async def test_search_returns_only_chunks_of_selected_files():
    """勾了两份、只问一份：返回的 chunk 全部来自被勾的那一份。"""
    from storage.vector_store import PgVectorStore

    user = unique_user("t_qm_search")
    async with make_db() as db:
        try:
            notebook_id = await _notebook(db, user)
            picked = await _seed_file(
                db,
                user_id=user,
                notebook_id=notebook_id,
                filename="选中.pdf",
                chunks=[("选中的片段一", 1, True), ("选中的片段二", 2, True)],
            )
            other = await _seed_file(
                db,
                user_id=user,
                notebook_id=notebook_id,
                filename="没选.pdf",
                chunks=[("没选的片段", 3, True)],
            )

            store = PgVectorStore(session_factory=db)
            vector = json.loads(one_hot(0))

            filtered = await store.search(
                vector, notebook_id, user, limit=10, file_ids=[picked]
            )
            assert {str(row["file_id"]) for row in filtered} == {picked}
            assert len(filtered) == 2

            everything = await store.search(vector, notebook_id, user, limit=10)
            assert {str(row["file_id"]) for row in everything} == {picked, other}

            exam = await _seed_file(
                db,
                user_id=user,
                notebook_id=notebook_id,
                filename="2023期末.pdf",
                category="exam",
                chunks=[("一、选择题", None, False)],
            )
            exam2 = await _seed_file(
                db,
                user_id=user,
                notebook_id=notebook_id,
                filename="2022期末.pdf",
                category="exam",
                chunks=[("一、判断题", None, False)],
            )
            listed = await store.list_exam_files(
                notebook_id, user, file_ids=[exam]
            )
            assert [row["file_id"] for row in listed] == [uuid.UUID(exam)]
            assert exam2 not in {str(row["file_id"]) for row in listed}
        finally:
            await cleanup_user(db, user)




@requires_db
@pytest.mark.asyncio
async def test_sampling_covers_the_whole_page_range_for_pdf():
    """PDF：10 页取 5 段，页码铺开在 1..10，而不是全挤在开头。"""
    user = unique_user("t_qm_sample_pdf")
    async with make_db() as db:
        try:
            notebook_id = await _notebook(db, user)
            file_id = await _seed_file(
                db,
                user_id=user,
                notebook_id=notebook_id,
                filename="数据库第 3 章.pdf",
                chunks=[(f"第 {page} 页的正文", page, True) for page in range(1, 11)],
            )

            rows = await QuizGenerationService(session_factory=db).sample_chunks(
                notebook_id=notebook_id,
                user_id=user,
                file_ids=[file_id],
                segments=5,
            )

            pages = [row["page_number"] for row in rows]
            assert len(rows) == 5
            assert min(pages) <= 2, f"样本全挤在开头：{pages}"
            assert max(pages) >= 9, f"样本没覆盖到末尾：{pages}"
            assert pages == sorted(pages)
            assert {str(row["file_id"]) for row in rows} == {file_id}
        finally:
            await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_sampling_falls_back_to_chunk_index_for_docx():
    """DOCX（page_number 全 NULL）：退回按 chunk_index 等距取。"""
    user = unique_user("t_qm_sample_docx")
    async with make_db() as db:
        try:
            notebook_id = await _notebook(db, user)
            file_id = await _seed_file(
                db,
                user_id=user,
                notebook_id=notebook_id,
                filename="操作系统.docx",
                chunks=[(f"第 {index} 段", None, True) for index in range(20)],
            )

            rows = await QuizGenerationService(session_factory=db).sample_chunks(
                notebook_id=notebook_id,
                user_id=user,
                file_ids=[file_id],
                segments=5,
            )

            indexes = [row["chunk_index"] for row in rows]
            assert len(rows) == 5
            assert all(row["page_number"] is None for row in rows)
            assert min(indexes) <= 3, f"样本全挤在开头：{indexes}"
            assert max(indexes) >= 16, f"样本没覆盖到末尾：{indexes}"
        finally:
            await cleanup_user(db, user)




def _points_payload() -> str:
    return json.dumps(
        {
            "knowledge_points": [
                {"fragment": 1, "chapter": "语法分析", "point": "LL(1) 判定条件"},
                {"fragment": 2, "chapter": "语法分析", "point": "LR(1) 项目集"},
                {"file_id": str(uuid.uuid4()), "page": 9, "chapter": "幻觉", "point": "编的概念"},
                {"fragment": 1, "chapter": "语法分析", "point": "候选概念乙"},
                {"fragment": 1, "chapter": "语法分析", "point": "第三个概念"},
                {"fragment": 99, "chapter": "语法分析", "point": "越界的概念"},
            ]
        },
        ensure_ascii=False,
    )


@requires_db
@pytest.mark.asyncio
async def test_grounded_generation_links_quizzes_to_knowledge_points(
    monkeypatch, tmp_path
):
    """一套 4 道题：知识点落库、一题一点、同点最多 2 题、出处与 prompt 齐全。"""
    user = unique_user("t_qm_grounded")
    async with make_db() as db:
        try:
            notebook_id = await _notebook(db, user)
            file_id = await _seed_file(
                db,
                user_id=user,
                notebook_id=notebook_id,
                filename="Chapter 03--语法分析.pdf",
                chunks=[
                    ("LL(1) 判定条件：每个非终结符的产生式 SELECT 集两两不交", 3, True),
                    ("LR(1) 项目集规范族与闭包", 7, True),
                ],
            )
            await _seed_message(db, notebook_id=notebook_id, role="user", content="你好")
            await _seed_message(db, notebook_id=notebook_id, role="user", content="谢谢")
            await _seed_message(
                db,
                notebook_id=notebook_id,
                role="user",
                content="帮我讲讲 LR 分析是怎么做归约的",
            )
            await _seed_message(
                db,
                notebook_id=notebook_id,
                role="assistant",
                content="LR 分析用栈保存状态，按 ACTION 表移进或归约",
                tools=["knowledge_explainer"],
            )

            chat = _ScriptedChat([(_points_payload(), "stop"), (QUIZ_JSON, "stop")])
            monkeypatch.setattr(module, "get_chat_client", lambda: chat)

            sets = QuizSetService(session_factory=db)
            created = await sets.create(
                notebook_id=notebook_id,
                user_id=user,
                requested_count=4,
                source="material",
                file_ids=[file_id],
                topic="语法分析",
            )
            set_id = created["id"]

            worker = QuizGenerationWorker(
                session_factory=db,
                sets=sets,
                generation=QuizGenerationService(session_factory=db),
            )
            await worker.process_quiz_set(set_id)

            assert await fetch_scalar(
                db, "SELECT status FROM quiz_sets WHERE id = :id", {"id": uuid.UUID(set_id)}
            ) == "completed"

            points = await fetch_all(
                db,
                "SELECT id, file_id, page, chapter, point FROM quiz_set_knowledge_points "
                "WHERE set_id = :set_id ORDER BY created_at, id",
                {"set_id": uuid.UUID(set_id)},
            )
            assert [(row["page"], row["point"]) for row in points] == [
                (3, "LL(1) 判定条件"),
                (7, "LR(1) 项目集"),
                (3, "候选概念乙"),
            ]
            assert {str(row["file_id"]) for row in points} == {file_id}
            assert {row["chapter"] for row in points} == {"语法分析"}

            quizzes = await fetch_all(
                db,
                "SELECT id, knowledge_point_id, source_file_id, source_pages "
                "FROM quizzes WHERE set_id = :set_id ORDER BY created_at, id",
                {"set_id": uuid.UUID(set_id)},
            )
            assert len(quizzes) == 4
            point_ids = [str(row["knowledge_point_id"]) for row in quizzes]
            assert all(point_id != "None" for point_id in point_ids)
            counts = {point_id: point_ids.count(point_id) for point_id in set(point_ids)}
            assert counts == {
                str(points[0]["id"]): 2,
                str(points[1]["id"]): 1,
                str(points[2]["id"]): 1,
            }

            quiz_rows = await fetch_all(
                db,
                "SELECT source_chunk_ids, source_pages, source_file_id FROM quizzes "
                "WHERE set_id = :set_id ORDER BY created_at, id",
                {"set_id": uuid.UUID(set_id)},
            )
            assert {str(row["source_file_id"]) for row in quiz_rows} == {file_id}
            assert [row["source_pages"] for row in quiz_rows] == [[3], [7], [3], [3]]
            page_chunks = {
                row["page_number"]: str(row["id"])
                for row in await fetch_all(
                    db,
                    "SELECT id, page_number FROM chunks WHERE file_id = :file_id",
                    {"file_id": uuid.UUID(file_id)},
                )
            }
            assert [row["source_chunk_ids"] for row in quiz_rows] == [
                [page_chunks[3]],
                [page_chunks[7]],
                [page_chunks[3]],
                [page_chunks[3]],
            ]

            extraction = chat.calls[0]["prompt"]
            assert "[片段 1] 《Chapter 03--语法分析.pdf》第 3 页" in extraction
            assert "这次出题的方向是「语法分析」" in extraction
            assert "学生最近在学：帮我讲讲 LR 分析是怎么做归约的" in extraction
            assert "你好" not in extraction and "谢谢" not in extraction

            first = chat.calls[1]["prompt"]
            second = chat.calls[2]["prompt"]
            assert first.startswith("生成一道 语法分析 题目。")
            assert "本题只考这一个知识点：语法分析 / LL(1) 判定条件" in first
            assert "第 3 页" in first and "LL(1) 判定条件：每个非终结符" in first
            assert "不要出现来源编号" in first
            assert "看起来合理但确实错误" in first
            assert "第一范式" not in first
            assert "已经出过的题目" not in first
            assert "已经出过的题目" in second
            assert "LR 分析用栈保存状态" not in first
            assert "帮我讲讲 LR 分析" not in first

            assert set(chat.budgets) == {32000}

            async with make_client(monkeypatch, db, tmp_path / "store") as (client, *_):
                detail = await client.get(
                    f"/api/quiz-sets/{set_id}", headers=headers_for(user)
                )
                assert detail.status_code == 200, detail.text
                body = detail.json()
                assert [
                    (item["chapter"], item["point"], item["page"])
                    for item in body["knowledge_points"]
                ] == [
                    ("语法分析", "LL(1) 判定条件", 3),
                    ("语法分析", "LR(1) 项目集", 7),
                    ("语法分析", "候选概念乙", 3),
                ]
                assert set(body["knowledge_points"][0]) == {
                    "id",
                    "file_id",
                    "page",
                    "chapter",
                    "point",
                    "section_idx",
                    "point_id",
                    "reference_questions",
                }
                assert {quiz["knowledge_point_id"] for quiz in body["quizzes"]} == set(
                    point_ids
                )
        finally:
            await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_truncated_generation_is_logged_apart(monkeypatch, capfd):
    """被截断（finish_reason='length'）时单独记日志，便于统计截断率（§4）。

    推理型网关把预算花在思考上时正文为空，这里同时验两件事：同一个预算重试一次
    （不为省钱翻倍），以及两次都空才抛异常。
    """

    class _EmptyChat:
        def __init__(self) -> None:
            self.max_tokens: list[int] = []

        def text_with_finish_reason(
            self, messages, *, session_id=None, temperature=None, max_tokens=None,
            deadline_at=None, stage=None
        ):
            self.max_tokens.append(max_tokens)
            return "", "length"

    from exceptions import ValidationError

    user = unique_user("t_qm_truncated")
    async with make_db() as db:
        try:
            notebook_id = await _notebook(db, user)
            sets = QuizSetService(session_factory=db)
            created = await sets.create(
                notebook_id=notebook_id,
                user_id=user,
                requested_count=1,
            )

            chat = _EmptyChat()
            monkeypatch.setattr(module, "get_chat_client", lambda: chat)
            claim = await sets.claim(
                created["id"], owner="test:1:aaaaaaaa", lease_seconds=60, auto_retry_limit=1
            )

            with pytest.raises(ValidationError):
                await module.QuizGenerationService(
                    session_factory=db
                ).generate_quiz_with_verification(
                    set_id=created["id"],
                    slot=0,
                    lease_token=claim["lease_token"],
                )

            assert chat.max_tokens == [32000] * 6
            out = capfd.readouterr().out
            assert "quiz_llm_retry" in out
            assert "quiz_generation_truncated" in out
            assert "quiz_json_incomplete" in out
        finally:
            await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_knowledge_point_failure_degrades_instead_of_failing_the_set(
    monkeypatch, capfd
):
    """提炼两次都回空正文 → 降级按片段出题，套卡照样 completed（不是 0 道）。"""
    user = unique_user("t_qm_degrade")
    async with make_db() as db:
        try:
            notebook_id = await _notebook(db, user)
            file_id = await _seed_file(
                db,
                user_id=user,
                notebook_id=notebook_id,
                filename="Chapter 03--词法分析.pdf",
                chunks=[
                    ("正则表达式到 NFA 的 Thompson 构造", 2, True),
                    ("DFA 最小化：划分等价类", 5, True),
                ],
            )

            chat = _ScriptedChat([("", "length"), ("", "length"), (QUIZ_JSON, "stop")])
            monkeypatch.setattr(module, "get_chat_client", lambda: chat)

            sets = QuizSetService(session_factory=db)
            created = await sets.create(
                notebook_id=notebook_id,
                user_id=user,
                requested_count=2,
                source="material",
                file_ids=[file_id],
            )
            set_id = created["id"]

            worker = QuizGenerationWorker(
                session_factory=db,
                sets=sets,
                generation=QuizGenerationService(session_factory=db),
            )
            await worker.process_quiz_set(set_id)

            row = (
                await fetch_all(
                    db,
                    "SELECT status, generated_count, error_message FROM quiz_sets "
                    "WHERE id = :id",
                    {"id": uuid.UUID(set_id)},
                )
            )[0]
            assert row["status"] == "completed"
            assert row["generated_count"] == 2
            assert row["error_message"] == "知识点提炼失败，已降级"

            assert await fetch_scalar(
                db,
                "SELECT COUNT(*) FROM quiz_set_knowledge_points WHERE set_id = :id",
                {"id": uuid.UUID(set_id)},
            ) == 0

            quizzes = await fetch_all(
                db,
                "SELECT knowledge_point_id, source_file_id, source_pages FROM quizzes "
                "WHERE set_id = :id ORDER BY created_at, id",
                {"id": uuid.UUID(set_id)},
            )
            assert [row_["knowledge_point_id"] for row_ in quizzes] == [None, None]
            assert {str(row_["source_file_id"]) for row_ in quizzes} == {file_id}
            assert [row_["source_pages"] for row_ in quizzes] == [[2], [5]]

            assert chat.budgets[:2] == [32000, 32000]
            assert "quiz_knowledge_points_degraded" in capfd.readouterr().out
        finally:
            await cleanup_user(db, user)


def _rate_limited_chat(quiz_calls: list[int]):
    import httpx

    from infra.llm.chat import ChatClient

    def handler(request: httpx.Request) -> httpx.Response:
        prompt = json.loads(request.content)["messages"][0]["content"]
        if "knowledge_points" in prompt:
            return httpx.Response(429, json={"error": {"message": "限流"}})
        quiz_calls.append(1)
        payload = json.loads(QUIZ_JSON)
        payload["question"] = f"{payload['question']}（第 {len(quiz_calls)} 次）"
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-test",
                "object": "chat.completion",
                "created": 0,
                "model": "test-model",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": json.dumps(payload, ensure_ascii=False)},
                        "finish_reason": "stop",
                    }
                ],
            },
        )

    return ChatClient(
        base_url="https://provider.invalid/v1",
        api_key="test-key",
        model="test-model",
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )


@requires_db
@pytest.mark.asyncio
async def test_knowledge_point_rate_limit_degrades_instead_of_failing_the_set(
    monkeypatch, capfd
):
    """提炼被网关一直 429 → 重试用尽后仍**降级**，套卡 completed +「已降级」。

    改前红：`prepare_quiz_sources` 只 `except ValidationError`，而 429 重试用尽后
    冒上来的是 UpstreamError（改前是 openai.APIStatusError），于是整张卡 failed、
    0 道题——比改造前更糟（改造前这条 429 还能降级）。
    """
    from infra.llm import policy

    user = unique_user("t_qm_429_degrade")
    async with make_db() as db:
        try:
            notebook_id = await _notebook(db, user)
            file_id = await _seed_file(
                db,
                user_id=user,
                notebook_id=notebook_id,
                filename="Chapter 03--词法分析.pdf",
                chunks=[
                    ("正则表达式到 NFA 的 Thompson 构造", 2, True),
                    ("DFA 最小化：划分等价类", 5, True),
                ],
            )

            quiz_calls: list[int] = []
            monkeypatch.setattr(
                module, "get_chat_client", lambda: _rate_limited_chat(quiz_calls)
            )
            monkeypatch.setattr(policy, "_sleep", lambda _seconds: None)

            sets = QuizSetService(session_factory=db)
            created = await sets.create(
                notebook_id=notebook_id,
                user_id=user,
                requested_count=2,
                source="material",
                file_ids=[file_id],
            )
            set_id = created["id"]

            worker = QuizGenerationWorker(
                session_factory=db,
                sets=sets,
                generation=QuizGenerationService(session_factory=db),
            )
            await worker.process_quiz_set(set_id)

            row = (
                await fetch_all(
                    db,
                    "SELECT status, generated_count, error_message FROM quiz_sets "
                    "WHERE id = :id",
                    {"id": uuid.UUID(set_id)},
                )
            )[0]
            assert row["status"] == "completed"
            assert row["generated_count"] == 2
            assert row["error_message"] == "知识点提炼失败，已降级"
            assert "quiz_knowledge_points_degraded" in capfd.readouterr().out
        finally:
            await cleanup_user(db, user)




@pytest.mark.unit
def test_plan_takes_one_point_per_quiz_and_caps_at_two():
    """轮流分配：先每个点 1 题，再第 2 轮；同一个点绝不出第 3 题（§8）。"""
    points = [{"id": f"p{index}", "point": f"知识点{index}"} for index in range(3)]

    plan = module._plan_quiz_sources(points, {}, 5)
    assert [item["id"] for item in plan] == ["p0", "p1", "p2", "p0", "p1"]

    plan = module._plan_quiz_sources(points, {"p0": 1}, 3)
    assert [item["id"] for item in plan] == ["p1", "p2", "p0"]

    plan = module._plan_quiz_sources(points, {"p0": 2, "p1": 2, "p2": 2}, 5)
    assert plan == []


@pytest.mark.unit
def test_normalize_points_uses_fragment_number_and_caps_two_per_page():
    """知识点归一：按片段编号定位、编造的 id/越界片段丢掉、同页最多 2 个。

    真实链路上模型回显 file_id 全是编的（它只见过片段正文），所以主寻址方式是
    `fragment`；`file_id` + `page` 只是兼容入口。
    """
    file_id = str(uuid.uuid4())
    chunks = [
        {"file_id": uuid.UUID(file_id), "page_number": 3},
        {"file_id": uuid.UUID(file_id), "page_number": None},
    ]
    payload = {
        "knowledge_points": [
            {"fragment": 1, "chapter": "", "point": "概念甲"},
            {"fragment": 1, "chapter": "章", "point": "概念乙"},
            {"fragment": 1, "chapter": "章", "point": "概念丙"},
            {"fragment": 99, "chapter": "章", "point": "越界"},
            {"file_id": str(uuid.uuid4()), "page": 3, "point": "编的"},
            {"fragment": 2, "chapter": "章", "point": "概念丁"},
        ]
    }

    points = module._normalize_points(payload, chunks)
    assert [(item["page"], item["point"]) for item in points] == [
        (3, "概念甲"),
        (3, "概念乙"),
        (None, "概念丁"),
    ]
    assert {item["file_id"] for item in points} == {file_id}
    assert points[0]["chapter"] == "未标注"


@pytest.mark.unit
def test_session_context_prefers_tool_turn_then_meaningful_questions():
    """§3.4：优先工具那一轮的问与答；否则最近 3 条有效提问；都没有就不带。"""
    rows_with_tool = [
        {"role": "assistant", "content": "LR 用栈和 ACTION 表", "selected_tools": ["knowledge_explainer"]},
        {"role": "user", "content": "帮我讲讲 LR 分析", "selected_tools": None},
        {"role": "user", "content": "你好", "selected_tools": None},
    ]
    assert module._pick_session_context(rows_with_tool) == "帮我讲讲 LR 分析 / LR 用栈和 ACTION 表"

    plain = [
        {"role": "user", "content": "你好", "selected_tools": None},
        {"role": "assistant", "content": "你好，有什么可以帮你", "selected_tools": ["quiz_generator"]},
        {"role": "user", "content": "B+ 树和哈希索引的区别", "selected_tools": None},
        {"role": "user", "content": "谢谢", "selected_tools": None},
        {"role": "user", "content": "事务的隔离级别有几种", "selected_tools": None},
    ]
    assert module._pick_session_context(plain) == "B+ 树和哈希索引的区别；事务的隔离级别有几种"

    assert module._pick_session_context([]) is None
    assert (
        module._pick_session_context(
            [{"role": "user", "content": "嗯", "selected_tools": None}]
        )
        is None
    )


@pytest.mark.unit
@pytest.mark.asyncio
async def test_empty_content_retries_once_on_the_same_budget(monkeypatch):
    """正文为空（推理吃光预算）→ 同一预算再试一次，成了解析返回、不成抛异常。"""

    class _Chat:
        def __init__(self, script):
            self._script = script
            self.max_tokens: list[int] = []
            self.reasons: list[str] = []

        def text_with_finish_reason(
            self, messages, *, session_id=None, temperature=None, max_tokens=None,
            deadline_at=None, stage=None
        ):
            self.max_tokens.append(max_tokens)
            content, reason = self._script[min(len(self.max_tokens), len(self._script)) - 1]
            self.reasons.append(reason)
            return content, reason

    chat = _Chat([("", "length"), (QUIZ_JSON, "stop")])
    monkeypatch.setattr(module, "get_chat_client", lambda: chat)
    payload = await module.QuizGenerationService()._ask_json(
        "prompt",
        stage="quiz",
        session_id=None,
        temperature=0.7,
        deadline_at=time.monotonic() + 10,
    )
    assert payload["question"].startswith("LR(1)")
    assert chat.max_tokens == [32000, 32000]
    assert chat.reasons == ["length", "stop"]

    from exceptions import ValidationError

    chat = _Chat([("", "length")])
    monkeypatch.setattr(module, "get_chat_client", lambda: chat)
    with pytest.raises(ValidationError):
        await module.QuizGenerationService()._ask_json(
            "prompt",
            stage="knowledge_points",
            session_id=None,
            temperature=0.3,
            deadline_at=time.monotonic() + 10,
        )
    assert chat.max_tokens == [32000, 32000]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_quiz_call_gets_the_single_and_step_budgets(monkeypatch):
    """出题一次调用 150s；单题总闸更紧时按总闸算（3 次重试共用同一个闸）。

    改前这两层都没有参数，客户端只有一个 300s 的 SDK 读超时；出题单道的最坏耗时
    是 3×2×3×300s = 5400s（R2 §1.3 与 audit-agent-fallbacks.md §2.2 各推过一次）。
    """
    recorded: list[dict] = []

    class _Chat:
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
            recorded.append({"deadline_at": deadline_at, "stage": stage})
            return QUIZ_JSON, "stop"

    monkeypatch.setattr(module, "get_chat_client", lambda: _Chat())
    service = module.QuizGenerationService()

    before = time.monotonic()
    await service._generate_quiz_by_llm()
    assert recorded[0]["stage"] == "quiz"
    assert 0 < recorded[0]["deadline_at"] - before <= module._QUIZ_LLM_BUDGET_S + 1

    before = time.monotonic()
    await service._generate_quiz_by_llm(
        step_deadline_at=before + 20
    )
    assert recorded[1]["deadline_at"] - before <= 20.5, "总闸更紧时要被它压住"


@pytest.mark.unit
def test_prompts_cut_excerpts_to_the_limit():
    """进 prompt 的片段按上限裁剪（不再整页塞进去），抽样与库里的全文不动。"""
    tail = "【这一段在被裁掉的尾部，不该进 prompt】"
    long_text = "词法分析把字符流切成记号。" * 400 + tail
    assert len(long_text) > module._EXCERPT_CHARS

    extraction = module._render_extraction_prompt(
        [{"doc_title": "本章.pdf", "page_number": 4, "content": long_text}]
    )
    assert "…" in extraction
    assert tail not in extraction
    assert long_text[: module._EXCERPT_CHARS] in extraction

    quiz_prompt = module._render_quiz_prompt(
        topic=None,
        evidence=[{"text": long_text, "doc_title": "本章.pdf", "page_number": 4}],
    )
    assert tail not in quiz_prompt
    assert "第 4 页" in quiz_prompt

    short = module._render_extraction_prompt(
        [{"doc_title": "本章.pdf", "page_number": 4, "content": "NFA 到 DFA 的子集构造"}]
    )
    assert "NFA 到 DFA 的子集构造" in short and "…" not in short

