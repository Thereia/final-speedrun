"""按勾选的资料出题：入参校验、抽样、知识点、生成计划（真实 PostgreSQL）。

钉住的是设计文档 docs/quiz-gen-from-materials.md 里的六条硬约束，一条一段：

1. `file_ids` 的四种非法情况各自 400，空选择且没有可用课件也 400（§2.2）
2. 检索端口按文件过滤：勾了哪几份，返回的就只来自那几份
3. 抽样按页码分层：PDF 的样本覆盖全范围（不是全挤开头），DOCX 退回 chunk_index
4. 知识点落库 + 一题一点 + 同一个点最多 2 题（§3.3 / §4 / §8）
5. evidence 非空时 prompt 里出现片段与页码，`source_pages` / `source_file_id` 落库
6. `max_tokens == 2000`，被截断（`finish_reason='length'`）时日志里有标记

LLM 全部在进程里替掉：问答客户端换成脚本化替身（第 1 次回知识点，之后回题目），
智谱校验换成假客户端。一条网络请求都不发。
"""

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
from services import quiz_generation_service as module
from services.notebook_service import NotebookService
from services.quiz_generation_service import QuizGenerationService
from services.quiz_set_service import QuizSetService
from workers.quiz_generation_worker import QuizGenerationWorker

DIM = 2048


# ==========================================================================
# 造数与替身
# ==========================================================================


def one_hot(index: int) -> str:
    """单位向量的 pgvector 字面量（同一 index 的两条余弦距离为 0）。"""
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
    """建一条 files + notebook_files + 若干 chunks，返回 file_id。

    chunks 每项是 (正文, 页码, 有没有向量)。试卷/作业本来就不向量化，
    传 (正文, None, False) 就是真实的试卷形状。
    """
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
                # 同一用户同一用途下 sha256 唯一：每份文件给一个新值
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
    """往笔记本里塞一条消息（会话上下文的原料）。

    每条消息单独一个事务，所以 `now()` 会递增：后插入的更新，正好对上「新→旧」
    的读取顺序。
    """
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
    """按剧本回话的问答客户端替身：剧本项是 (正文, finish_reason)，用完重复最后一项。

    记录每次请求的 prompt、预算与 temperature，用例据此断言「知识点/片段进没进
    prompt」「预算是不是一次给够」「空正文时有没有重试」。
    """

    def __init__(self, script: list[tuple[str, str]]) -> None:
        self.calls: list[dict] = []
        self._script = script

    def text_with_finish_reason(
        self, messages, *, session_id=None, temperature=None, max_tokens=None,
        deadline_at=None, stage=None
    ):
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
    """给题目剧本的题干带上调用序号。

    R1 之后 `_save_quiz` 会按 `(set_id, question)` 查重（命中就不插入，返回已有行）。
    这段剧本每次都回同一个 QUIZ_JSON，不区分的话同一套卡里的第 2 道起全被判成重复题，
    用例就从「一题一点 / 出处落库」变成在验查重了。知识点那段剧本没有 question
    字段，原样返回。
    """
    try:
        payload = json.loads(content)
    except (TypeError, ValueError):
        return content
    if not isinstance(payload, dict) or "question" not in payload:
        return content
    payload["question"] = f"{payload['question']}（第 {call_no} 道）"
    return json.dumps(payload, ensure_ascii=False)


class _FakeVerdictChat:
    """替掉难度校验的 ChatClient：只实现 text()，一律回 medium（不联网）。"""

    def __init__(self, verdict: str = "medium") -> None:
        self._verdict = verdict
        self.calls: list[dict] = []

    def text(
        self,
        messages,
        *,
        session_id=None,
        temperature=None,
        max_tokens=None,
        deadline_at,
        stage,
    ):
        self.calls.append(
            {
                "prompt": messages[0]["content"],
                "max_tokens": max_tokens,
                "deadline_at": deadline_at,
                "stage": stage,
            }
        )
        return self._verdict


# ==========================================================================
# 1. file_ids 校验（§2.2）：四种非法情况 + 空选择
# ==========================================================================


@requires_db
@pytest.mark.asyncio
async def test_validate_file_ids_rejects_four_kinds_and_allows_exam_without_chunks():
    """越权 / 未启用 / 没向量 / 类别不符 → 400；试卷没有 chunks 也能过。

    「试卷没有 chunks」这条是前端对过口径的：考试类文件本来就不切块，拿 embedding
    去卡它会让试卷出题 100% 被拒。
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

            # 合法：课件有向量 → 通过
            assert await service.validate_file_ids(
                notebook_id=notebook_id,
                user_id=user,
                source="material",
                file_ids=[usable],
            ) == [usable]

            # 越权：别的笔记本里的文件
            with pytest.raises(BadRequestError):
                await service.validate_file_ids(
                    notebook_id=notebook_id,
                    user_id=user,
                    source="material",
                    file_ids=[foreign],
                )

            # 未启用
            with pytest.raises(BadRequestError):
                await service.validate_file_ids(
                    notebook_id=notebook_id,
                    user_id=user,
                    source="material",
                    file_ids=[disabled],
                )

            # 没有向量
            with pytest.raises(BadRequestError):
                await service.validate_file_ids(
                    notebook_id=notebook_id,
                    user_id=user,
                    source="material",
                    file_ids=[no_vector],
                )

            # 类别不符：试卷当课件传
            with pytest.raises(BadRequestError):
                await service.validate_file_ids(
                    notebook_id=notebook_id,
                    user_id=user,
                    source="material",
                    file_ids=[exam],
                )

            # 缺省 = 该来源下全部可用文件（课件只算有向量的那份）
            assert await service.validate_file_ids(
                notebook_id=notebook_id, user_id=user, source="material", file_ids=None
            ) == [usable]

            # 试卷：没有 chunks 也能通过；缺省时列全部试卷
            assert await service.validate_file_ids(
                notebook_id=notebook_id,
                user_id=user,
                source="past_exam",
                file_ids=[exam],
            ) == [exam]
            assert await service.validate_file_ids(
                notebook_id=notebook_id,
                user_id=user,
                source="past_exam",
                file_ids=None,
            ) == [exam]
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
    400 而不是 500/422。
    """

    async def _noop(set_id: str) -> None:  # noqa: ARG001
        return None

    from workers import quiz_generation_worker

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
                        "difficulty": "medium",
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
                        "difficulty": "medium",
                        "source": "material",
                        "file_ids": [exam],
                    },
                    headers=headers,
                )
                assert mixed.status_code == 400, mixed.text

                # 试卷来源、没有 chunks 的试卷文件：能受理（前端口径同此）
                accepted = await client.post(
                    "/api/quiz-sets",
                    json={
                        "notebook_id": empty_notebook,
                        "requested_count": 2,
                        "difficulty": "medium",
                        "source": "past_exam",
                        "file_ids": [exam],
                    },
                    headers=headers,
                )
                assert accepted.status_code == 201, accepted.text
                assert accepted.json()["status"] == "pending"
                assert await fetch_scalar(
                    db,
                    "SELECT source_file_ids FROM quiz_sets WHERE id = :id",
                    {"id": uuid.UUID(accepted.json()["id"])},
                ) == [exam]
        finally:
            await cleanup_user(db, user)


# ==========================================================================
# 2. 检索端口按文件过滤
# ==========================================================================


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

            # file_ids=None：行为与改造前一致，两份都返回
            everything = await store.search(vector, notebook_id, user, limit=10)
            assert {str(row["file_id"]) for row in everything} == {picked, other}

            # 试卷列表同样支持按文件过滤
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


# ==========================================================================
# 3. 抽样：PDF 分层、DOCX 兜底
# ==========================================================================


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


# ==========================================================================
# 4-6. 端到端：知识点、一题一点、出处、prompt 与截断
# ==========================================================================


def _points_payload() -> str:
    """模型该回的形状：用 fragment 编号定位，不猜 file_id（真实链路就是这么回的）。

    混进一条编造的 file_id 与一条越界片段编号、再给片段 1 塞第 3 个概念，
    这三条都必须被丢掉。
    """
    return json.dumps(
        {
            "knowledge_points": [
                {"fragment": 1, "chapter": "语法分析", "point": "LL(1) 判定条件"},
                {"fragment": 2, "chapter": "语法分析", "point": "LR(1) 项目集"},
                # 模型自己编的 file_id：必须被丢掉，否则会写成外键违规
                {"file_id": str(uuid.uuid4()), "page": 9, "chapter": "幻觉", "point": "编的概念"},
                {"fragment": 1, "chapter": "语法分析", "point": "候选概念乙"},
                # 片段 1（第 3 页）上第 3 个概念：超过「每片段最多 2 个」，丢掉
                {"fragment": 1, "chapter": "语法分析", "point": "第三个概念"},
                # 片段编号越界：同样丢掉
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
            # 会话上下文：最近用过「讲解」，更早有两条纯问候（应被过滤掉）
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
            monkeypatch.setattr(module, "_glm_verify_client", lambda: _FakeVerdictChat())

            sets = QuizSetService(session_factory=db)
            created = await sets.create(
                notebook_id=notebook_id,
                user_id=user,
                requested_count=4,
                difficulty="medium",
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

            # --- 知识点落库：编造的 file_id 与「每页第 3 个」都被丢掉，按提炼顺序存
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

            # --- 一题一点、同点最多 2 题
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
                str(points[0]["id"]): 2,  # 第 1 个点在第二轮又轮到了
                str(points[1]["id"]): 1,
                str(points[2]["id"]): 1,
            }

            # --- 出处落库：文件、页码、片段 id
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

            # --- 知识点提炼 prompt：片段带页码、方向、会话上下文都在
            extraction = chat.calls[0]["prompt"]
            assert "[片段 1] 《Chapter 03--语法分析.pdf》第 3 页" in extraction
            assert "这次出题的方向是「语法分析」" in extraction
            assert "学生最近在学：帮我讲讲 LR 分析是怎么做归约的" in extraction
            assert "你好" not in extraction and "谢谢" not in extraction

            # --- 出题 prompt：知识点 + 支撑片段 + 页码 + 已出题干，且不带会话口语
            first = chat.calls[1]["prompt"]
            second = chat.calls[2]["prompt"]
            assert first.startswith("生成一道 中等（需要多步推理或组合概念，5-10 分钟） 的 语法分析 题目。")
            assert "本题只考这一个知识点：语法分析 / LL(1) 判定条件" in first
            assert "第 3 页" in first and "LL(1) 判定条件：每个非终结符" in first
            assert "不要出现来源编号" in first
            # 凭常识出题那段「关系数据库 1NF」示例不进按知识点出题的 prompt
            assert "第一范式" not in first
            assert "已经出过的题目" not in first
            assert "已经出过的题目" in second
            assert "LR 分析用栈保存状态" not in first  # 会话上下文不进题目 prompt
            assert "帮我讲讲 LR 分析" not in first

            # --- 预算：两个阶段都一次给够 32000（不为省几分钱卡死）
            assert set(chat.budgets) == {32000}

            # --- 详情接口：知识点清单 + 每题的知识点指向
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
                difficulty="medium",
            )

            chat = _EmptyChat()
            monkeypatch.setattr(module, "get_chat_client", lambda: chat)
            monkeypatch.setattr(module, "_glm_verify_client", lambda: _FakeVerdictChat())
            claim = await sets.claim(
                created["id"], owner="test:1:aaaaaaaa", lease_seconds=60, auto_retry_limit=1
            )

            with pytest.raises(ValidationError):
                await module.QuizGenerationService(
                    session_factory=db
                ).generate_quiz_with_verification(
                    set_id=created["id"],
                    difficulty="medium",
                    slot=0,
                    lease_token=claim["lease_token"],
                )

            # 每次生成 = 一次调用 + 一次同预算重试；3 次生成尝试 → 6 次，预算不变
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

            # 前两次（提炼 + 同预算重试）空正文；之后出题正常回 JSON
            chat = _ScriptedChat([("", "length"), ("", "length"), (QUIZ_JSON, "stop")])
            monkeypatch.setattr(module, "get_chat_client", lambda: chat)
            monkeypatch.setattr(module, "_glm_verify_client", lambda: _FakeVerdictChat())

            sets = QuizSetService(session_factory=db)
            created = await sets.create(
                notebook_id=notebook_id,
                user_id=user,
                requested_count=2,
                difficulty="medium",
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
            # 关键行为：整批不崩，题照出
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
            # 没有知识点可挂，但出处照旧落库（题目仍基于勾选的片段）
            assert [row_["knowledge_point_id"] for row_ in quizzes] == [None, None]
            assert {str(row_["source_file_id"]) for row_ in quizzes} == {file_id}
            assert [row_["source_pages"] for row_ in quizzes] == [[2], [5]]

            # 提炼两次都在同一个预算上重试
            assert chat.budgets[:2] == [32000, 32000]
            assert "quiz_knowledge_points_degraded" in capfd.readouterr().out
        finally:
            await cleanup_user(db, user)


def _rate_limited_chat(quiz_calls: list[int]):
    """真 ChatClient + MockTransport：提炼的请求一律 429，出题的请求回 JSON。

    为什么用真客户端而不是替身：这条用例要钉的正是「网关 429 用尽重试之后抛哪种
    异常」，替身抛什么由用例自己决定，测不出异常族换了之后业务分支还接不接得住。
    """
    import httpx

    from llm.chat import ChatClient

    def handler(request: httpx.Request) -> httpx.Response:
        prompt = json.loads(request.content)["messages"][0]["content"]
        if "knowledge_points" in prompt:
            return httpx.Response(429, json={"error": {"message": "限流"}})
        quiz_calls.append(1)
        # 每个槽位必须拿到不同题干：R3 之后题按 (set_id, slot) 落库，
        # 同一道题重复回两次会被「同套同题」查重挡掉，第二槽就没有行，
        # 终态按行数推导会变成 partial，测不到本条要验的「降级仍然完成」。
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
    from llm import policy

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
            monkeypatch.setattr(module, "_glm_verify_client", lambda: _FakeVerdictChat())
            # 退避不真睡：这条用例只关心「重试用尽之后业务层接不接得住」
            monkeypatch.setattr(policy, "_sleep", lambda _seconds: None)

            sets = QuizSetService(session_factory=db)
            created = await sets.create(
                notebook_id=notebook_id,
                user_id=user,
                requested_count=2,
                difficulty="medium",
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


# ==========================================================================
# 纯函数：轮流出题计划 / 知识点归一 / 会话上下文
# ==========================================================================


@pytest.mark.unit
def test_plan_takes_one_point_per_quiz_and_caps_at_two():
    """轮流分配：先每个点 1 题，再第 2 轮；同一个点绝不出第 3 题（§8）。"""
    points = [{"id": f"p{index}", "point": f"知识点{index}"} for index in range(3)]

    plan = module._plan_quiz_sources(points, {}, 5)
    assert [item["id"] for item in plan] == ["p0", "p1", "p2", "p0", "p1"]

    # 已经出过一次的点排在后面：补缺额时接着上次的进度排，不把前面的点再出一遍
    plan = module._plan_quiz_sources(points, {"p0": 1}, 3)
    assert [item["id"] for item in plan] == ["p1", "p2", "p0"]

    # 知识点不够时少出题，而不是给同一个点出第 3 题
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
        {"file_id": uuid.UUID(file_id), "page_number": None},  # DOCX 片段
    ]
    payload = {
        "knowledge_points": [
            {"fragment": 1, "chapter": "", "point": "概念甲"},
            {"fragment": 1, "chapter": "章", "point": "概念乙"},
            {"fragment": 1, "chapter": "章", "point": "概念丙"},  # 同页第 3 个 → 丢
            {"fragment": 99, "chapter": "章", "point": "越界"},  # 编号越界 → 丢
            {"file_id": str(uuid.uuid4()), "page": 3, "point": "编的"},  # 编造 → 丢
            {"fragment": 2, "chapter": "章", "point": "概念丁"},  # DOCX → 没有页
        ]
    }

    points = module._normalize_points(payload, chunks)
    assert [(item["page"], item["point"]) for item in points] == [
        (3, "概念甲"),
        (3, "概念乙"),
        (None, "概念丁"),
    ]
    assert {item["file_id"] for item in points} == {file_id}
    # chapter 缺省落成「未标注」，不是空串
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
    # quiz_generator 不在「考点分析/讲解/类比/对比」里，退回有效提问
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

    # 第一次空正文，第二次拿到真题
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
    assert chat.max_tokens == [32000, 32000]  # 预算不变，不是翻倍
    assert chat.reasons == ["length", "stop"]

    # 两次都空：只重试一次就放手（剩下的交给上层降级）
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
    await service._generate_quiz_by_llm(difficulty="medium")
    assert recorded[0]["stage"] == "quiz"
    assert 0 < recorded[0]["deadline_at"] - before <= module._QUIZ_LLM_BUDGET_S + 1

    before = time.monotonic()
    await service._generate_quiz_by_llm(
        difficulty="medium", step_deadline_at=before + 20
    )
    assert recorded[1]["deadline_at"] - before <= 20.5, "总闸更紧时要被它压住"


@pytest.mark.unit
def test_prompts_cut_excerpts_to_the_limit():
    """进 prompt 的片段按上限裁剪（不再整页塞进去），抽样与库里的全文不动。"""
    tail = "【这一段在被裁掉的尾部，不该进 prompt】"
    long_text = "词法分析把字符流切成记号。" * 400 + tail  # 远超上限
    assert len(long_text) > module._EXCERPT_CHARS

    extraction = module._render_extraction_prompt(
        [{"doc_title": "本章.pdf", "page_number": 4, "content": long_text}]
    )
    assert "…" in extraction
    assert tail not in extraction
    assert long_text[: module._EXCERPT_CHARS] in extraction

    quiz_prompt = module._render_quiz_prompt(
        difficulty="easy",
        topic=None,
        evidence=[{"text": long_text, "doc_title": "本章.pdf", "page_number": 4}],
    )
    assert tail not in quiz_prompt
    assert "第 4 页" in quiz_prompt

    # 短片段原样保留，不加省略号
    short = module._render_extraction_prompt(
        [{"doc_title": "本章.pdf", "page_number": 4, "content": "NFA 到 DFA 的子集构造"}]
    )
    assert "NFA 到 DFA 的子集构造" in short and "…" not in short
