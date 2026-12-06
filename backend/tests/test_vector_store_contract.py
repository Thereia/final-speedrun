"""VectorStore 的契约测试：真实 PostgreSQL + pgvector。

不打桩 SQL，也不断言 SQL 文本：直接建数据 → 调 ``PgVectorStore`` → 断言
可观察结果。覆盖四件事：命中、user_id 隔离（含「别人的文件被手工挂进我的
笔记本」）、is_enabled 过滤、试卷按展示名/页码读取。

库不可达时整批 skip；默认 ``pytest`` 不跑，显式要：

    cd backend
    .venv\\Scripts\\python.exe -m pytest -m integration tests/test_vector_store_contract.py -v
"""

import uuid

import pytest
from sqlalchemy import text

from notebook_test_utils import cleanup_user, unique_user
from storage.vector_store import PgVectorStore

pytestmark = pytest.mark.integration

DIM = 2048


def one_hot(index: int) -> list[float]:
    """单位向量：同一 index 的两个向量余弦距离为 0。"""
    vector = [0.0] * DIM
    vector[index] = 1.0
    return vector


async def _insert_notebook(db, *, notebook_id: uuid.UUID, user_id: str, title: str) -> None:
    async with db() as session:
        await session.execute(
            text(
                "INSERT INTO notebooks (id, user_id, title, created_at, updated_at) "
                "VALUES (:id, :user_id, :title, "
                "        now() AT TIME ZONE 'UTC', now() AT TIME ZONE 'UTC')"
            ),
            {"id": notebook_id, "user_id": user_id, "title": title},
        )


async def _attach_file(
    db,
    *,
    notebook_id: uuid.UUID,
    file_id: uuid.UUID,
    display_name: str | None,
    enabled: bool = True,
) -> None:
    async with db() as session:
        await session.execute(
            text(
                "INSERT INTO notebook_files "
                "(id, notebook_id, file_id, display_name, is_enabled, added_at) "
                "VALUES (:id, :notebook_id, :file_id, :display_name, :enabled, "
                "        now() AT TIME ZONE 'UTC')"
            ),
            {
                "id": uuid.uuid4(),
                "notebook_id": notebook_id,
                "file_id": file_id,
                "display_name": display_name,
                "enabled": enabled,
            },
        )


async def _seed_file(
    db,
    *,
    user_id: str,
    file_id: uuid.UUID,
    notebook_id: uuid.UUID,
    filename: str,
    category: str = "material",
    display_name: str | None = None,
    enabled: bool = True,
    chunks: list[tuple[int, str, list[float] | None, int | None]],
) -> None:
    """建一条 files + notebook_files + 若干 chunks。chunks 项为
    (chunk_index, content, embedding, page_number)。"""
    async with db() as session:
        await session.execute(
            text(
                "INSERT INTO files "
                "(id, user_id, sha256, original_filename, doc_type, category, "
                " file_path, size, created_at) "
                "VALUES (:id, :user_id, :sha256, :filename, 'docx', :category, "
                "        '/tmp/contract.docx', 1, now() AT TIME ZONE 'UTC')"
            ),
            {
                "id": file_id,
                "user_id": user_id,
                # 契约测试里一个文件一行，sha256 只需要满足 64 字符长度
                "sha256": uuid.uuid4().hex + uuid.uuid4().hex,
                "filename": filename,
                "category": category,
            },
        )
        await session.execute(
            text(
                "INSERT INTO notebook_files "
                "(id, notebook_id, file_id, display_name, is_enabled, added_at) "
                "VALUES (:id, :notebook_id, :file_id, :display_name, :enabled, "
                "        now() AT TIME ZONE 'UTC')"
            ),
            {
                "id": uuid.uuid4(),
                "notebook_id": notebook_id,
                "file_id": file_id,
                "display_name": display_name,
                "enabled": enabled,
            },
        )
        for chunk_index, content, embedding, page_number in chunks:
            await session.execute(
                text(
                    "INSERT INTO chunks "
                    "(id, file_id, chunk_index, content, embedding, page_number, created_at) "
                    "VALUES (:id, :file_id, :chunk_index, :content, "
                    "        CAST(:embedding AS vector), :page_number, "
                    "        now() AT TIME ZONE 'UTC')"
                ),
                {
                    "id": uuid.uuid4(),
                    "file_id": file_id,
                    "chunk_index": chunk_index,
                    "content": content,
                    "embedding": str(embedding) if embedding is not None else None,
                    "page_number": page_number,
                },
            )


# --------------------------------------------------------------------------
# search：命中、返回形状、user_id 隔离、is_enabled 过滤
# --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_search_returns_hit_with_score_title_and_location(db):
    user = unique_user("t_vec_hit")
    notebook_id, file_id = uuid.uuid4(), uuid.uuid4()
    try:
        await _insert_notebook(db, notebook_id=notebook_id, user_id=user, title="命中")
        await _seed_file(
            db,
            user_id=user,
            file_id=file_id,
            notebook_id=notebook_id,
            filename="ch3.docx",
            display_name="第一章 讲义.docx",
            chunks=[(0, "进程调度的时间片", one_hot(0), None)],
        )

        rows = await PgVectorStore(session_factory=db).search(
            one_hot(0), str(notebook_id), user, limit=5
        )

        assert len(rows) == 1
        row = rows[0]
        assert row["content"] == "进程调度的时间片"
        assert row["doc_title"] == "第一章 讲义.docx"
        assert str(row["file_id"]) == str(file_id)
        # DOCX 没有页概念：必须是 NULL（不是 0/1）
        assert row["page_number"] is None
        assert row["score"] == pytest.approx(1.0)
    finally:
        await cleanup_user(db, user)


@pytest.mark.asyncio
async def test_search_isolates_users_even_if_foreign_file_is_attached(db):
    """别人的文件被手工挂进我的笔记本时，仍然只能搜到我自己的内容。

    这正是 search SQL 里 ``f.user_id = :user_id`` 守的东西：只靠
    ``notebooks.user_id`` 拦不住「数据被写坏」的情况。
    """
    alice, bob = unique_user("t_vec_a"), unique_user("t_vec_b")
    alice_nb, bob_nb = uuid.uuid4(), uuid.uuid4()
    alice_file, bob_file = uuid.uuid4(), uuid.uuid4()
    try:
        await _insert_notebook(db, notebook_id=alice_nb, user_id=alice, title="A")
        await _insert_notebook(db, notebook_id=bob_nb, user_id=bob, title="B")
        await _seed_file(
            db,
            user_id=alice,
            file_id=alice_file,
            notebook_id=alice_nb,
            filename="alice.docx",
            chunks=[(0, "alice 的课件", one_hot(0), None)],
        )
        await _seed_file(
            db,
            user_id=bob,
            file_id=bob_file,
            notebook_id=bob_nb,
            filename="bob.docx",
            chunks=[(0, "bob 的课件", one_hot(0), None)],
        )
        # 数据写坏：把 bob 的文件挂进 alice 的笔记本
        await _attach_file(db, notebook_id=alice_nb, file_id=bob_file, display_name="bob")

        store = PgVectorStore(session_factory=db)
        rows = await store.search(one_hot(0), str(alice_nb), alice)
        assert [row["content"] for row in rows] == ["alice 的课件"]

        # 拿别人的 notebook_id 搜：笔记本归属就挡住了
        assert await store.search(one_hot(0), str(bob_nb), alice) == []

        bob_rows = await store.search(one_hot(0), str(bob_nb), bob)
        assert [row["content"] for row in bob_rows] == ["bob 的课件"]
    finally:
        await cleanup_user(db, alice)
        await cleanup_user(db, bob)


@pytest.mark.asyncio
async def test_search_and_exam_list_honor_is_enabled(db):
    user = unique_user("t_vec_toggle")
    notebook_id = uuid.uuid4()
    enabled_file, disabled_file = uuid.uuid4(), uuid.uuid4()
    enabled_exam, disabled_exam = uuid.uuid4(), uuid.uuid4()
    try:
        await _insert_notebook(db, notebook_id=notebook_id, user_id=user, title="开关")
        await _seed_file(
            db,
            user_id=user,
            file_id=enabled_file,
            notebook_id=notebook_id,
            filename="enabled.docx",
            chunks=[(0, "启用的课件内容", one_hot(0), None)],
        )
        await _seed_file(
            db,
            user_id=user,
            file_id=disabled_file,
            notebook_id=notebook_id,
            filename="disabled.docx",
            display_name="停用课件.docx",
            enabled=False,
            chunks=[(0, "停用的课件内容", one_hot(0), None)],
        )
        await _seed_file(
            db,
            user_id=user,
            file_id=enabled_exam,
            notebook_id=notebook_id,
            filename="exam-on.docx",
            category="exam",
            display_name="启用试卷.docx",
            chunks=[(0, "启用试卷内容", None, 1)],
        )
        await _seed_file(
            db,
            user_id=user,
            file_id=disabled_exam,
            notebook_id=notebook_id,
            filename="exam-off.docx",
            category="exam",
            display_name="停用试卷.docx",
            enabled=False,
            chunks=[(0, "停用试卷内容", None, 1)],
        )

        store = PgVectorStore(session_factory=db)
        rows = await store.search(one_hot(0), str(notebook_id), user)
        assert [row["content"] for row in rows] == ["启用的课件内容"]

        exams = await store.list_exam_files(str(notebook_id), user)
        assert [row["title"] for row in exams] == ["启用试卷.docx"]
    finally:
        await cleanup_user(db, user)


# --------------------------------------------------------------------------
# read_document：按展示名读取、页码范围、归属与启用状态
# --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_read_document_by_display_name_with_page_range(db):
    user, other = unique_user("t_vec_doc"), unique_user("t_vec_other")
    notebook_id, file_id = uuid.uuid4(), uuid.uuid4()
    try:
        await _insert_notebook(db, notebook_id=notebook_id, user_id=user, title="试卷")
        await _seed_file(
            db,
            user_id=user,
            file_id=file_id,
            notebook_id=notebook_id,
            filename="exam.pdf",
            category="exam",
            display_name="期中试卷.pdf",
            # 倒序插入：若 read_document 去掉 ORDER BY chunk_index，这里会按插入
            # 顺序返回 3→2→1，下面的正序断言立即变红。
            chunks=[
                (2, "第三页：附加题", None, 3),
                (1, "第二页：大题", None, 2),
                (0, "第一页：选择题", None, 1),
            ],
        )

        store = PgVectorStore(session_factory=db)

        exams = await store.list_exam_files(str(notebook_id), user)
        assert exams == [
            {
                "file_id": file_id,
                "title": "期中试卷.pdf",
                "doc_type": "docx",
                "segment_count": 3,
            }
        ]

        full = await store.read_document(str(notebook_id), user, "期中")
        assert full == (
            "（第 1 页）\n第一页：选择题\n\n"
            "（第 2 页）\n第二页：大题\n\n"
            "（第 3 页）\n第三页：附加题"
        )

        page_two = await store.read_document(
            str(notebook_id), user, "期中", page_start=2, page_end=2
        )
        assert page_two == "（第 2 页）\n第二页：大题"

        # 别人的名字与别人的身份都读不到
        assert await store.read_document(str(notebook_id), user, "期末") == ""
        assert await store.read_document(str(notebook_id), other, "期中") == ""
    finally:
        await cleanup_user(db, user)
        await cleanup_user(db, other)


@pytest.mark.asyncio
async def test_list_exam_files_sorts_by_title_not_insert_order(db):
    """倒序插入两份试卷，列表仍按 title 正序返回。"""
    user = unique_user("t_vec_title")
    notebook_id = uuid.uuid4()
    b_file, a_file = uuid.uuid4(), uuid.uuid4()
    try:
        await _insert_notebook(db, notebook_id=notebook_id, user_id=user, title="排序")
        # 先插 b 再插 a：去掉 ORDER BY title 后按插入顺序返回 b, a
        await _seed_file(
            db,
            user_id=user,
            file_id=b_file,
            notebook_id=notebook_id,
            filename="b-exam.docx",
            category="exam",
            chunks=[(0, "b 卷内容", None, 1)],
        )
        await _seed_file(
            db,
            user_id=user,
            file_id=a_file,
            notebook_id=notebook_id,
            filename="a-exam.docx",
            category="exam",
            chunks=[(0, "a 卷内容", None, 1)],
        )

        exams = await PgVectorStore(session_factory=db).list_exam_files(
            str(notebook_id), user
        )

        assert [row["title"] for row in exams] == ["a-exam.docx", "b-exam.docx"]
    finally:
        await cleanup_user(db, user)


# --------------------------------------------------------------------------
# 混合检索：关键词腿把「向量最像但字面无关」的碎片挤下去
# --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_hybrid_search_demotes_fragment_and_keeps_cosine_score(db):
    """线上那条也必须有这个行为。

    造出真实故障的形状：一块正文是碎片、向量与查询完全同向；另一块正文命中查询词、
    但向量与查询正交。纯向量会把碎片排第一（实测生产语料里 `correct operation`
    挤进 438 个查询中的 287 个前 5），关键词腿要把它挤下去。

    `score` 仍然是余弦而非融合分数：前端那个百分比标的是「相似度」。
    """
    user = unique_user("t_vec_hybrid")
    notebook_id, file_id = uuid.uuid4(), uuid.uuid4()
    try:
        await _insert_notebook(db, notebook_id=notebook_id, user_id=user, title="混合检索")
        await _seed_file(
            db,
            user_id=user,
            file_id=file_id,
            notebook_id=notebook_id,
            filename="ch3.docx",
            chunks=[
                (0, "correct operation", one_hot(0), 1),
                (
                    1,
                    "死锁的四个必要条件：互斥、占有并等待、非抢占、循环等待",
                    one_hot(1),
                    2,
                ),
            ],
        )

        store = PgVectorStore(session_factory=db)
        plain = await store.search(one_hot(0), str(notebook_id), user, limit=2)
        assert plain[0]["content"] == "correct operation"

        hybrid = await store.search(
            one_hot(0),
            str(notebook_id),
            user,
            limit=2,
            query_text="死锁的四个必要条件",
        )

        assert hybrid[0]["content"].startswith("死锁的四个必要条件")
        # 正文命中的那块与查询向量正交 → 余弦 0；碎片同向 → 余弦 1
        assert hybrid[0]["score"] == pytest.approx(0.0, abs=1e-4)
        assert hybrid[1]["score"] == pytest.approx(1.0, abs=1e-4)
        assert set(hybrid[0]) == {
            "content",
            "page_number",
            "chunk_index",
            "file_id",
            "doc_title",
            "score",
        }

        # 关键词一路零命中时退回纯向量顺序，不清空
        fallback = await store.search(
            one_hot(0), str(notebook_id), user, limit=2, query_text="zzzz 不存在"
        )
        assert [row["content"] for row in fallback] == [
            row["content"] for row in plain
        ]
    finally:
        await cleanup_user(db, user)
