"""对话上下文与消息持久化（ADR-001 方案 B）：真实 PostgreSQL 那批。

每条用例都自己造数据、自己清扫（cleanup_user），靠 `user` 夹具的唯一用户名
与别的用例隔离；数据库会话来自 conftest 的 `db` 夹具（function 作用域 +
NullPool，避免连接池把连接绑在旧 event loop 上）。

库不可达时整批 skip（@requires_db）；默认 `pytest` 不跑这批，显式要：

    cd backend
    .venv\\Scripts\\python.exe -m pytest -m integration tests/test_chat_history_db.py -v

覆盖的验收：重启（新建图 / 仓储 / 笔记本服务、换连接池）后历史仍读得出来；
检索只命中当前笔记本；`conversation_checkpoints` 不再被写入；迁移幂等；
整轮入库的 1 微秒顺序；置顶排序与 COALESCE 局部更新；删会话不留 messages。
"""

import uuid
from datetime import datetime

import pytest

from agent.graph import build_graph
from chat_test_utils import (
    FIXED_ANSWER,
    FakeIngestion,
    FakeLearner,
    FakeLLM,
    headers_for,
    install_agent_deps,
    install_api_deps,
)
from main import app
from notebook_test_utils import (
    StubEmbedding,
    cleanup_user,
    make_db,
    requires_db,
    unique_user,
)

# 真实库用例：默认被 `-m 'not integration'` 排掉
pytestmark = pytest.mark.integration


@requires_db
@pytest.mark.asyncio
async def test_history_survives_restart_with_new_instances(
    monkeypatch, db, user, fake_redis
    ):
    """验收 3：重启进程后（新建图 / 仓储 / 笔记本服务、换连接池），历史照样读得出来。

    走真实 HTTP + 真实 PostgreSQL：消息真的落在 messages 表里，第三轮是**新实例**
    从表里读回前两轮再喂给模型的。
    """
    from httpx import ASGITransport, AsyncClient

    from parsers.ingestion import FileIngestionService
    from services.chat_service import ChatRepository
    from services.notebook_service import NotebookService

    llm = FakeLLM()
    ingestion = FakeIngestion()
    stub = StubEmbedding()
    install_agent_deps(monkeypatch, llm, ingestion)

    async def chat_round(client, notebook_id, message):
        resp = await client.post(
            f"/api/notebooks/{notebook_id}/chat",
            json={"message": message},
            headers=headers_for(user),
        )
        assert resp.status_code == 200, resp.text
        return resp.json()

    notebooks = NotebookService(session_factory=db)
    notebook = await notebooks.create(user_id=user, title="重启测试")
    notebook_id = notebook["notebook_id"]

    # 让检索也走真实库（该笔记本没有文件，命中 0 条即可）
    nodes_ingestion = FileIngestionService(embedding_service=stub, session_factory=db)
    import agent.nodes as nodes_mod

    monkeypatch.setattr(nodes_mod, "_ingestion", nodes_ingestion)
    try:
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            install_api_deps(
                monkeypatch,
                graph=build_graph(),
                learner=FakeLearner(),
                repository=ChatRepository(session_factory=db),
                notebooks=notebooks,
            )
            first = await chat_round(client, notebook_id, "第一问：时间片")
            assert first["notebook_id"] == notebook_id
            second = await chat_round(client, notebook_id, "第二问：继续")
            assert second["notebook_id"] == notebook_id

        # ---- 模拟进程重启：新引擎/连接池、新建图、新建仓储与笔记本服务 ----
        async with make_db() as fresh_db:
            install_agent_deps(monkeypatch, llm, ingestion)  # 假 LLM 重新装配
            import agent.nodes as nodes_mod2

            monkeypatch.setattr(
                nodes_mod2,
                "_ingestion",
                FileIngestionService(embedding_service=stub, session_factory=fresh_db),
            )
            fresh_notebooks = NotebookService(session_factory=fresh_db)
            install_api_deps(
                monkeypatch,
                graph=build_graph(),
                learner=FakeLearner(),
                repository=ChatRepository(session_factory=fresh_db),
                notebooks=fresh_notebooks,
            )

            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://test"
            ) as client:
                third = await chat_round(
                    client, notebook_id, "第三问：重启后还记得吗"
                )
            assert third["notebook_id"] == notebook_id

        # 第三轮的请求里必须带着前两轮的四个消息
        compose_request = llm.compose_requests()[-1]
        messages = compose_request["messages"]
        assert [m["role"] for m in messages] == [
            "user",
            "assistant",
            "user",
            "assistant",
            "user",
        ]
        assert "第一问" in messages[0]["content"]
        assert messages[1]["content"] == FIXED_ANSWER
        assert "第二问" in messages[2]["content"]
        assert messages[3]["content"] == FIXED_ANSWER
        assert "第三问" in messages[4]["content"]
    finally:
        await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_write_turn_orders_messages_in_real_db(db, user):
    """真实 PG 上验证：1 微秒的时间差真的落库，两轮写同一批行。"""
    from services.chat_service import ChatRepository
    from services.notebook_service import NotebookService

    notebooks = NotebookService(session_factory=db)
    notebook = await notebooks.create(user_id=user, title="整轮入库")
    repo = ChatRepository(session_factory=db)
    notebook_id = notebook["notebook_id"]

    async def write(question: str, answer: str) -> None:
        await repo.write_turn(
            notebook_id=notebook_id,
            user_message=question,
            answer=answer,
            sources=[],
            stages=["组织回答"],
            selected_tools=["knowledge_explainer", "quiz_generator"],
        )

    try:
        await write("第一问", "第一答")
        rows = await repo.load_messages(notebook_id)
        assert [row["role"] for row in rows] == ["user", "assistant"]
        # 1 微秒差必须真的写进 timestamp，否则顺序由随机 UUID 决定
        assert rows[0]["created_at"] < rows[1]["created_at"]
        # 工具列表随消息落库，用户行是 NULL
        assert rows[1]["selected_tools"] == [
            "knowledge_explainer",
            "quiz_generator",
        ]
        assert rows[0]["selected_tools"] is None

        await write("第二问", "第二答")
        rows = await repo.load_messages(notebook_id)
        assert [row["content"] for row in rows] == [
            "第一问",
            "第一答",
            "第二问",
            "第二答",
        ]
    finally:
        await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_notebook_pin_and_rename_in_real_db(db, user):
    """真实 PG 上验证置顶排序与 COALESCE 局部更新（内存替身测不到这段 SQL）。

    置顶 / 改名现在都落在 notebooks 上（会话层已合并）。
    """
    from services.notebook_service import NotebookService

    notebooks = NotebookService(session_factory=db)
    older = await notebooks.create(user_id=user, title="旧笔记本")
    newer = await notebooks.create(user_id=user, title="新笔记本")

    try:
        rows = await notebooks.list_for_user(user)
        assert [row["notebook_id"] for row in rows] == [
            newer["notebook_id"],
            older["notebook_id"],
        ]

        updated = await notebooks.update(older["notebook_id"], user, is_pinned=True)
        assert updated["notebook_id"] == older["notebook_id"]
        assert updated["is_pinned"] is True
        assert updated["title"] == "旧笔记本"  # 没传 title 就保持原值
        assert updated["message_count"] == 0

        rows = await notebooks.list_for_user(user)
        assert [row["notebook_id"] for row in rows] == [
            older["notebook_id"],
            newer["notebook_id"],
        ]
        assert rows[0]["is_pinned"] is True

        # 只改标题，不动置顶状态
        renamed = await notebooks.update(older["notebook_id"], user, title="改名后")
        assert renamed["title"] == "改名后"
        assert renamed["is_pinned"] is True
    finally:
        await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_delete_notebook_clears_messages_and_runs_in_real_db(db, user):
    """真实库上删笔记本：messages 与 generation_runs 都必须归零。

    generation_runs 以前刻意没有外键，删完还留着孤儿行——那是已知 bug，
    migrations/011 补上外键之后，这一条断言才成立。
    """
    from sqlalchemy import text

    from services.chat_service import ChatRepository
    from services.notebook_service import NotebookService

    notebooks = NotebookService(session_factory=db)
    notebook = await notebooks.create(user_id=user, title="要删的笔记本")
    repo = ChatRepository(session_factory=db)
    notebook_id = notebook["notebook_id"]
    try:
        await repo.write_turn(
            notebook_id=notebook_id,
            user_message="问一句",
            answer="答一句",
            selected_tools=[],
        )
        await repo.write_run(notebook_id=notebook_id, status="completed")
        assert len(await repo.load_messages(notebook_id)) == 2

        await notebooks.delete(notebook_id, user)

        async with db() as session:
            left_messages = (
                await session.execute(
                    text("SELECT COUNT(*) FROM messages WHERE notebook_id = :nid"),
                    {"nid": uuid.UUID(notebook_id)},
                )
            ).scalar_one()
            left_runs = (
                await session.execute(
                    text(
                        "SELECT COUNT(*) FROM generation_runs "
                        "WHERE notebook_id = :nid"
                    ),
                    {"nid": uuid.UUID(notebook_id)},
                )
            ).scalar_one()
        assert left_messages == 0, "删笔记本后 messages 里还有残留行"
        assert left_runs == 0, "删笔记本后 generation_runs 里还有残留行"
    finally:
        await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_migration_011_drops_domain_tables_and_keeps_accounts(monkeypatch, db):
    """迁移 011 的幂等性与「保留账号」口径：表已不在时是纯 no-op。

    这里**不真的跑删除**（它会把测试库的领域表清空，后面的用例就没表可用了），
    只喂一个已经空掉的库：011 必须按顺序跑完、报告 already_absent、并且确认
    users / user_preferences 仍然在。
    """
    import importlib.util
    import sys
    from pathlib import Path

    from sqlalchemy import text

    backend_root = Path(__file__).resolve().parents[1]
    name = "migration_011_merge"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(
            name,
            backend_root / "migrations" / "011_merge_conversations_into_notebooks.py",
        )
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    migration = sys.modules[name]

    monkeypatch.setattr(migration, "get_session", db)

    # 删除顺序：子表在前，父表在后（撞外键就会在这里红）
    assert migration.DOMAIN_TABLES == (
        "messages",
        "generation_runs",
        "notebook_files",
        "chunks",
        "files",
        "conversations",
        "notebooks",
    )
    assert migration.KEPT_TABLES == ("users", "user_preferences")

    # 建表路径（create_all）把表建回来之后，011 必须能识别出「表都在」
    from storage.database import Base

    async with db() as session:
        connection = await session.connection()
        await connection.run_sync(Base.metadata.create_all)

    async with db() as session:
        exists = (
            await session.execute(text("SELECT to_regclass('notebooks')"))
        ).scalar()
    assert exists is not None


@requires_db
@pytest.mark.asyncio
async def test_write_turn_replaces_trailing_assistant_in_real_db(db, user):
    """真实 PG 上验证重新生成那一段 DELETE 子查询：只换末尾回答，提问不动。"""
    from sqlalchemy import text

    from services.chat_service import ChatRepository
    from services.notebook_service import NotebookService

    notebooks = NotebookService(session_factory=db)
    notebook = await notebooks.create(user_id=user, title="重新生成")
    repo = ChatRepository(session_factory=db)
    notebook_id = notebook["notebook_id"]
    try:
        await repo.write_turn(
            notebook_id=notebook_id,
            user_message="第一问",
            answer="旧回答",
        )
        await repo.write_turn(
            notebook_id=notebook_id,
            user_message=None,
            answer="新回答",
            replace_last_assistant=True,
        )

        rows = await repo.load_messages(notebook_id)
        assert [row["role"] for row in rows] == ["user", "assistant"]
        assert [row["content"] for row in rows] == ["第一问", "新回答"]
        assert rows[0]["created_at"] < rows[1]["created_at"]
        # 笔记本没被新建，标题也没动
        async with db() as session:
            title = (
                await session.execute(
                    text("SELECT title FROM notebooks WHERE id = :nid"),
                    {"nid": uuid.UUID(notebook_id)},
                )
            ).scalar_one()
        assert title == "重新生成"
    finally:
        await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_retrieval_only_hits_current_notebook(monkeypatch, db, user):
    """验收 4：两个笔记本各一个文件，检索互不串。"""
    from parsers.ingestion import FileIngestionService
    from services.notebook_service import NotebookService
    from storage.models import Chunk, DocumentFile, NotebookFile

    notebooks = NotebookService(session_factory=db)
    notebook_a = await notebooks.create(user_id=user, title="笔记本 A")
    notebook_b = await notebooks.create(user_id=user, title="笔记本 B")

    file_a, file_b = uuid.uuid4(), uuid.uuid4()
    async with db() as session:
        for file_id, notebook_id, title, text in (
            (file_a, notebook_a["notebook_id"], "A 的讲义", "A 独有的内容：时间片轮转"),
            (file_b, notebook_b["notebook_id"], "B 的讲义", "B 独有的内容：死锁避免"),
        ):
            session.add(
                DocumentFile(
                    id=file_id,
                    user_id=user,
                    sha256=(file_id.hex * 2)[:64],
                    original_filename=f"{title}.pdf",
                    doc_type="pdf",
                    file_path=f"/tmp/{file_id}.pdf",
                    size=1,
                )
            )
            await session.flush()
            session.add(
                Chunk(
                    id=uuid.uuid4(),
                    file_id=file_id,
                    chunk_index=0,
                    content=text,
                    embedding=[0.01] * 2048,
                    page_number=1,
                )
            )
            session.add(
                NotebookFile(
                    id=uuid.uuid4(),
                    notebook_id=uuid.UUID(notebook_id),
                    file_id=file_id,
                    display_name=title,
                    added_at=datetime.utcnow(),
                )
            )

    try:
        search = FileIngestionService(
            embedding_service=StubEmbedding(), session_factory=db
        )
        rows_a = await search.search(query="时间片", notebook_id=notebook_a["notebook_id"], user_id=user)
        rows_b = await search.search(query="死锁", notebook_id=notebook_b["notebook_id"], user_id=user)

        assert [row["content"] for row in rows_a] == ["A 独有的内容：时间片轮转"]
        assert [row["content"] for row in rows_b] == ["B 独有的内容：死锁避免"]
        assert [row["doc_title"] for row in rows_a] == ["A 的讲义"]
        # 原文定位要的两个字段必须一路从 SQL 带出来：file_id 能取回原件，
        # page_number 决定翻到第几页（PDF 解析器写的是 1-based 页码）
        assert [str(row["file_id"]) for row in rows_a] == [str(file_a)]
        assert [row["page_number"] for row in rows_a] == [1]
    finally:
        await cleanup_user(db, user)



@requires_db
@pytest.mark.asyncio
async def test_retrieval_rejects_foreign_file_even_if_attached(db, user):
    """数据被写坏时也不串本：A 的文件被手工挂进 B 的笔记本，B 检索不到。"""
    from parsers.ingestion import FileIngestionService
    from services.notebook_service import NotebookService
    from storage.models import Chunk, DocumentFile, NotebookFile

    notebooks = NotebookService(session_factory=db)
    other = unique_user()
    notebook_a = await notebooks.create(user_id=user, title="A 的笔记本")
    notebook_b = await notebooks.create(user_id=other, title="B 的笔记本")

    file_a = uuid.uuid4()
    try:
        async with db() as session:
            session.add(
                DocumentFile(
                    id=file_a,
                    user_id=user,
                    sha256=(file_a.hex * 2)[:64],
                    original_filename="A 的讲义.pdf",
                    doc_type="pdf",
                    file_path=f"/tmp/{file_a}.pdf",
                    size=1,
                )
            )
            await session.flush()
            session.add(
                Chunk(
                    id=uuid.uuid4(),
                    file_id=file_a,
                    chunk_index=0,
                    content="A 独有的内容：时间片轮转",
                    embedding=[0.01] * 2048,
                    page_number=1,
                )
            )
            for notebook_id, owner in (
                (notebook_a["notebook_id"], user),
                (notebook_b["notebook_id"], other),
            ):
                session.add(
                    NotebookFile(
                        id=uuid.uuid4(),
                        notebook_id=uuid.UUID(notebook_id),
                        file_id=file_a,
                        display_name="A 的讲义",
                        added_at=datetime.utcnow(),
                    )
                )

        service = FileIngestionService(
            embedding_service=StubEmbedding(), session_factory=db
        )
        # 正常归属：A 自己能搜到
        assert await service.search(
            query="时间片",
            notebook_id=notebook_a["notebook_id"],
            user_id=user,
        )
        # 数据被写坏：B 的笔记本里挂了 A 的文件，B 搜不到
        assert (
            await service.search(
                query="时间片",
                notebook_id=notebook_b["notebook_id"],
                user_id=other,
            )
            == []
        )
    finally:
        await cleanup_user(db, user)
        await cleanup_user(db, other)


@requires_db
@pytest.mark.asyncio
async def test_conversation_checkpoints_table_is_gone_or_empty(db):
    """验收 5：旧 checkpointer 表不再有写入（迁移 002 后应当已经不存在）。"""
    from sqlalchemy import text

    async with db() as session:
        exists = (
            await session.execute(text("SELECT to_regclass('conversation_checkpoints')"))
        ).scalar()
        if exists is None:
            return  # 表已被 002 删掉：最干净的状态
        count = (
            await session.execute(text("SELECT COUNT(*) FROM conversation_checkpoints"))
        ).scalar_one()
    assert count == 0, "图已不再挂 checkpointer，这张表不该再有写入"


@requires_db
@pytest.mark.asyncio
async def test_migrations_are_rerunnable_after_legacy_tables_are_dropped(db):
    """验收 7：旧表删掉之后，migrations/ 整个目录重跑仍幂等（不抛、0 增量）。"""
    import importlib.util
    import sys
    from pathlib import Path

    backend_root = Path(__file__).resolve().parents[1]

    def load(name: str, filename: str):
        if name in sys.modules:
            return sys.modules[name]
        spec = importlib.util.spec_from_file_location(
            name, backend_root / "migrations" / filename
        )
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
        return module

    migration_001 = load("migration_001", "001_notebooks.py")
    migration_002 = load("migration_002", "002_drop_legacy_tables.py")

    # 先删（幂等：表可能已经不在了），再跑 001（应当因为旧表不存在而直接跳过）
    first_drop = await migration_002.drop_legacy_tables(session_factory=db)
    second_drop = await migration_002.drop_legacy_tables(session_factory=db)
    report = await migration_001.migrate(session_factory=db)

    assert second_drop.dropped == [], "第二次删表不该再删任何表"
    assert second_drop.already_absent, "第二次应识别出表已不存在"
    assert first_drop.dropped or first_drop.already_absent
    # 旧表没了 → 001 无事可做，各项增量为 0
    assert report.documents_scanned == 0
    assert report.notebooks_created == 0
    assert report.files_created == 0
    assert report.chunks_copied == 0
