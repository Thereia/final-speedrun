"""检索范围落库（迁移 031）：`messages.file_ids` 的写、读、以及刷新后重跑。

为什么单独一个文件：上一单只把范围放进请求里，范围活在前端那条提问上。刷新之后
历史消息从后端拉回，**没有范围字段可以带**，于是「重新生成」退回「全部资料」。
这次修的就是这一条：范围跟着那条消息落库，历史接口再把它带回来。

契约只有三条，全部钉在这里：

1. **写**：带 `file_ids` 的提问行存下那几个 id；省略 / null / 空数组一律存 `NULL`
   （不是 `[]`）——「全部」在库里只有一种写法，读回来也只有一种语义。
2. **读**：历史接口把 `file_ids` 原样带回；`NULL` 读成「全部」。
3. **重跑**：刷新后前端把库里那份范围喂回来，检索范围与首次一致；库里那份范围
   已经失效（文件被移出笔记本 / 被停用）时**照样 404**——越权闸门没挪位置。

测试 seam 与 tests/test_qa_file_scope.py 相同：LLM / 检索 / 笔记本归属 / 消息仓储
换成替身，图是真的 build_graph()。真实 JSONB 与新列的持久化另用同文件末尾的
integration 用例（真 PostgreSQL）。

运行：
    cd backend
    .venv\\Scripts\\python.exe -m pytest tests/test_message_file_scope.py -v
"""

from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from main import app
from notebook_test_utils import (
    FakeRedis,
    cleanup_user,
    make_db,
    requires_db,
    unique_user,
)
from services.chat_service import ChatRepository, ChatTurn, load_history, prepare
from services.notebook_service import NotebookService

from chat_test_utils import FakePreferenceStore, headers_for, parse_sse
from test_chat_stream import Deps

# 固定 UUID：真实仓储会把非 UUID 直接判成不存在，形状要与真库一致
A = "11111111-1111-4111-8111-111111111111"
B = "22222222-2222-4222-8222-222222222222"
C = "33333333-3333-4333-8333-333333333333"
STRANGER = "99999999-9999-4999-8999-999999999999"

MATERIALS = {
    A: ("讲义 A", "A 的原文：时间片轮转让每个进程轮流使用 CPU"),
    B: ("讲义 B", "B 的原文：进程调度的目标是公平与吞吐"),
    C: ("讲义 C", "C 的原文：死锁需要四个条件同时成立"),
}

QUESTION = "讲讲时间片轮转"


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


# --------------------------------------------------------------------------
# 造数与断言辅助
# --------------------------------------------------------------------------


def _seed_materials(deps: Deps, notebook_id: str) -> None:
    """三份课件：既进「可用资料」（判归属），也进检索结果（判范围）。"""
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


def _ask(client: TestClient, notebook_id: str, **body):
    """发一轮流式对话。body 里的 file_ids 会**原样**进请求体（含空数组）。"""
    return client.post(
        f"/api/notebooks/{notebook_id}/chat/stream",
        json={"message": QUESTION, "learning_path": "C", **body},
        headers=headers_for("alice"),
    )


def _history(client: TestClient, notebook_id: str, user: str = "alice") -> list[dict]:
    """刷新页面时前端唯一能看到的东西：历史消息接口。"""
    resp = client.get(
        f"/api/notebooks/{notebook_id}/messages", headers=headers_for(user)
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["messages"]


def _stored_scope(client: TestClient, notebook_id: str) -> list[str] | None:
    """前端「重新生成」用的那一份范围：库里最后一条 user 消息上的 `file_ids`。

    这就是 `regenerate()` 的全部依据（前端只认这一份，不按选择器重算）。
    """
    users = [item for item in _history(client, notebook_id) if item["role"] == "user"]
    assert users, "库里没有提问行"
    return users[-1].get("file_ids")


def _regenerate(client: TestClient, notebook_id: str, file_ids: list[str] | None):
    """照前端的写法重新生成：范围来自那条消息，没有范围就干脆不传。

    `regenerate()` 里是 `fileIds: lastUser?.fileIds`，后端的编码函数会把
    undefined 整个丢掉——省略在这里同义于「全部」。
    """
    body: dict = {
        "message": QUESTION,
        "learning_path": "C",
        "regenerate": True,
    }
    if file_ids:
        body["file_ids"] = file_ids
    return client.post(
        f"/api/notebooks/{notebook_id}/chat/stream",
        json=body,
        headers=headers_for("alice"),
    )


def _titles(frames: list[dict]) -> set[str]:
    for frame in reversed(frames):
        if frame.get("type") == "sources":
            return {source["doc_title"] for source in frame["sources"]}
    raise AssertionError(f"这一轮没有 sources 帧：{frames}")


def _user_rows(deps: Deps, notebook_id: str) -> list[dict]:
    return [row for row in deps.repository.rows(notebook_id) if row["role"] == "user"]


def _row_scope(row: dict):
    """替身里没有这一列时返回 None：与「老数据 file_ids IS NULL」同一语义。"""
    return row.get("file_ids")


# --------------------------------------------------------------------------
# 验收 1/2：写入
# --------------------------------------------------------------------------


def test_partial_scope_is_written_on_the_user_message(client, redis, deps):
    """验收 1：带 `file_ids` 发一条 → 提问行存下那几个 id（同一会话里也读得回来）。"""
    notebook_id = deps.notebook()
    _seed_materials(deps, notebook_id)

    _ask(client, notebook_id, file_ids=[A, B])

    users = _user_rows(deps, notebook_id)
    assert [_row_scope(row) for row in users] == [[A, B]]


def test_unlimited_scope_is_written_as_null(client, redis, deps):
    """验收 2：省略 / null / 空数组都存 `NULL`，不是 `[]`。

    「全部」在库里只允许一种写法：存 `[]` 会让读侧要判两遍，而两种表示迟早会
    有一边被漏掉（`[]` 被当成「什么都不查」是最坏的那种漏法）。
    """
    notebook_id = deps.notebook()
    _seed_materials(deps, notebook_id)

    _ask(client, notebook_id)
    _ask(client, notebook_id, file_ids=[])
    _ask(client, notebook_id, file_ids=None)

    users = _user_rows(deps, notebook_id)
    assert [_row_scope(row) for row in users] == [None, None, None]


# --------------------------------------------------------------------------
# 验收 3：历史回带
# --------------------------------------------------------------------------


def test_history_carries_the_scope_of_each_question(client, redis, deps):
    """验收 3：历史接口把范围带回来；没限定范围的那条是 `null`（= 全部）。"""
    notebook_id = deps.notebook()
    _seed_materials(deps, notebook_id)

    _ask(client, notebook_id, file_ids=[A])
    _ask(client, notebook_id)

    users = [item for item in _history(client, notebook_id) if item["role"] == "user"]
    assert [item["file_ids"] for item in users] == [[A], None]


# --------------------------------------------------------------------------
# 验收 4：刷新后重新生成（本次要修的 bug）
# --------------------------------------------------------------------------


def test_regenerate_after_refresh_keeps_the_scope(client, redis, deps):
    """验收 4：拉历史 → 用那条消息的范围重跑 → 检索范围与首次一致。

    这条就是 bug 本身：范围不落库时，刷新之后前端根本没有范围可带，重新生成
    悄悄退回「全部资料」——用户问的还是同一句话，凭什么换一批资料。
    """
    notebook_id = deps.notebook()
    _seed_materials(deps, notebook_id)

    first = parse_sse(_ask(client, notebook_id, file_ids=[A]).text)
    assert _titles(first) == {"讲义 A"}

    # 刷新：内存里的东西全没了，只剩历史接口这一份数据
    scope = _stored_scope(client, notebook_id)
    again = parse_sse(_regenerate(client, notebook_id, scope).text)

    assert _titles(again) == {"讲义 A"}


def test_regenerate_rewrites_the_stored_scope(client, redis, deps):
    """改了勾选再重跑：库里那条消息的范围跟着这一轮走，下次刷新才不会退回旧值。

    与上一条配对：上一条保证「不传就用库里的」，这一条保证「传了就把库里的改成
    新的」。两条都少了，「以库里那条消息为准」就成了「以第一次为准」。
    """
    notebook_id = deps.notebook()
    _seed_materials(deps, notebook_id)

    _ask(client, notebook_id, file_ids=[A])
    parse_sse(_regenerate(client, notebook_id, [A, B]).text)

    assert _stored_scope(client, notebook_id) == [A, B]
    # 再解释一次：范围变宽了，重新生成时检索到的也就是两份
    assert _titles(parse_sse(_regenerate(client, notebook_id, [A, B]).text)) == {
        "讲义 A",
        "讲义 B",
    }


def test_regenerate_with_an_explicit_full_scope_clears_the_stored_one(client, redis, deps):
    """重跑时把范围放开到「全部」：库里要写回 `NULL`，不能留着上一次的窄范围。"""
    notebook_id = deps.notebook()
    _seed_materials(deps, notebook_id)

    _ask(client, notebook_id, file_ids=[A])
    parse_sse(_regenerate(client, notebook_id, None).text)

    assert _stored_scope(client, notebook_id) is None
    assert _titles(parse_sse(_regenerate(client, notebook_id, None).text)) == {
        "讲义 A",
        "讲义 B",
        "讲义 C",
    }


# --------------------------------------------------------------------------
# 验收 5：越权仍拦
# --------------------------------------------------------------------------


def test_regenerate_still_404s_when_the_stored_file_was_removed(client, redis, deps):
    """验收 5：库里那条消息的范围含已停用的资料 → 重跑 404，且不泄露任何内容。

    历史回来的 `file_ids` 是**上一次**的快照，文件可能早已被移出笔记本或停用。
    越权闸门的位置不能动：它仍在 `prepare` 里、开流之前。
    """
    notebook_id = deps.notebook()
    _seed_materials(deps, notebook_id)
    _ask(client, notebook_id, file_ids=[A, B])
    scope = _stored_scope(client, notebook_id)
    assert scope == [A, B]

    # 用户后来把 B 从笔记本里停用了（等价于移出：都不再「可用」）
    deps.repository.seed_file(notebook_id, B, is_enabled=False)
    prompts_before = len(deps.llm.requests)

    resp = _regenerate(client, notebook_id, scope)

    assert resp.status_code == 404
    assert "B 的原文" not in resp.text
    # 一个模型调用都没发生：拒绝在开流之前
    assert len(deps.llm.requests) == prompts_before


# --------------------------------------------------------------------------
# 验收 6：老数据不炸
# --------------------------------------------------------------------------


def test_legacy_message_without_scope_regenerates_as_all(client, redis, deps):
    """验收 6：`file_ids IS NULL` 的老消息重跑按「全部」处理，不报错。

    老数据不是坏数据：它们当时确实没有「范围」这个概念，`NULL` 就是「全部」。
    """
    notebook_id = deps.notebook()
    _seed_materials(deps, notebook_id)
    deps.repository.seed_history(notebook_id, [("user", QUESTION)])

    assert _stored_scope(client, notebook_id) is None
    frames = parse_sse(_regenerate(client, notebook_id, None).text)

    assert _titles(frames) == {"讲义 A", "讲义 B", "讲义 C"}
    assert any(frame.get("type") == "done" for frame in frames)


# --------------------------------------------------------------------------
# 真实 JSONB：写什么进库、读什么出来
# --------------------------------------------------------------------------

DIM = 2048


def _one_hot(index: int) -> str:
    vector = [0.0] * DIM
    vector[index] = 1.0
    return "[" + ",".join(repr(value) for value in vector) + "]"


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


async def _seed_file(
    db, *, user_id: str, notebook_id: str, filename: str, enabled: bool = True
) -> str:
    file_id = uuid.uuid4()
    async with db() as session:
        await session.execute(
            text(
                "INSERT INTO files "
                "(id, user_id, sha256, original_filename, doc_type, category, "
                " file_path, size, created_at) "
                "VALUES (:id, :user_id, :sha256, :filename, 'pdf', 'material', "
                "        '/tmp/msg-file-scope.pdf', 1, now() AT TIME ZONE 'UTC')"
            ),
            {
                "id": file_id,
                "user_id": user_id,
                "sha256": uuid.uuid4().hex + uuid.uuid4().hex,
                "filename": filename,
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


async def _raw_scope(db, notebook_id: uuid.UUID) -> object:
    """直接看库里的那一列：JSONB 里是不是真的存了数组 / 是不是真的 NULL。"""
    async with db() as session:
        row = (
            await session.execute(
                text(
                    "SELECT file_ids, jsonb_typeof(file_ids) AS kind FROM messages "
                    "WHERE notebook_id = :nid AND role = 'user' "
                    "ORDER BY created_at, id"
                ),
                {"nid": notebook_id},
            )
        ).mappings().all()
    return row


@requires_db
@pytest.mark.asyncio
async def test_write_turn_stores_the_scope_as_jsonb_or_null():
    """验收 1/2 的真实列：非空范围进 JSONB 数组，其余一律 `NULL`（不是 `[]`）。"""
    user = unique_user("t_msgscope_write")
    async with make_db() as db:
        try:
            notebook_id = await _seed_notebook(db, user, "范围落库")
            own = await _seed_file(
                db, user_id=user, notebook_id=str(notebook_id), filename="课件一.pdf"
            )
            repo = ChatRepository(session_factory=db)

            await repo.write_turn(
                notebook_id=str(notebook_id),
                answer="答",
                user_message="只在这份里问",
                user_file_ids=[own],
            )
            await repo.write_turn(
                notebook_id=str(notebook_id), answer="答", user_message="不限范围地问"
            )

            rows = await _raw_scope(db, notebook_id)
            assert [row["file_ids"] for row in rows] == [[own], None]
            assert [row["kind"] for row in rows] == ["array", None]
        finally:
            await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_history_and_regenerate_reuse_the_stored_scope():
    """验收 3/4 的真实读路径：`load_history` 带回范围，`prepare(regenerate=True)` 用它。

    这两步就是刷新之后前端能做的全部动作：拉历史、拿那条消息的范围重跑。
    """
    user = unique_user("t_msgscope_regen")
    async with make_db() as db:
        try:
            notebook_id = await _seed_notebook(db, user, "刷新后重跑")
            own = await _seed_file(
                db, user_id=user, notebook_id=str(notebook_id), filename="课件一.pdf"
            )
            repo = ChatRepository(session_factory=db)
            notebooks = NotebookService(session_factory=db)
            await repo.write_turn(
                notebook_id=str(notebook_id),
                answer="首次回答",
                user_message=QUESTION,
                user_file_ids=[own],
            )

            history = await load_history(
                str(notebook_id), user, repository=repo, notebooks=notebooks
            )
            scope = next(item["file_ids"] for item in history if item["role"] == "user")
            assert scope == [own]

            prepared = await prepare(
                ChatTurn(
                    user_id=user,
                    notebook_id=str(notebook_id),
                    message="请求体里的这句会被忽略",
                    regenerate=True,
                    file_ids=scope,
                ),
                repository=repo,
                notebooks=notebooks,
                preferences=FakePreferenceStore(),
            )
            assert prepared.file_ids == [own]
            # 重新生成用的提问仍是库里那一句，不是请求体里的那句
            assert prepared.turn.message == QUESTION
        finally:
            await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_regenerate_404s_when_a_stored_file_is_no_longer_available():
    """验收 5 的真实归属校验：范围里的文件被移出笔记本后，重跑仍 404。"""
    from exceptions import NotFoundException

    user = unique_user("t_msgscope_revoked")
    async with make_db() as db:
        try:
            notebook_id = await _seed_notebook(db, user, "文件被移除")
            first = await _seed_file(
                db, user_id=user, notebook_id=str(notebook_id), filename="课件一.pdf"
            )
            second = await _seed_file(
                db, user_id=user, notebook_id=str(notebook_id), filename="课件二.pdf"
            )
            repo = ChatRepository(session_factory=db)
            notebooks = NotebookService(session_factory=db)
            await repo.write_turn(
                notebook_id=str(notebook_id),
                answer="首次回答",
                user_message=QUESTION,
                user_file_ids=[first, second],
            )

            # 用户后来把第二份移出了笔记本：历史里的快照不会自动更新
            async with db() as session:
                await session.execute(
                    text(
                        "DELETE FROM notebook_files "
                        "WHERE notebook_id = :nid AND file_id = :fid"
                    ),
                    {"nid": notebook_id, "fid": uuid.UUID(second)},
                )
                await session.commit()

            history = await load_history(
                str(notebook_id), user, repository=repo, notebooks=notebooks
            )
            scope = next(item["file_ids"] for item in history if item["role"] == "user")
            assert scope == [first, second]

            with pytest.raises(NotFoundException):
                await prepare(
                    ChatTurn(
                        user_id=user,
                        notebook_id=str(notebook_id),
                        message=QUESTION,
                        regenerate=True,
                        file_ids=scope,
                    ),
                    repository=repo,
                    notebooks=notebooks,
                    preferences=FakePreferenceStore(),
                )
        finally:
            await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_legacy_rows_without_scope_read_as_null():
    """验收 6 的真实列：`file_ids IS NULL` 的老行读回来是 None，不抛异常。"""
    user = unique_user("t_msgscope_legacy")
    async with make_db() as db:
        try:
            notebook_id = await _seed_notebook(db, user, "老数据")
            async with db() as session:
                await session.execute(
                    text(
                        "INSERT INTO messages (id, notebook_id, role, content, "
                        "created_at) VALUES (:id, :nid, 'user', :content, "
                        "now() AT TIME ZONE 'UTC')"
                    ),
                    {
                        "id": uuid.uuid4(),
                        "nid": notebook_id,
                        "content": QUESTION,
                    },
                )
                await session.commit()

            repo = ChatRepository(session_factory=db)
            history = await load_history(
                str(notebook_id),
                user,
                repository=repo,
                notebooks=NotebookService(session_factory=db),
            )
            assert history[0]["file_ids"] is None
        finally:
            await cleanup_user(db, user)
