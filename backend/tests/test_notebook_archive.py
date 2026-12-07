
from __future__ import annotations

import uuid
from datetime import datetime
from contextlib import asynccontextmanager

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from modules.chat.agent.graph import build_graph
from main import app
from notebook_test_utils import (
    FakeRedis,
    cleanup_user,
    fetch_scalar,
    make_db,
    requires_db,
    unique_user,
)
from modules.chat.service import ChatRepository
from modules.notebook.service import NotebookService

from chat_test_utils import FakeReviewScheduler, headers_for, install_api_deps




@asynccontextmanager
async def _env(monkeypatch):
    """返回 (client, notebooks, repo, user, db)；退出时清掉该用户的全部数据。"""
    from storage import redis_client as redis_module

    user = unique_user("t_nb_archive")
    async with make_db() as db:
        monkeypatch.setattr(redis_module, "redis_client", FakeRedis())
        notebooks = NotebookService(session_factory=db)
        repo = ChatRepository(session_factory=db)
        install_api_deps(
            monkeypatch,
            graph=build_graph(),
            repository=repo,
            notebooks=notebooks,
        )
        from modules.notebook import api as notebooks_module

        monkeypatch.setattr(notebooks_module, "notebook_service", notebooks)
        monkeypatch.setattr(
            notebooks_module, "scheduler", FakeReviewScheduler()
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


async def _turn(repo: ChatRepository, notebook_id: str, question: str = "第一问") -> None:
    await repo.write_turn(
        notebook_id=notebook_id,
        user_message=question,
        answer="答一句",
    )


async def _patch(client, notebook_id: str, payload: dict, user: str):
    return await client.patch(
        f"/api/notebooks/{notebook_id}",
        json=payload,
        headers=headers_for(user),
    )


async def _list(client, user: str) -> list[dict]:
    resp = await client.get("/api/notebooks", headers=headers_for(user))
    assert resp.status_code == 200, resp.text
    return resp.json()["notebooks"]


async def _archived_at(db, notebook_id: str):
    return await fetch_scalar(
        db,
        "SELECT archived_at FROM notebooks WHERE id = :nid",
        {"nid": uuid.UUID(notebook_id)},
    )




@requires_db
@pytest.mark.asyncio
async def test_archive_is_visible_in_notebook_list(monkeypatch):
    """归档后 PATCH 与 GET 都返回 is_archived=true；未归档的笔记本仍是 false。"""
    async with _env(monkeypatch) as (client, notebooks, repo, user, _db):
        archived = await _notebook(notebooks, user, "要归档的笔记本")
        kept = await _notebook(notebooks, user, "不归档的笔记本")

        resp = await _patch(client, archived, {"is_archived": True}, user)
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["notebook_id"] == archived
        assert body["is_archived"] is True
        assert body["title"] == "要归档的笔记本"
        assert body["is_pinned"] is False
        assert body["message_count"] == 0

        listing = {row["notebook_id"]: row for row in await _list(client, user)}
        assert set(listing) == {archived, kept}
        assert listing[archived]["is_archived"] is True
        assert listing[kept]["is_archived"] is False




@requires_db
@pytest.mark.asyncio
async def test_unarchive_sets_archived_at_back_to_null(monkeypatch):
    async with _env(monkeypatch) as (client, notebooks, _repo, user, db):
        notebook_id = await _notebook(notebooks, user, "归档再取消")

        archived = await _patch(client, notebook_id, {"is_archived": True}, user)
        assert archived.status_code == 200, archived.text
        archived_at = await _archived_at(db, notebook_id)
        assert archived_at is not None
        host_utc_now = datetime.utcnow()
        assert abs((archived_at - host_utc_now).total_seconds()) < 60

        unarchived = await _patch(client, notebook_id, {"is_archived": False}, user)
        assert unarchived.status_code == 200, unarchived.text
        assert unarchived.json()["is_archived"] is False

        assert await _archived_at(db, notebook_id) is None
        listing = await _list(client, user)
        assert [row["notebook_id"] for row in listing] == [notebook_id]
        assert listing[0]["is_archived"] is False




@requires_db
@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"title": None, "is_pinned": None, "is_archived": None},
        {"title": "   "},
        {"title": "长" * 201},
    ],
)
async def test_empty_or_invalid_patch_is_still_422(monkeypatch, payload):
    async with _env(monkeypatch) as (client, notebooks, _repo, user, db):
        notebook_id = await _notebook(notebooks, user, "原问题")

        resp = await _patch(client, notebook_id, payload, user)

        assert resp.status_code == 422, resp.text
        assert resp.json()["code"] == 422
        assert await _archived_at(db, notebook_id) is None




@requires_db
@pytest.mark.asyncio
async def test_archive_patch_requires_ownership(monkeypatch):
    """别人的笔记本一律 404：跨用户与不存在同形，不给探测留信道。"""
    async with _env(monkeypatch) as (client, notebooks, _repo, user, db):
        mine = await _notebook(notebooks, user, "我的笔记本")
        assert (await _patch(client, mine, {"is_archived": True}, user)).status_code == 200

        bob = unique_user("t_nb_archive_bob")
        try:
            bob_notebook = await _notebook(notebooks, bob, "bob 的笔记本")
            cross_user = await _patch(
                client, bob_notebook, {"is_archived": True}, user
            )
            assert cross_user.status_code == 404, cross_user.text
            assert cross_user.json()["code"] == 404

            missing = await _patch(
                client, str(uuid.uuid4()), {"is_archived": True}, user
            )
            assert missing.status_code == 404
            assert missing.json()["code"] == 404

            assert await _archived_at(db, bob_notebook) is None
        finally:
            await cleanup_user(db, bob)




@requires_db
@pytest.mark.asyncio
async def test_archived_notebook_messages_are_still_readable(monkeypatch):
    async with _env(monkeypatch) as (client, notebooks, repo, user, _db):
        notebook_id = await _notebook(notebooks, user, "归档也要能回看")
        await _turn(repo, notebook_id, "归档也要能回看")

        resp = await _patch(client, notebook_id, {"is_archived": True}, user)
        assert resp.status_code == 200, resp.text

        history = await client.get(
            f"/api/notebooks/{notebook_id}/messages",
            headers=headers_for(user),
        )
        assert history.status_code == 200, history.text
        messages = history.json()["messages"]
        assert [row["role"] for row in messages] == ["user", "assistant"]
        assert [row["content"] for row in messages] == ["归档也要能回看", "答一句"]




@requires_db
@pytest.mark.asyncio
async def test_list_order_puts_chat_and_edit_time_ahead_of_creation(monkeypatch):
    """排序列本身：聊天顶 last_message_at，重命名顶 updated_at，两者都压过 created。

    这条用例对应方案里定死的那一句：
        ORDER BY is_pinned DESC, COALESCE(last_message_at, updated_at) DESC
    """
    async with _env(monkeypatch) as (client, notebooks, repo, user, _db):
        first = await _notebook(notebooks, user, "一")
        second = await _notebook(notebooks, user, "二")
        third = await _notebook(notebooks, user, "三")
        assert [row["notebook_id"] for row in await _list(client, user)] == [
            third,
            second,
            first,
        ]

        await _turn(repo, first, "聊一句")
        assert [row["notebook_id"] for row in await _list(client, user)] == [
            first,
            third,
            second,
        ]

        renamed = await _patch(client, second, {"title": "改名了"}, user)
        assert renamed.status_code == 200, renamed.text
        assert [row["notebook_id"] for row in await _list(client, user)] == [
            second,
            first,
            third,
        ]
        listing = {row["notebook_id"]: row for row in await _list(client, user)}
        assert listing[second]["last_message_at"] is None
        assert listing[first]["last_message_at"] is not None
        assert listing[first]["message_count"] == 2


@requires_db
@pytest.mark.asyncio
async def test_rename_sorts_above_an_earlier_chat_turn(monkeypatch):
    """后发生的改名必须压过先发生的聊天——排序键只有一个钟。

    排序键是 `COALESCE(last_message_at, updated_at)`：聊天写左边、改名写右边，
    两个刻度必须来自**同一个钟**，否则「谁更新」这件事就由两个钟的快慢决定，
    而不是由事件发生的先后决定。

    改前 updated_at / archived_at 走库钟（SQL 的 `now() AT TIME ZONE 'UTC'`），
    而 last_message_at、created_at 走主机钟（Python `utcnow()`）。本机比库快
    约 0.5 秒时，刚改名的反而排在先聊过天的后面（2026-11-26 实测）。
    """
    async with _env(monkeypatch) as (client, notebooks, repo, user, db):
        chatted = await _notebook(notebooks, user, "先聊天")
        touched = await _notebook(notebooks, user, "后改名")
        await _turn(repo, chatted, "先聊一句")

        resp = await _patch(client, touched, {"title": "后改名（已改）"}, user)
        assert resp.status_code == 200, resp.text

        rows = await _list(client, user)
        assert [row["notebook_id"] for row in rows] == [touched, chatted], (
            "后发生的改名没压过先发生的聊天，列表成了 "
            f"{[row['notebook_id'] for row in rows]}"
        )

        renamed_at = await fetch_scalar(
            db,
            "SELECT updated_at FROM notebooks WHERE id = :nid",
            {"nid": uuid.UUID(touched)},
        )
        chatted_at = await fetch_scalar(
            db,
            "SELECT last_message_at FROM notebooks WHERE id = :nid",
            {"nid": uuid.UUID(chatted)},
        )
        assert renamed_at > chatted_at, (
            f"改名时间 {renamed_at} 没有晚于聊天时间 {chatted_at}：排序键跨了两个钟"
        )

        archived = await _patch(client, touched, {"is_archived": True}, user)
        assert archived.status_code == 200, archived.text
        assert [row["notebook_id"] for row in await _list(client, user)] == [
            touched,
            chatted,
        ]
        assert await _archived_at(db, touched) is not None


@requires_db
@pytest.mark.asyncio
async def test_chat_does_not_bump_updated_at(monkeypatch):
    """硬约束：聊天只写 last_message_at，updated_at 只有上传/改名才动。

    两个时间戳混用的话，列表排序会把「刚建的空笔记本」排到「刚聊过的」前面。
    """
    async with _env(monkeypatch) as (client, notebooks, repo, user, db):
        notebook_id = await _notebook(notebooks, user, "只聊天")
        before = await fetch_scalar(
            db,
            "SELECT updated_at FROM notebooks WHERE id = :nid",
            {"nid": uuid.UUID(notebook_id)},
        )

        await _turn(repo, notebook_id, "聊一句")

        after = await fetch_scalar(
            db,
            "SELECT updated_at FROM notebooks WHERE id = :nid",
            {"nid": uuid.UUID(notebook_id)},
        )
        last_message_at = await fetch_scalar(
            db,
            "SELECT last_message_at FROM notebooks WHERE id = :nid",
            {"nid": uuid.UUID(notebook_id)},
        )
        assert after == before, "聊天把 updated_at 顶起来了"
        assert last_message_at is not None


@requires_db
@pytest.mark.asyncio
async def test_archiving_does_not_change_pinned_order(monkeypatch):
    async with _env(monkeypatch) as (client, notebooks, repo, user, _db):
        first = await _notebook(notebooks, user, "第一")
        second = await _notebook(notebooks, user, "第二")
        third = await _notebook(notebooks, user, "第三")
        await _turn(repo, first, "第一问")
        await _turn(repo, second, "第二问")
        await _turn(repo, third, "第三问")
        assert [row["notebook_id"] for row in await _list(client, user)] == [
            third,
            second,
            first,
        ]

        pinned = await _patch(client, first, {"is_pinned": True}, user)
        assert pinned.status_code == 200, pinned.text

        archived = await _patch(client, third, {"is_archived": True}, user)
        assert archived.status_code == 200, archived.text
        assert [row["notebook_id"] for row in await _list(client, user)] == [
            first,
            third,
            second,
        ]

        await _patch(client, second, {"is_archived": True}, user)
        rows = await _list(client, user)
        assert [row["notebook_id"] for row in rows] == [first, third, second]
        assert [row["is_archived"] for row in rows] == [False, True, True]




def test_notebook_model_and_api_models_declare_pin_archive_fields():
    from modules.notebook.api import NotebookSummary, NotebookUpdateRequest
    from storage.models import Notebook

    columns = Notebook.__table__.columns
    assert "archived_at" in columns
    assert "is_pinned" in columns
    assert "last_message_at" in columns

    assert "is_archived" in NotebookSummary.model_fields
    assert "is_pinned" in NotebookSummary.model_fields
    assert "message_count" in NotebookSummary.model_fields
    assert "last_message_at" in NotebookSummary.model_fields
    assert "is_archived" in NotebookUpdateRequest.model_fields
    assert "is_pinned" in NotebookUpdateRequest.model_fields
    summary = NotebookSummary(notebook_id="x", title="t")
    assert summary.is_archived is False
    assert summary.is_pinned is False
    assert summary.last_message_at is None
    assert summary.message_count == 0


def test_conversations_layer_is_gone():
    import storage.models as models
    from main import app

    assert not hasattr(models, "Conversation")
    assert "conversations" not in models.Base.metadata.tables

    paths = app.openapi()["paths"]
    assert not [p for p in paths if "conversation" in p]


pytestmark = pytest.mark.unit
