"""消息终态与生成记录（ADR-002 §二.3 的第一个实现切片）。

这一片落**数据结构与读路径**：migration 008 加两列 + 一张表，仓储把 status /
error_code 读出来，历史接口把它们透给前端，喂模型的历史滤掉非 ok 的行。写入行为
（失败写库、重试替换、中断扫描）留给后续切片，所以这里没有一条用例断言「新写入的
行是 failed」——那还没有代码能写。

后续切片追加的一组：**成功轮写一条 generation_runs 终态记录**（write_run，
completed / attempt_no=1 / 三个数字），要真实 PostgreSQL 才验得到 SQL 与列形状。

四组断言：

1. **喂模型的历史**：失败 / 中断的半截回答不能回到 prompt 里（纯函数 + 内存替身
   两层各测一次，都不起真图、不碰真库）；
2. **读路径**：load_messages 带出 status / error_code；历史接口把它们编码进 JSON
   （Pydantic 少一个字段就会静默丢掉，同 selected_tools / stages 的历史教训）；
3. **迁移**：008 可重复执行（第二次返回 False），列与表的形状与 models.py 对齐；
4. **写运行记录**：真实仓储插入 completed 行，attempt_no 默认 1、message_id 可空。

第 2、3、4 组要真实 PostgreSQL（SQL 语义与 information_schema 只有真库测得准），
真库不可达时整组 skip；第 1 组是纯内存，默认 `pytest` 就会跑。

运行：
    cd backend
    .venv\\Scripts\\python.exe -m pytest tests/test_generation_runs.py -v
    .venv\\Scripts\\python.exe -m pytest -m integration tests/test_generation_runs.py -v
"""

from __future__ import annotations

import importlib.util
import sys
import uuid
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import text

from chat_history_fixtures import deps, new_conversation  # noqa: F401  (deps 是夹具)
from chat_test_utils import FIXED_ANSWER, headers_for
from notebook_test_utils import (
    cleanup_user,
    execute,
    fetch_all,
    requires_db,
    unique_user,
)
from services import chat_service


# --------------------------------------------------------------------------
# 1. 喂模型的历史：非 ok 的行不许进 prompt
# --------------------------------------------------------------------------

# 一条「失败」的 assistant 行，内容就是用户当时看到的错误文案
FAILED_TEXT = "生成失败：上游 500，请重试"
INTERRUPTED_TEXT = "被中断的半截回答"


def _rows() -> list[dict]:
    """一段混合了三种终态的历史（顺序即 created_at 顺序）。"""
    return [
        {"role": "user", "content": "第一问", "status": "ok", "error_code": None},
        {"role": "assistant", "content": "第一答", "status": "ok", "error_code": None},
        {"role": "user", "content": "第二问", "status": "ok", "error_code": None},
        {
            "role": "assistant",
            "content": FAILED_TEXT,
            "status": "failed",
            "error_code": "upstream_5xx",
        },
        {"role": "user", "content": "第三问", "status": "ok", "error_code": None},
        {"role": "assistant", "content": INTERRUPTED_TEXT, "status": "interrupted"},
    ]


def test_select_for_model_keeps_only_completed_answers():
    """ok 留下；failed / interrupted 去掉；旧行没有 status 时按 ok 兜底。"""
    rows = [*_rows(), {"role": "assistant", "content": "旧行没有 status 字段"}]

    kept = chat_service.select_for_model(rows)

    assert [row["content"] for row in kept] == [
        "第一问",
        "第一答",
        "第二问",
        "第三问",
        "旧行没有 status 字段",
    ]


def test_failed_answer_never_becomes_an_ai_message():
    """筛完之后拼出来的 LangChain 消息里，失败 / 中断的半截正文一条都不剩。"""
    messages = chat_service._history_messages(chat_service.select_for_model(_rows()))

    contents = [message.content for message in messages]
    assert FAILED_TEXT not in contents
    assert INTERRUPTED_TEXT not in contents
    # 完成态的两条问答照旧在
    assert "第一答" in contents
    assert [type(message).__name__ for message in messages] == [
        "HumanMessage",
        "AIMessage",
        "HumanMessage",
        "HumanMessage",
    ]


def test_failed_answer_does_not_eat_the_token_budget():
    """过滤发生在截断之前：一条失败的长回答不能把真正的历史挤出窗口。"""
    history = [
        {"role": "user", "content": "第一问", "status": "ok"},
        {"role": "assistant", "content": "第一答", "status": "ok"},
        {"role": "user", "content": "第二问", "status": "ok"},
        # 半截回答是最新的一条，而且很长：不先滤掉，它一个人就吃掉整个预算
        {"role": "assistant", "content": "失" * 5000, "status": "failed"},
    ]

    selected = chat_service.select_recent(
        chat_service.select_for_model(history), max_tokens=20, min_messages=2
    )

    contents = [row["content"] for row in selected]
    assert "第一答" in contents, "失败的长回答把上一轮回答挤出了预算"
    assert "第二问" in contents
    assert all(row.get("status") == "ok" for row in selected)


def test_failed_answer_is_not_fed_back_through_http(api_client, deps):
    """端到端（内存替身，不碰真库）：会话里多一条 failed 行，下一轮 prompt 里没有它。"""
    notebook_id = deps.notebook()
    conversation_id = new_conversation(api_client, notebook_id, "第一问：时间片")

    # 下一个切片才会有的写路径：直接往内存仓储里塞一条 failed 的半截回答
    deps.repository.messages[conversation_id].append(
        {
            "role": "assistant",
            "content": FAILED_TEXT,
            "created_at": datetime(2026, 1, 1, 13, 0, 0),
            "sources": None,
            "stages": None,
            "selected_tools": None,
            "status": "failed",
            "error_code": "upstream_5xx",
        }
    )

    second = api_client.post(
        f"/api/notebooks/{notebook_id}/chat",
        json={"message": "第二问：那优先级呢", "conversation_id": conversation_id},
        headers=headers_for("alice"),
    )
    assert second.status_code == 200, second.text

    # 断言的是假 LLM 在第二轮实际收到的 messages，不是我们自己拼的列表
    messages = deps.llm.compose_requests()[-1]["messages"]
    joined = "\n".join(message["content"] for message in messages)
    assert FAILED_TEXT not in joined, "失败的半截回答被当成上一版回答喂回模型了"
    # 完成态的那条回答照旧在（过滤没有误伤）
    assert FIXED_ANSWER in joined


# --------------------------------------------------------------------------
# 2. 模型与接口模型：字段漏一处就静默丢
# --------------------------------------------------------------------------


def test_message_model_declares_status_columns():
    from storage.models import MESSAGE_STATUS_OK, Message

    columns = Message.__table__.columns
    assert "status" in columns
    assert "error_code" in columns
    assert columns["status"].nullable is False
    assert columns["status"].default.arg == MESSAGE_STATUS_OK == "ok"
    assert columns["error_code"].nullable is True


def test_generation_run_model_matches_migration_columns():
    """ORM 与 migration 008 必须逐列对齐（建库有 create_all 与迁移两条路）。"""
    from storage.models import GenerationRun

    table = GenerationRun.__table__
    assert table.name == "generation_runs"
    assert set(table.columns.keys()) == {
        "id",
        "conversation_id",
        "message_id",
        "status",
        "error_code",
        "attempt_no",
        "step_count",
        "first_token_ms",
        "total_ms",
        "frame_count",
        "created_at",
    }
    assert table.columns["conversation_id"].nullable is False
    assert table.columns["status"].nullable is False
    # message_id 可空但唯一：重新生成失败只写 run，没有对应的消息行
    assert table.columns["message_id"].nullable is True
    assert table.columns["message_id"].unique is True
    assert table.columns["attempt_no"].nullable is False
    assert table.columns["attempt_no"].default.arg == 1
    assert table.columns["step_count"].default.arg == 1
    for name in ("error_code", "first_token_ms", "total_ms", "frame_count"):
        assert table.columns[name].nullable is True, f"{name} 应当可空"


def test_message_item_defaults_to_ok():
    """历史接口的模型：不带终态字段时默认 ok / None（旧前端旧数据都不 422）。"""
    from api.chat import MessageItem

    item = MessageItem(role="assistant", content="答一句")
    assert item.status == "ok"
    assert item.error_code is None

    failed = MessageItem(
        role="assistant",
        content=FAILED_TEXT,
        status="failed",
        error_code="upstream_5xx",
    )
    assert failed.status == "failed"
    assert failed.error_code == "upstream_5xx"


def test_history_endpoint_returns_status_with_memory_double(api_client, deps):
    """内存替身这条路也要带 status：缺值兜成 ok，不能是 null（null 会让前端崩）。"""
    notebook_id = deps.notebook()
    conversation_id = new_conversation(api_client, notebook_id, "问一句")

    hist = api_client.get(
        f"/api/notebooks/{notebook_id}/conversations/{conversation_id}/messages",
        headers=headers_for("alice"),
    )
    assert hist.status_code == 200, hist.text
    messages = hist.json()["messages"]
    assert [message["status"] for message in messages] == ["ok", "ok"]
    assert [message["error_code"] for message in messages] == [None, None]


# --------------------------------------------------------------------------
# 3. 迁移 008 与真实库的读路径
# --------------------------------------------------------------------------


def _load_migration():
    """按文件路径加载迁移模块（migrations/ 不是包，不能直接 import）。"""
    backend_root = Path(__file__).resolve().parents[1]
    name = "migration_008_generation_runs"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(
            name, backend_root / "migrations" / "008_generation_runs.py"
        )
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    return sys.modules[name]


@requires_db
@pytest.mark.asyncio
async def test_migration_008_is_idempotent(monkeypatch, db):
    """008 重复执行不报错、不重复加列建表，且列与表的形状就是契约。

    迁移脚本内部用的是进程级全局引擎（storage.database.get_session），测试里必须
    换成 make_db 的 NullPool 工厂：全局引擎的连接池会把连接绑在创建它的 event loop
    上，换一个测试的 loop 再复用就会 "Event loop is closed"。
    """
    migration = _load_migration()
    monkeypatch.setattr(migration, "get_session", db)

    await migration.up()  # 本机已跑过 = 跳过；新库上 = 真的新建
    assert await migration.up() is False, "第二次执行不该再改任何东西"

    columns = {
        row["column_name"]: row
        for row in await fetch_all(
            db,
            "SELECT column_name, data_type, character_maximum_length, "
            "is_nullable, column_default FROM information_schema.columns "
            "WHERE table_name = 'messages' "
            "AND column_name IN ('status', 'error_code')",
        )
    }
    assert set(columns) == {"status", "error_code"}
    assert columns["status"]["data_type"] == "character varying"
    assert columns["status"]["character_maximum_length"] == 16
    assert columns["status"]["is_nullable"] == "NO"
    assert "ok" in (columns["status"]["column_default"] or "")
    assert columns["error_code"]["data_type"] == "character varying"
    assert columns["error_code"]["character_maximum_length"] == 32
    assert columns["error_code"]["is_nullable"] == "YES"
    assert columns["error_code"]["column_default"] is None

    runs = {
        row["column_name"]: row
        for row in await fetch_all(
            db,
            "SELECT column_name, data_type, is_nullable, column_default "
            "FROM information_schema.columns WHERE table_name = 'generation_runs'",
        )
    }
    assert set(runs) == {
        "id",
        "conversation_id",
        "message_id",
        "status",
        "error_code",
        "attempt_no",
        "step_count",
        "first_token_ms",
        "total_ms",
        "frame_count",
        "created_at",
    }
    assert runs["id"]["data_type"] == "uuid"
    assert runs["id"]["is_nullable"] == "NO"
    assert runs["conversation_id"]["is_nullable"] == "NO"
    assert runs["message_id"]["is_nullable"] == "YES"
    assert runs["status"]["is_nullable"] == "NO"
    assert runs["attempt_no"]["is_nullable"] == "NO"
    assert runs["attempt_no"]["column_default"] == "1"
    assert runs["step_count"]["column_default"] == "1"
    assert "now()" in (runs["created_at"]["column_default"] or "")
    for name in ("first_token_ms", "total_ms", "frame_count", "error_code"):
        assert runs[name]["is_nullable"] == "YES", f"generation_runs.{name} 应当可空"

    # message_id 有唯一约束（可空，但非空值不许重复）
    indexdefs = [
        row["indexdef"]
        for row in await fetch_all(
            db, "SELECT indexdef FROM pg_indexes WHERE tablename = 'generation_runs'"
        )
    ]
    assert any(
        "UNIQUE" in ddl and "message_id" in ddl for ddl in indexdefs
    ), f"message_id 没有唯一约束：{indexdefs}"


@requires_db
@pytest.mark.asyncio
async def test_load_messages_returns_status_from_real_db(db, user):
    """真实库读路径：新写入的行靠列默认值落成 status='ok'，error_code 为 NULL。"""
    from services.chat_service import ChatRepository
    from services.notebook_service import NotebookService

    notebooks = NotebookService(session_factory=db)
    repo = ChatRepository(session_factory=db)
    notebook = await notebooks.create(user_id=user, title="终态列")
    conversation_id = str(uuid.uuid4())

    try:
        await repo.write_turn(
            conversation_id=conversation_id,
            notebook_id=notebook["notebook_id"],
            is_new=True,
            title="终态列",
            user_message="问一句",
            answer="答一句",
        )

        rows = await repo.load_messages(conversation_id)

        assert [row["role"] for row in rows] == ["user", "assistant"]
        assert [row["status"] for row in rows] == ["ok", "ok"]
        assert [row["error_code"] for row in rows] == [None, None]
    finally:
        await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_write_turn_persists_failed_status_and_error_code(db, user):
    """真实库写失败行：提问照写、回答行 status=failed 且 error_code 原样落库。

    失败写库必须与成功写库同一形态——一个事务写完提问 + 回答。这一条验的是 SQL
    列与参数（内存替身测不到），形状错了会在「历史里看到失败行」时才暴露。
    """
    from services.chat_service import ChatRepository
    from services.notebook_service import NotebookService

    notebooks = NotebookService(session_factory=db)
    repo = ChatRepository(session_factory=db)
    notebook = await notebooks.create(user_id=user, title="失败行")
    conversation_id = str(uuid.uuid4())
    failure = "生成失败：上游服务返回错误，请稍后重试"

    try:
        await repo.write_turn(
            conversation_id=conversation_id,
            notebook_id=notebook["notebook_id"],
            is_new=True,
            title="失败行",
            user_message="问一句",
            answer=failure,
            status="failed",
            error_code="upstream_error",
        )

        rows = await repo.load_messages(conversation_id)

        assert [row["role"] for row in rows] == ["user", "assistant"]
        # 提问行永远是 ok：失败的是回答，不是提问
        assert [row["status"] for row in rows] == ["ok", "failed"]
        assert [row["error_code"] for row in rows] == [None, "upstream_error"]
        assert rows[1]["content"] == failure
    finally:
        await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_write_run_inserts_one_completed_row(db, user):
    """真实仓储写运行记录：completed、attempt_no=1、三个数字原样落库。

    这一片只写成功轮的终态行；失败 / 中断没有任何代码会写 run（也不该有），
    所以这里不断言它们。message_id 可空：write_turn 不回传消息 id，两个写入
    方法本切片不建立关联（记为不一致项）。
    """
    from services.chat_service import ChatRepository
    from services.notebook_service import NotebookService

    notebooks = NotebookService(session_factory=db)
    repo = ChatRepository(session_factory=db)
    notebook = await notebooks.create(user_id=user, title="运行记录")
    conversation_id = str(uuid.uuid4())

    try:
        await repo.write_turn(
            conversation_id=conversation_id,
            notebook_id=notebook["notebook_id"],
            is_new=True,
            title="运行记录",
            user_message="问一句",
            answer="答一句",
        )
        await repo.write_run(
            conversation_id=conversation_id,
            status="completed",
            first_token_ms=1200,
            total_ms=3400,
            frame_count=17,
        )

        rows = await fetch_all(
            db,
            "SELECT status, attempt_no, step_count, message_id, error_code, "
            "first_token_ms, total_ms, frame_count FROM generation_runs "
            "WHERE conversation_id = :cid",
            {"cid": uuid.UUID(conversation_id)},
        )

        assert len(rows) == 1
        row = rows[0]
        assert row["status"] == "completed"
        assert row["attempt_no"] == 1
        assert row["step_count"] == 1
        assert row["message_id"] is None
        assert row["error_code"] is None
        assert (row["first_token_ms"], row["total_ms"], row["frame_count"]) == (
            1200,
            3400,
            17,
        )
    finally:
        # generation_runs 刻意没有外键（见 models.py 的说明），cleanup_user 清不掉它
        await execute(
            db,
            "DELETE FROM generation_runs WHERE conversation_id = :cid",
            {"cid": uuid.UUID(conversation_id)},
        )
        await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_history_endpoint_exposes_status_from_real_db(monkeypatch, db):
    """历史接口（真库 + 真路由）：失败行带 status=failed 与 error_code 一起回给前端。

    失败行在这里用裸 SQL 造：本切片没有写它的代码（失败写库是下一个切片），
    但读路径现在就必须能把未来的行读出来并原样透出。
    """
    from httpx import ASGITransport, AsyncClient

    from agent.graph import build_graph
    from chat_test_utils import FakeLearner, install_api_deps
    from main import app
    from notebook_test_utils import FakeRedis
    from services.chat_service import ChatRepository
    from services.notebook_service import NotebookService
    from storage import redis_client as redis_module

    user = unique_user("t_gen_runs")
    monkeypatch.setattr(redis_module, "redis_client", FakeRedis())
    notebooks = NotebookService(session_factory=db)
    repo = ChatRepository(session_factory=db)
    install_api_deps(
        monkeypatch,
        graph=build_graph(),
        learner=FakeLearner(),
        repository=repo,
        notebooks=notebooks,
    )
    notebook = await notebooks.create(user_id=user, title="历史接口终态")
    conversation_id = str(uuid.uuid4())

    try:
        await repo.write_turn(
            conversation_id=conversation_id,
            notebook_id=notebook["notebook_id"],
            is_new=True,
            title="问一句",
            user_message="问一句",
            answer="答一句",
        )
        async with db() as session:
            await session.execute(
                text(
                    "INSERT INTO messages "
                    "(id, conversation_id, role, content, status, error_code, created_at) "
                    "VALUES (:id, :cid, 'assistant', :content, 'failed', "
                    "'upstream_5xx', :now)"
                ),
                {
                    "id": uuid.uuid4(),
                    "cid": uuid.UUID(conversation_id),
                    "content": FAILED_TEXT,
                    # 比提问与回答都晚，顺序才确定（真实仓储就是靠 created_at 排序）
                    "now": datetime.utcnow() + timedelta(seconds=1),
                },
            )

        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            resp = await client.get(
                f"/api/notebooks/{notebook['notebook_id']}/conversations/"
                f"{conversation_id}/messages",
                headers=headers_for(user),
            )

        assert resp.status_code == 200, resp.text
        messages = resp.json()["messages"]
        assert [message["role"] for message in messages] == [
            "user",
            "assistant",
            "assistant",
        ]
        # 历史接口不隐藏失败行：前端要能把它画成失败气泡
        assert [message["status"] for message in messages] == ["ok", "ok", "failed"]
        assert [message["error_code"] for message in messages] == [
            None,
            None,
            "upstream_5xx",
        ]
        assert messages[2]["content"] == FAILED_TEXT
    finally:
        await cleanup_user(db, user)


# 文件内既有纯内存用例，也有需要真实库的；后者另带 integration 标记
pytestmark = pytest.mark.unit

@pytest.mark.asyncio
async def test_regenerate_history_also_skips_failed_rows():
    """重新生成与普通轮次同一口径：失败行不进 prompt。

    末尾的 failed 行仍然要能被替换（replace_last=True）：它是用户点重试时要
    顶掉的那一条；但历史（它之前的部分）里的失败行不能喂回模型。
    """
    from services.chat_service import _regenerate_context

    class Repo:
        async def load_messages(self, conversation_id):
            return [
                {"role": "user", "content": "q1", "status": "ok"},
                {"role": "assistant", "content": "【失败】", "status": "failed"},
                {"role": "user", "content": "q2", "status": "ok"},
                {"role": "assistant", "content": "a2", "status": "ok"},
            ]

    history, replace_last, question = await _regenerate_context(Repo(), "cid")

    assert [row["content"] for row in history] == ["q1"]
    assert replace_last is True
    assert question == "q2"
