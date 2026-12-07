
from __future__ import annotations

import asyncio
import json
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from modules.chat.agent import nodes as nodes_mod
from main import app
from notebook_test_utils import (
    cleanup_user,
    make_db,
    requires_db,
    unique_user,
)
from modules.chat.service import ChatRepository, ChatTurn, prepare
from modules.notebook.service import NotebookService

from chat_test_utils import (
    FakeIngestion,
    FakePreferenceStore,
    FakeRedis,
    headers_for,
    parse_sse,
)
from test_chat_stream import Deps

A = "11111111-1111-4111-8111-111111111111"
B = "22222222-2222-4222-8222-222222222222"
C = "33333333-3333-4333-8333-333333333333"
MIDTERM = "44444444-4444-4444-8444-444444444444"
FINAL = "55555555-5555-4555-8555-555555555555"
STRANGER = "99999999-9999-4999-8999-999999999999"

MATERIALS = {
    A: ("讲义 A", "A 的原文：时间片轮转让每个进程轮流使用 CPU"),
    B: ("讲义 B", "B 的原文：进程调度的目标是公平与吞吐"),
    C: ("讲义 C", "C 的原文：死锁需要四个条件同时成立"),
}


@pytest.fixture
def client() -> TestClient:
    return TestClient(app)


@pytest.fixture
def redis(monkeypatch):
    from storage import redis_client as redis_module

    fake = FakeRedis()
    monkeypatch.setattr(redis_module, "redis_client", fake)
    return fake


@pytest.fixture
def deps(monkeypatch) -> Deps:
    return Deps(monkeypatch)




def _seed_materials(deps: Deps, notebook_id: str) -> None:
    for file_id, (title, content) in MATERIALS.items():
        deps.repository.seed_file(notebook_id, file_id)
        deps.ingestion.seed(
            notebook_id,
            [
                {
                    "doc_title": title,
                    "chunk_index": 0,
                    "score": 0.9,
                    "content": content,
                    "file_id": file_id,
                    "page_number": 1,
                }
            ],
        )


def _seed_exam(deps: Deps, notebook_id: str, file_id: str, title: str) -> None:
    deps.repository.seed_file(notebook_id, file_id, category="exam")
    deps.ingestion.seed_exams(
        notebook_id,
        [{"file_id": file_id, "title": title, "doc_type": "pdf", "segment_count": 0}],
    )


def _ask(client: TestClient, notebook_id: str, **body):
    return client.post(
        f"/api/notebooks/{notebook_id}/chat/stream",
        json={"message": "讲讲时间片轮转", "learning_path": "C", **body},
        headers=headers_for("alice"),
    )


def _sources(frames: list[dict]) -> list[dict]:
    for frame in reversed(frames):
        if frame.get("type") == "sources":
            return frame["sources"]
    raise AssertionError(f"这一轮没有 sources 帧：{frames}")


def _titles(frames: list[dict]) -> set[str]:
    return {source["doc_title"] for source in _sources(frames)}


def _all_prompts(deps: Deps) -> str:
    return "\n".join(deps.llm.prompts())




def test_omitted_file_ids_searches_the_whole_notebook(client, redis, deps):
    notebook_id = deps.notebook()
    _seed_materials(deps, notebook_id)

    frames = parse_sse(_ask(client, notebook_id).text)

    assert _titles(frames) == {"讲义 A", "讲义 B", "讲义 C"}
    assert any(frame.get("type") == "done" for frame in frames)


def test_two_file_ids_scope_the_retrieval_and_hide_the_third(client, redis, deps):
    notebook_id = deps.notebook()
    _seed_materials(deps, notebook_id)

    frames = parse_sse(_ask(client, notebook_id, file_ids=[A, B]).text)

    assert {source["file_id"] for source in _sources(frames)} == {A, B}
    assert "C 的原文" not in _all_prompts(deps)
    assert _all_prompts(deps).count("A 的原文") >= 1


def test_empty_file_ids_behaves_like_omitted(client, redis, deps):
    notebook_id = deps.notebook()
    _seed_materials(deps, notebook_id)

    empty = parse_sse(_ask(client, notebook_id, file_ids=[]).text)
    null = parse_sse(_ask(client, notebook_id, file_ids=None).text)

    assert _titles(empty) == {"讲义 A", "讲义 B", "讲义 C"}
    assert _titles(null) == {"讲义 A", "讲义 B", "讲义 C"}




def test_foreign_file_id_is_404_and_leaks_nothing(client, redis, deps):
    notebook_id = deps.notebook()
    _seed_materials(deps, notebook_id)

    other_notebook = deps.notebook("bob")
    deps.repository.seed_file(other_notebook, STRANGER)
    deps.ingestion.seed(
        other_notebook,
        [
            {
                "doc_title": "别人的机密讲义",
                "chunk_index": 0,
                "score": 0.99,
                "content": "别人的机密原文",
                "file_id": STRANGER,
                "page_number": 1,
            }
        ],
    )

    resp = _ask(client, notebook_id, file_ids=[A, STRANGER])

    assert resp.status_code == 404
    assert "机密" not in resp.text
    assert deps.llm.requests == []


def test_disabled_or_unknown_file_id_is_404(client, redis, deps):
    notebook_id = deps.notebook()
    _seed_materials(deps, notebook_id)
    deps.repository.seed_file(notebook_id, STRANGER, is_enabled=False)

    disabled = _ask(client, notebook_id, file_ids=[A, STRANGER])
    unknown = _ask(client, notebook_id, file_ids=["not-a-uuid"])

    assert disabled.status_code == 404
    assert unknown.status_code == 404
    assert deps.llm.requests == []


def test_own_ids_pass_the_same_guard(client, redis, deps):
    notebook_id = deps.notebook()
    _seed_materials(deps, notebook_id)

    resp = _ask(client, notebook_id, file_ids=[A])

    assert resp.status_code == 200




def test_exam_id_is_accepted_but_adds_no_evidence(client, redis, deps):
    notebook_id = deps.notebook()
    _seed_materials(deps, notebook_id)
    _seed_exam(deps, notebook_id, MIDTERM, "期中卷")

    only_exam = parse_sse(_ask(client, notebook_id, file_ids=[MIDTERM]).text)
    with_material = parse_sse(_ask(client, notebook_id, file_ids=[MIDTERM, C]).text)

    assert _sources(only_exam) == []
    assert _titles(with_material) == {"讲义 C"}




def test_exam_list_is_complete_without_scope(client, redis, deps):
    notebook_id = deps.notebook()
    _seed_materials(deps, notebook_id)
    _seed_exam(deps, notebook_id, MIDTERM, "期中卷")
    _seed_exam(deps, notebook_id, FINAL, "期末卷")

    _ask(client, notebook_id)

    prompt = deps.llm.compose_requests()[-1]["messages"][-1]["content"]
    assert "期中卷" in prompt and "期末卷" in prompt


def test_exam_list_follows_the_scope(client, redis, deps):
    notebook_id = deps.notebook()
    _seed_materials(deps, notebook_id)
    _seed_exam(deps, notebook_id, MIDTERM, "期中卷")
    _seed_exam(deps, notebook_id, FINAL, "期末卷")

    _ask(client, notebook_id, file_ids=[A, MIDTERM])

    prompt = deps.llm.compose_requests()[-1]["messages"][-1]["content"]
    assert "期中卷" in prompt
    assert "期末卷" not in prompt
    assert "B 的原文" not in prompt




def _tool_state(**overrides) -> dict:
    state = {
        "user_id": "alice",
        "notebook_id": "nb-1",
        "learning_path": "C",
        "messages": [],
        "retrieved_context": [
            {"number": 1, "doc_title": "讲义 A", "page_number": 1, "content": "A 的原文"}
        ],
        "knowledge_points": [],
        "understanding_gaps": [],
        "exam_points": [],
        "selected_tools": [],
        "tool_results": [],
        "preference_snapshot": "",
        "final_response": "",
        "retry_count": 0,
        "pending_tool_calls": [
            {
                "id": "c1",
                "name": "search_evidence",
                "arguments": json.dumps({"query": "换个说法再搜"}),
            }
        ],
        "tool_messages": [],
        "search_count": 0,
        "tool_rounds": 0,
        "force_final": False,
        "draft_text": "",
        "invalid_citations": [],
    }
    state.update(overrides)
    return state


def test_extra_search_keeps_the_scope(monkeypatch):
    ingestion = FakeIngestion()
    ingestion.seed(
        "nb-1",
        [
            {
                "doc_title": "讲义 A",
                "chunk_index": 1,
                "score": 0.85,
                "content": "A 的第二段原文",
                "file_id": A,
                "page_number": 2,
            },
            {
                "doc_title": "讲义 C",
                "chunk_index": 0,
                "score": 0.8,
                "content": "C 的原文",
                "file_id": C,
                "page_number": 2,
            },
        ],
    )
    monkeypatch.setattr(nodes_mod, "_ingestion", ingestion)

    out = asyncio.run(nodes_mod.execute_tools_node(_tool_state(file_ids=[A])))

    assert ingestion.calls[-1]["file_ids"] == [A]
    contents = [row["content"] for row in out["retrieved_context"]]
    assert "A 的第二段原文" in contents
    assert "C 的原文" not in contents


def test_extra_search_without_scope_stays_unlimited(monkeypatch):
    ingestion = FakeIngestion()
    monkeypatch.setattr(nodes_mod, "_ingestion", ingestion)

    asyncio.run(nodes_mod.execute_tools_node(_tool_state()))

    assert ingestion.calls[-1]["file_ids"] is None




def test_regenerate_keeps_the_requested_scope(client, redis, deps):
    notebook_id = deps.notebook()
    _seed_materials(deps, notebook_id)
    deps.repository.seed_history(notebook_id, [("user", "讲讲时间片轮转")])

    resp = client.post(
        f"/api/notebooks/{notebook_id}/chat/stream",
        json={
            "message": "讲讲时间片轮转",
            "learning_path": "C",
            "regenerate": True,
            "file_ids": [A],
        },
        headers=headers_for("alice"),
    )

    frames = parse_sse(resp.text)
    assert _titles(frames) == {"讲义 A"}


def test_regenerate_rejects_a_foreign_scope(client, redis, deps):
    notebook_id = deps.notebook()
    _seed_materials(deps, notebook_id)
    deps.repository.seed_history(notebook_id, [("user", "讲讲时间片轮转")])
    deps.repository.seed_file(deps.notebook("bob"), STRANGER)

    resp = client.post(
        f"/api/notebooks/{notebook_id}/chat/stream",
        json={
            "message": "讲讲时间片轮转",
            "learning_path": "C",
            "regenerate": True,
            "file_ids": [STRANGER],
        },
        headers=headers_for("alice"),
    )

    assert resp.status_code == 404
    assert deps.llm.requests == []



DIM = 2048


def _one_hot(index: int) -> str:
    vector = [0.0] * DIM
    vector[index] = 1.0
    return "[" + ",".join(repr(value) for value in vector) + "]"


async def _seed_file(
    db,
    *,
    user_id: str,
    notebook_id: str,
    filename: str,
    category: str = "material",
    enabled: bool = True,
) -> str:
    file_id = uuid.uuid4()
    async with db() as session:
        await session.execute(
            text(
                "INSERT INTO files "
                "(id, user_id, sha256, original_filename, doc_type, category, "
                " file_path, size, created_at) "
                "VALUES (:id, :user_id, :sha256, :filename, 'pdf', :category, "
                "        '/tmp/qa-file-scope.pdf', 1, now() AT TIME ZONE 'UTC')"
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
                "INSERT INTO notebook_files "
                "(id, notebook_id, file_id, display_name, is_enabled, added_at) "
                "VALUES (:id, :notebook_id, :file_id, NULL, :enabled, "
                "        now() AT TIME ZONE 'UTC')"
            ),
            {
                "id": uuid.uuid4(),
                "notebook_id": uuid.UUID(str(notebook_id)),
                "file_id": file_id,
                "enabled": enabled,
            },
        )
        await session.execute(
            text(
                "INSERT INTO chunks "
                "(id, file_id, chunk_index, content, embedding, page_number, created_at) "
                "VALUES (:id, :file_id, 0, :content, CAST(:embedding AS vector), 1, "
                "        now() AT TIME ZONE 'UTC')"
            ),
            {
                "id": uuid.uuid4(),
                "file_id": file_id,
                "content": f"{filename} 的正文",
                "embedding": _one_hot(0),
            },
        )
        await session.commit()
    return str(file_id)


async def _seed_notebook(db, user_id: str, title: str) -> uuid.UUID:
    notebook_id = uuid.uuid4()
    async with db() as session:
        await session.execute(
            text(
                "INSERT INTO notebooks (id, user_id, title, created_at, updated_at) "
                "VALUES (:id, :user_id, :title, now() AT TIME ZONE 'UTC', "
                "        now() AT TIME ZONE 'UTC')"
            ),
            {"id": notebook_id, "user_id": user_id, "title": title},
        )
        await session.commit()
    return notebook_id


@requires_db
@pytest.mark.asyncio
async def test_eligible_file_ids_keeps_only_owned_enabled_files():
    """验收 4 的真实 SQL：别人的 / 停用的 / 不存在的都回不来，试卷回得来。"""
    user = unique_user("t_scope")
    other_user = unique_user("t_scope_other")
    async with make_db() as db:
        try:
            mine = await _seed_notebook(db, user, "我的本")
            theirs = await _seed_notebook(db, other_user, "别人的本")
            own = await _seed_file(db, user_id=user, notebook_id=str(mine), filename="我的课件.pdf")
            exam = await _seed_file(
                db,
                user_id=user,
                notebook_id=str(mine),
                filename="我的期中卷.pdf",
                category="exam",
            )
            off = await _seed_file(
                db,
                user_id=user,
                notebook_id=str(mine),
                filename="停用的课件.pdf",
                enabled=False,
            )
            stranger = await _seed_file(
                db, user_id=other_user, notebook_id=str(theirs), filename="别人的课件.pdf"
            )

            repo = ChatRepository(session_factory=db)
            got = await repo.eligible_file_ids(
                str(mine), user, [own, exam, off, stranger, "not-a-uuid"]
            )

            assert set(got) == {own, exam}
        finally:
            await cleanup_user(db, user)
            await cleanup_user(db, other_user)


@requires_db
@pytest.mark.asyncio
async def test_prepare_rejects_foreign_ids_and_normalizes_empty():
    """验收 1/3/4 走完整用例路径：空 → None，别人的 → 404，自己的原样保留。"""
    from exceptions import NotFoundException

    user = unique_user("t_scope_prep")
    other_user = unique_user("t_scope_prep_other")
    async with make_db() as db:
        try:
            mine = await _seed_notebook(db, user, "我的本")
            theirs = await _seed_notebook(db, other_user, "别人的本")
            own = await _seed_file(db, user_id=user, notebook_id=str(mine), filename="我的课件.pdf")
            stranger = await _seed_file(
                db, user_id=other_user, notebook_id=str(theirs), filename="别人的课件.pdf"
            )

            repo = ChatRepository(session_factory=db)
            notebooks = NotebookService(session_factory=db)
            preferences = FakePreferenceStore()

            async def prepare_with(file_ids):
                return await prepare(
                    ChatTurn(
                        user_id=user,
                        notebook_id=str(mine),
                        message="只在这份里问",
                        file_ids=file_ids,
                    ),
                    repository=repo,
                    notebooks=notebooks,
                    preferences=preferences,
                )

            assert (await prepare_with(None)).file_ids is None
            assert (await prepare_with([])).file_ids is None
            assert (await prepare_with([own])).file_ids == [own]

            with pytest.raises(NotFoundException):
                await prepare_with([stranger])
        finally:
            await cleanup_user(db, user)
            await cleanup_user(db, other_user)


@requires_db
@pytest.mark.asyncio
async def test_resolve_file_scope_does_not_leak_which_id_was_wrong():
    """404 的正文不带 id：回显哪个 id 有问题，接口就成了「这个 id 存不存在」的探测面。"""
    from modules.chat.service import _resolve_file_scope

    from exceptions import NotFoundException

    user = unique_user("t_scope_msg")
    other_user = unique_user("t_scope_msg_other")
    async with make_db() as db:
        try:
            mine = await _seed_notebook(db, user, "我的本")
            theirs = await _seed_notebook(db, other_user, "别人的本")
            own = await _seed_file(db, user_id=user, notebook_id=str(mine), filename="我的课件.pdf")
            stranger = await _seed_file(
                db, user_id=other_user, notebook_id=str(theirs), filename="别人的课件.pdf"
            )

            repo = ChatRepository(session_factory=db)
            with pytest.raises(NotFoundException) as caught:
                await _resolve_file_scope(repo, str(mine), user, [own, stranger])

            assert stranger not in str(caught.value)
        finally:
            await cleanup_user(db, user)
            await cleanup_user(db, other_user)
