"""会话归档：conversations.archived_at。

归档只写一个时间戳，**不删任何数据**：会话照旧出现在会话列表接口里
（is_archived=True，前端自己分组），消息照旧能读，置顶 / 最近消息的排序口径
也不变。

为什么这一组全打真实 PostgreSQL：取消归档要把 archived_at 写回 NULL，而
COALESCE 的 NULL 恰好表示「保持原值」——这条三态 CASE 只有真库能验，内存替身
测不到 SQL 本身。

真实库不可达时整组 skip（同 tests/test_chat_history.py 的约定）。

运行：
    cd backend
    .venv\\Scripts\\python.exe -m pytest tests/test_conversation_archive.py -v
"""

from __future__ import annotations

import uuid
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from agent.graph import build_graph
from main import app
from notebook_test_utils import (
    FakeRedis,
    cleanup_user,
    db_available,
    fetch_scalar,
    make_db,
    unique_user,
)
from services.chat_service import ChatRepository
from services.notebook_service import NotebookService

from chat_test_utils import FakeLearner, headers_for, install_api_deps

def requires_db(test):
    """真实服务用例：打 integration 标记，并在依赖不可达时跳过。"""
    return pytest.mark.integration(
        pytest.mark.skipif(
    not db_available(), reason="需要真实 PostgreSQL（连接不可达时跳过）"
        )(test)
    )


# --------------------------------------------------------------------------
# 公共装配：真实库 + 真实路由（会话直接用仓储铺，不跑图）
# --------------------------------------------------------------------------


@asynccontextmanager
async def _env(monkeypatch):
    """返回 (client, notebooks, repo, user, db)；退出时清掉该用户的全部数据。"""
    from storage import redis_client as redis_module

    user = unique_user("t_conv_archive")
    async with make_db() as db:
        # 鉴权要看 token 黑名单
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
        try:
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://test"
            ) as client:
                yield client, notebooks, repo, user, db
        finally:
            await cleanup_user(db, user)


async def _notebook(notebooks: NotebookService, user: str, title: str = "归档测试") -> str:
    return (await notebooks.create(user_id=user, title=title))["notebook_id"]


async def _conversation(
    repo: ChatRepository, notebook_id: str, question: str = "第一问"
) -> str:
    """铺一个「一问一答」的会话（write_turn 是唯一的写消息路径）。"""
    conversation_id = str(uuid.uuid4())
    await repo.write_turn(
        conversation_id=conversation_id,
        notebook_id=notebook_id,
        is_new=True,
        title=question,
        user_message=question,
        answer="答一句",
    )
    return conversation_id


async def _patch(client, notebook_id: str, conversation_id: str, payload: dict, user: str):
    return await client.patch(
        f"/api/notebooks/{notebook_id}/conversations/{conversation_id}",
        json=payload,
        headers=headers_for(user),
    )


async def _list(client, notebook_id: str, user: str) -> list[dict]:
    resp = await client.get(
        f"/api/notebooks/{notebook_id}/conversations", headers=headers_for(user)
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["conversations"]


async def _archived_at(db, conversation_id: str):
    return await fetch_scalar(
        db,
        "SELECT archived_at FROM conversations WHERE id = :cid",
        {"cid": uuid.UUID(conversation_id)},
    )


# --------------------------------------------------------------------------
# 1. 归档：列表里看得到，且 is_archived 为 true
# --------------------------------------------------------------------------


@requires_db
@pytest.mark.asyncio
async def test_archive_is_visible_in_conversation_list(monkeypatch):
    """归档后 PATCH 与 GET 都返回 is_archived=true；未归档的会话仍是 false。"""
    async with _env(monkeypatch) as (client, notebooks, repo, user, _db):
        notebook_id = await _notebook(notebooks, user)
        archived = await _conversation(repo, notebook_id, "要归档的会话")
        kept = await _conversation(repo, notebook_id, "不归档的会话")

        resp = await _patch(
            client, notebook_id, archived, {"is_archived": True}, user
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["conversation_id"] == archived
        assert body["is_archived"] is True
        # 只改归档状态，不碰标题与置顶
        assert body["title"] == "要归档的会话"
        assert body["is_pinned"] is False

        listing = {row["conversation_id"]: row for row in await _list(client, notebook_id, user)}
        # 归档不隐藏：两个会话都还在列表里
        assert set(listing) == {archived, kept}
        assert listing[archived]["is_archived"] is True
        assert listing[kept]["is_archived"] is False


# --------------------------------------------------------------------------
# 2. 取消归档：archived_at 真的回到 NULL（不是写入某个哨兵值）
# --------------------------------------------------------------------------


@requires_db
@pytest.mark.asyncio
async def test_unarchive_sets_archived_at_back_to_null(monkeypatch):
    async with _env(monkeypatch) as (client, notebooks, repo, user, db):
        notebook_id = await _notebook(notebooks, user)
        conversation_id = await _conversation(repo, notebook_id, "归档再取消")

        archived = await _patch(
            client, notebook_id, conversation_id, {"is_archived": True}, user
        )
        assert archived.status_code == 200, archived.text
        archived_at = await _archived_at(db, conversation_id)
        assert archived_at is not None
        # archived_at 必须和 created_at 同一把尺子（都是 UTC naive）。裸 now() 存进
        # timestamp 列会按服务器 TimeZone 换算，在 +08 的库上会差 8 小时。
        created_at = await fetch_scalar(
            db,
            "SELECT created_at FROM conversations WHERE id = :cid",
            {"cid": uuid.UUID(conversation_id)},
        )
        assert abs((archived_at - created_at).total_seconds()) < 300

        unarchived = await _patch(
            client, notebook_id, conversation_id, {"is_archived": False}, user
        )
        assert unarchived.status_code == 200, unarchived.text
        assert unarchived.json()["is_archived"] is False

        # 查库：列本身是 NULL，不是 false / epoch
        assert await _archived_at(db, conversation_id) is None
        # 再 GET 一次也一致
        listing = await _list(client, notebook_id, user)
        assert listing[0]["conversation_id"] == conversation_id
        assert listing[0]["is_archived"] is False


# --------------------------------------------------------------------------
# 3. 全空 PATCH 仍然 422
# --------------------------------------------------------------------------


@requires_db
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload",
    [
        {},  # 一个字段都没给
        {"title": None, "is_pinned": None, "is_archived": None},  # 显式全 null
    ],
)
async def test_empty_patch_is_still_422(monkeypatch, payload):
    async with _env(monkeypatch) as (client, notebooks, repo, user, db):
        notebook_id = await _notebook(notebooks, user)
        conversation_id = await _conversation(repo, notebook_id, "原问题")

        resp = await _patch(client, notebook_id, conversation_id, payload, user)

        assert resp.status_code == 422, resp.text
        assert resp.json()["code"] == 422
        # 被拒的请求不能留下任何副作用
        assert await _archived_at(db, conversation_id) is None


# --------------------------------------------------------------------------
# 4. 跨笔记本 / 跨用户的会话：不能归档别人的会话
# --------------------------------------------------------------------------


@requires_db
@pytest.mark.asyncio
async def test_archive_patch_requires_ownership(monkeypatch):
    """别人的笔记本按既有口径 403；同一用户拿别的笔记本的会话 id 则 404。

    「跨用户 403」是 ADR-001 之后所有笔记本级接口的统一口径（见
    notebook_service.require_notebook），本用例不改它。
    """
    async with _env(monkeypatch) as (client, notebooks, repo, user, db):
        mine = await _notebook(notebooks, user, "我的笔记本")
        other = await _notebook(notebooks, user, "另一个笔记本")
        conversation_id = await _conversation(repo, mine, "我的会话")

        # 跨笔记本：会话 id 合法但不属于这个笔记本 → 404
        cross_notebook = await _patch(
            client, other, conversation_id, {"is_archived": True}, user
        )
        assert cross_notebook.status_code == 404, cross_notebook.text
        assert cross_notebook.json()["code"] == 404

        # 跨用户：bob 的笔记本对 alice 是 403
        bob = unique_user("t_conv_archive_bob")
        try:
            bob_notebook = await _notebook(notebooks, bob, "bob 的笔记本")
            bob_conversation = await _conversation(repo, bob_notebook, "bob 的会话")
            cross_user = await _patch(
                client, bob_notebook, bob_conversation, {"is_archived": True}, user
            )
            assert cross_user.status_code == 403, cross_user.text
            assert cross_user.json()["code"] == 403

            # 两个会话都没被归档
            assert await _archived_at(db, conversation_id) is None
            assert await _archived_at(db, bob_conversation) is None
        finally:
            # bob 是临时造的用户，不在 _env 的清理范围里
            await cleanup_user(db, bob)


# --------------------------------------------------------------------------
# 5. 归档不删数据：被归档会话的消息照样读得出来
# --------------------------------------------------------------------------


@requires_db
@pytest.mark.asyncio
async def test_archived_conversation_messages_are_still_readable(monkeypatch):
    async with _env(monkeypatch) as (client, notebooks, repo, user, _db):
        notebook_id = await _notebook(notebooks, user)
        conversation_id = await _conversation(repo, notebook_id, "归档也要能回看")

        resp = await _patch(
            client, notebook_id, conversation_id, {"is_archived": True}, user
        )
        assert resp.status_code == 200, resp.text

        history = await client.get(
            f"/api/notebooks/{notebook_id}/conversations/{conversation_id}/messages",
            headers=headers_for(user),
        )
        assert history.status_code == 200, history.text
        messages = history.json()["messages"]
        assert [row["role"] for row in messages] == ["user", "assistant"]
        assert [row["content"] for row in messages] == ["归档也要能回看", "答一句"]


# --------------------------------------------------------------------------
# 6. 排序口径不受归档影响：置顶最前，其次最近消息
# --------------------------------------------------------------------------


@requires_db
@pytest.mark.asyncio
async def test_archiving_does_not_change_pinned_order(monkeypatch):
    async with _env(monkeypatch) as (client, notebooks, repo, user, _db):
        notebook_id = await _notebook(notebooks, user)
        first = await _conversation(repo, notebook_id, "第一问")
        second = await _conversation(repo, notebook_id, "第二问")
        third = await _conversation(repo, notebook_id, "第三问")
        assert [row["conversation_id"] for row in await _list(client, notebook_id, user)] == [
            third,
            second,
            first,
        ]

        pinned = await _patch(client, notebook_id, first, {"is_pinned": True}, user)
        assert pinned.status_code == 200, pinned.text

        # 归档最新那个：它不是置顶，仍按 last_message_at 排在第二
        archived = await _patch(
            client, notebook_id, third, {"is_archived": True}, user
        )
        assert archived.status_code == 200, archived.text
        assert [
            row["conversation_id"] for row in await _list(client, notebook_id, user)
        ] == [first, third, second]

        # 再归档一个：置顶那个依然在最前，归档的不被摘掉
        await _patch(client, notebook_id, second, {"is_archived": True}, user)
        rows = await _list(client, notebook_id, user)
        assert [row["conversation_id"] for row in rows] == [first, third, second]
        assert [row["is_archived"] for row in rows] == [False, True, True]


# --------------------------------------------------------------------------
# 迁移与契约（不依赖数据库的静态检查）
# --------------------------------------------------------------------------


@requires_db
@pytest.mark.asyncio
async def test_migration_007_is_idempotent(monkeypatch):
    """迁移 007 重复执行不报错、不重复加列，且列确实存在且可空。"""
    import importlib.util
    import sys

    backend_root = Path(__file__).resolve().parents[1]
    name = "migration_007_conversation_archive"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(
            name, backend_root / "migrations" / "007_conversation_archive.py"
        )
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    migration = sys.modules[name]

    async with make_db() as db:
        monkeypatch.setattr(migration, "get_session", db)
        await migration.up()  # 新库上这里是新增，已有列则跳过
        assert await migration.up() is False, "第二次执行不该重复加列"

        async with db() as session:
            row = (
                await session.execute(
                    text(
                        "SELECT data_type, is_nullable FROM information_schema.columns "
                        "WHERE table_name = 'conversations' "
                        "AND column_name = 'archived_at'"
                    )
                )
            ).mappings().first()

    assert row is not None, "conversations.archived_at 不存在"
    assert row["data_type"] == "timestamp without time zone"
    assert row["is_nullable"] == "YES"


def test_column_and_api_models_declare_is_archived():
    """列、读取链路、Pydantic 响应/请求模型三处都要有，漏一处就静默丢字段。"""
    from api.chat import ConversationItem, ConversationUpdate
    from storage.models import Conversation

    assert "archived_at" in Conversation.__table__.columns
    assert "is_archived" in ConversationItem.model_fields
    assert "is_archived" in ConversationUpdate.model_fields
    # 默认值：未归档
    assert ConversationItem(conversation_id="x").is_archived is False

# 文件内既有纯内存用例，也有需要真实库的；后者另带 integration 标记
pytestmark = pytest.mark.unit
