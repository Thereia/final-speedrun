"""对话上下文与消息持久化（ADR-001 方案 B）。

三组断言，从便宜到贵：

1. **多轮上下文**（内存替身）：第二轮请求里必须能看到上一轮的 user 与 assistant
   各一条——用假 LLM 断言它实际收到的 messages，而不是断言我们自己拼的列表。
2. **token 预算**：历史超预算时截断，但至少保留最近 4 条；单条超长也不能被
   切成 0 条。
3. **真实 PostgreSQL**：重启（新建图与服务实例、换一个连接池）后历史仍读得出来；
   检索只命中当前笔记本；`conversation_checkpoints` 不再被写入；迁移 002 幂等。

真实库不可达时第三组自动 skip（同 tests/test_notebooks_api.py 的约定）。

运行：
    cd backend
    .venv\\Scripts\\python.exe -m pytest tests/test_chat_history.py -v
"""

import uuid
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from agent.graph import build_graph, graph as default_graph
from main import app
from notebook_test_utils import StubEmbedding, cleanup_user, db_available, make_db, unique_user
from services import chat_service

from chat_test_utils import (
    FIXED_ANSWER,
    FakeIngestion,
    FakeLearner,
    FakeLLM,
    FakeNotebookService,
    FakeRedis,
    InMemoryChatRepository,
    headers_for,
    install_agent_deps,
    install_api_deps,
    parse_sse,
)


# --------------------------------------------------------------------------
# 公共装配（内存替身）
# --------------------------------------------------------------------------


class Deps:
    def __init__(self, monkeypatch):
        self.llm = FakeLLM()
        self.ingestion = FakeIngestion()
        self.notebooks = FakeNotebookService()
        self.repository = InMemoryChatRepository()
        self.learner = FakeLearner()
        install_agent_deps(monkeypatch, self.llm, self.ingestion)
        self.graph = build_graph()
        install_api_deps(
            monkeypatch,
            graph=self.graph,
            learner=self.learner,
            repository=self.repository,
            notebooks=self.notebooks,
        )

    def notebook(self, user: str = "alice") -> str:
        return self.notebooks.new(user)


@pytest.fixture
def deps(monkeypatch) -> Deps:
    return Deps(monkeypatch)


@pytest.fixture
def client() -> TestClient:
    return TestClient(app)


@pytest.fixture
def redis(monkeypatch) -> FakeRedis:
    from storage import redis_client as redis_module

    fake = FakeRedis()
    monkeypatch.setattr(redis_module, "redis_client", fake)
    return fake


class _RecordingGraph:
    """只记录进入图的 state，不跑节点：用来看"喂给模型的历史是哪几条"。"""

    def __init__(self) -> None:
        self.states: list[dict] = []

    async def astream(self, state, stream_mode=None):
        self.states.append(state)
        yield "values", {"knowledge_points": [], "selected_tools": []}


# --------------------------------------------------------------------------
# 1. 验收 1：第二轮能看到上一轮的 user 与 assistant
# --------------------------------------------------------------------------


def test_second_round_sees_previous_user_and_assistant(client, redis, deps):
    """同一 conversation_id 追问：给模型的 messages 里要有上一轮两个角色各一条。"""
    notebook_id = deps.notebook()
    first_question = "第一问：时间片轮转是什么？"
    second_question = "第二问：那它和优先级调度怎么选？"

    first = client.post(
        f"/api/notebooks/{notebook_id}/chat",
        json={"message": first_question},
        headers=headers_for("alice"),
    )
    assert first.status_code == 200, first.text
    conversation_id = first.json()["conversation_id"]

    second = client.post(
        f"/api/notebooks/{notebook_id}/chat",
        json={"message": second_question, "conversation_id": conversation_id},
        headers=headers_for("alice"),
    )
    assert second.status_code == 200, second.text
    assert second.json()["conversation_id"] == conversation_id

    # 断言的是假 LLM 在第二轮真的收到了什么
    compose_request = deps.llm.compose_requests()[-1]
    messages = compose_request["messages"]

    assert [m["role"] for m in messages] == ["user", "assistant", "user"]
    assert first_question in messages[0]["content"]
    assert messages[1]["content"] == FIXED_ANSWER
    # 本轮问题在最后一条里（compose 把它包进整合提示词，历史消息则原样透传）
    assert second_question in messages[2]["content"]


def test_messages_are_persisted_with_role_and_sources(client, redis, deps):
    """一轮对话两行 messages；assistant 行带 sources。"""
    notebook_id = deps.notebook()
    deps.ingestion.seed(
        notebook_id,
        [
            {
                "doc_title": "操作系统",
                "chunk_index": 0,
                "score": 0.9,
                "content": "时间片轮转",
            }
        ],
    )

    resp = client.post(
        f"/api/notebooks/{notebook_id}/chat",
        json={"message": "时间片"},
        headers=headers_for("alice"),
    )

    conversation_id = resp.json()["conversation_id"]
    rows = deps.repository.messages[conversation_id]

    assert [(row["role"], row["content"]) for row in rows] == [
        ("user", "时间片"),
        ("assistant", FIXED_ANSWER),
    ]
    assert rows[1]["sources"] == [
        {"doc_title": "操作系统", "chunk_index": 0, "score": 0.9, "content": "时间片轮转"}
    ]
    assert rows[0]["sources"] is None
    # 会话的最后消息时间跟着推进
    assert deps.repository.conversations[conversation_id]["last_message_at"] >= rows[1]["created_at"]


def test_conversation_title_comes_from_first_question(client, redis, deps):
    """标题取首条用户消息前 20 字，不额外调 LLM（第二次提问也不改标题）。"""
    notebook_id = deps.notebook()
    long_question = "这是一个非常长的问题" + "很长" * 20

    first = client.post(
        f"/api/notebooks/{notebook_id}/chat",
        json={"message": long_question},
        headers=headers_for("alice"),
    )
    conversation_id = first.json()["conversation_id"]

    assert (
        deps.repository.conversations[conversation_id]["title"]
        == long_question[: chat_service.TITLE_MAX_CHARS]
    )

    client.post(
        f"/api/notebooks/{notebook_id}/chat",
        json={"message": "换个话题", "conversation_id": conversation_id},
        headers=headers_for("alice"),
    )

    assert (
        deps.repository.conversations[conversation_id]["title"]
        == long_question[: chat_service.TITLE_MAX_CHARS]
    )


# --------------------------------------------------------------------------
# 2. 验收 2：token 预算截断，但至少保留最近 4 条
# --------------------------------------------------------------------------


def test_select_recent_keeps_floor_when_budget_is_tight():
    history = [
        {"role": "user" if index % 2 == 0 else "assistant", "content": f"第{index}条" * 50}
        for index in range(10)
    ]

    selected = chat_service.select_recent(history, max_tokens=10, min_messages=4)

    assert len(selected) == 4
    assert selected == history[-4:]


def test_select_recent_keeps_everything_within_budget():
    history = [{"role": "user", "content": "短"} for _ in range(6)]

    selected = chat_service.select_recent(history, max_tokens=100_000, min_messages=4)

    assert selected == history


def test_single_huge_message_never_truncates_to_zero():
    """单条就超预算时仍保留最近 4 条：否则模型当场失忆。"""
    history = [
        {"role": "user", "content": "长" * 20_000},
        {"role": "assistant", "content": "也长" * 10_000},
        {"role": "user", "content": "还是长" * 10_000},
        {"role": "assistant", "content": "继续长" * 10_000},
    ]

    selected = chat_service.select_recent(history, max_tokens=100, min_messages=4)

    assert selected == history


def test_request_uses_truncated_history(client, redis, deps, monkeypatch):
    """真打一次请求：漫出预算的历史只把最近 4 条喂进图。"""
    notebook_id = deps.notebook()
    recorder = _RecordingGraph()
    import api.chat as chat_module

    # 先建会话并铺 10 条长历史
    conversation_id = client.post(
        f"/api/notebooks/{notebook_id}/chat",
        json={"message": "开场"},
        headers=headers_for("alice"),
    ).json()["conversation_id"]
    deps.repository.messages[conversation_id] = []
    deps.repository.seed_history(
        conversation_id,
        [
            ("user" if index % 2 == 0 else "assistant", f"第{index}条" * 900)
            for index in range(10)
        ],
    )

    monkeypatch.setattr(chat_module, "graph", recorder)
    resp = client.post(
        f"/api/notebooks/{notebook_id}/chat",
        json={"message": "最新一问", "conversation_id": conversation_id},
        headers=headers_for("alice"),
    )

    assert resp.status_code == 200, resp.text
    state_messages = recorder.states[0]["messages"]
    # 4 条历史 + 本轮提问
    assert len(state_messages) == 5
    assert state_messages[0].content.startswith("第6条")
    assert state_messages[-1].content == "最新一问"


def test_estimate_tokens_counts_cjk_and_ascii_differently():
    # 中文按 1 token/字，英文按 4 字符/token，两者都加上固定开销
    assert chat_service.estimate_tokens("中文五个字") == 5 + chat_service.MESSAGE_TOKEN_OVERHEAD
    assert chat_service.estimate_tokens("abcdefgh") == 2 + chat_service.MESSAGE_TOKEN_OVERHEAD
    assert chat_service.estimate_tokens("") == 0


# --------------------------------------------------------------------------
# 历史会话读取（左侧栏 + 切换会话回填）
# --------------------------------------------------------------------------


def test_conversation_list_is_scoped_and_counted(client, redis, deps):
    notebook_id = deps.notebook()
    other = deps.notebook()
    headers = headers_for("alice")

    first = client.post(
        f"/api/notebooks/{notebook_id}/chat", json={"message": "第一问"}, headers=headers
    ).json()["conversation_id"]
    second = client.post(
        f"/api/notebooks/{notebook_id}/chat", json={"message": "另一问"}, headers=headers
    ).json()["conversation_id"]
    # 别的笔记本里的会话不能出现在这个笔记本的列表里
    client.post(f"/api/notebooks/{other}/chat", json={"message": "别的"}, headers=headers)

    resp = client.get(f"/api/notebooks/{notebook_id}/conversations", headers=headers)

    assert resp.status_code == 200, resp.text
    conversations = resp.json()["conversations"]
    assert [row["conversation_id"] for row in conversations] == [second, first]
    assert all(row["message_count"] == 2 for row in conversations)
    assert conversations[0]["title"] == "另一问"
    assert conversations[0]["last_message_at"] >= conversations[0]["created_at"]


def test_conversation_messages_include_sources(client, redis, deps):
    notebook_id = deps.notebook()
    deps.ingestion.seed(
        notebook_id,
        [{"doc_title": "操作系统", "chunk_index": 0, "score": 0.9, "content": "时间片轮转"}],
    )
    headers = headers_for("alice")

    conversation_id = client.post(
        f"/api/notebooks/{notebook_id}/chat", json={"message": "时间片"}, headers=headers
    ).json()["conversation_id"]

    resp = client.get(
        f"/api/notebooks/{notebook_id}/conversations/{conversation_id}/messages",
        headers=headers,
    )

    assert resp.status_code == 200, resp.text
    messages = resp.json()["messages"]
    assert [row["role"] for row in messages] == ["user", "assistant"]
    assert messages[0]["content"] == "时间片"
    assert messages[0]["sources"] is None
    assert messages[1]["content"] == FIXED_ANSWER
    assert messages[1]["sources"][0]["doc_title"] == "操作系统"


def test_messages_of_foreign_conversation_are_404(client, redis, deps):
    mine = deps.notebook()
    other = deps.notebook()
    headers = headers_for("alice")
    foreign = client.post(
        f"/api/notebooks/{other}/chat", json={"message": "别人的"}, headers=headers
    ).json()["conversation_id"]

    resp = client.get(
        f"/api/notebooks/{mine}/conversations/{foreign}/messages", headers=headers
    )

    assert resp.status_code == 404
    assert resp.json()["code"] == 404


# --------------------------------------------------------------------------
# 整轮一次入库：会话与两条消息只在流正常结束后写（A1）
# --------------------------------------------------------------------------


class _ExplodingGraph:
    """图一开始就炸：这一轮不该留下任何会话或消息。"""

    async def astream(self, *args, **kwargs):
        raise RuntimeError("图挂了")
        yield  # pragma: no cover - 让它成为异步生成器


def test_new_conversation_is_written_only_after_stream_ends(client, redis, deps):
    """新会话：流跑完才有 conversations 1 行 + messages 2 行，且 user 在前。"""
    notebook_id = deps.notebook()

    resp = client.post(
        f"/api/notebooks/{notebook_id}/chat/stream",
        json={"message": "第一问"},
        headers=headers_for("alice"),
    )
    assert resp.status_code == 200, resp.text

    done = [frame for frame in parse_sse(resp.text) if frame["type"] == "done"]
    assert len(done) == 1
    conversation_id = done[0]["conversation_id"]

    # done 帧里的 id 与库里那行会话是同一个
    assert list(deps.repository.conversations) == [conversation_id]
    rows = deps.repository.messages[conversation_id]
    assert [row["role"] for row in rows] == ["user", "assistant"]
    assert rows[0]["content"] == "第一问"
    assert rows[1]["content"] == FIXED_ANSWER
    # 提问必须排在回答前面：同一时间戳下顺序由随机 UUID 决定
    assert rows[0]["created_at"] < rows[1]["created_at"]
    assert [call["is_new"] for call in deps.repository.write_calls] == [True]


@pytest.mark.asyncio
async def test_prepare_generates_new_conversation_without_writing(deps):
    """prepare 的新会话分支只生成 id：库里查不到它，历史直接视为空。"""
    notebook_id = deps.notebook()

    prepared = await chat_service.prepare(
        chat_service.ChatTurn(user_id="alice", notebook_id=notebook_id, message="第一问"),
        repository=deps.repository,
        notebooks=deps.notebooks,
    )

    assert prepared.is_new is True
    assert prepared.history == []
    uuid.UUID(prepared.conversation_id)  # 是合法 UUID
    assert deps.repository.conversations == {}
    assert deps.repository.messages == {}


@pytest.mark.asyncio
async def test_prepare_existing_conversation_is_not_new(deps):
    """续聊分支：is_new=False，历史照常从库里读。"""
    notebook_id = deps.notebook()
    conversation_id = await deps.repository.create_conversation(notebook_id, "旧会话")
    deps.repository.seed_history(
        conversation_id, [("user", "上一问"), ("assistant", "上一答")]
    )

    prepared = await chat_service.prepare(
        chat_service.ChatTurn(
            user_id="alice",
            notebook_id=notebook_id,
            message="追问",
            conversation_id=conversation_id,
        ),
        repository=deps.repository,
        notebooks=deps.notebooks,
    )

    assert prepared.is_new is False
    assert prepared.conversation_id == conversation_id
    assert [row["content"] for row in prepared.history] == ["上一问", "上一答"]


def test_graph_failure_writes_nothing(client, redis, deps, monkeypatch):
    """图抛异常：会话与消息一条都不写（不是「先写用户消息，再补助手消息」）。"""
    import api.chat as chat_module

    notebook_id = deps.notebook()
    monkeypatch.setattr(chat_module, "graph", _ExplodingGraph())

    resp = client.post(
        f"/api/notebooks/{notebook_id}/chat/stream",
        json={"message": "第一问"},
        headers=headers_for("alice"),
    )

    assert resp.status_code == 200
    assert [frame["type"] for frame in parse_sse(resp.text)][-1] == "error"
    assert deps.repository.conversations == {}
    assert deps.repository.messages == {}
    assert deps.repository.write_calls == []


@pytest.mark.asyncio
async def test_closing_stream_early_writes_nothing(deps):
    """消费方提前 aclose 生成器：async for 之后的落库代码不执行，一条都不写。

    这正是「取消」在服务端的样子：客户端断开 → 异步生成器被 close。
    """
    notebook_id = deps.notebook()
    prepared = await chat_service.prepare(
        chat_service.ChatTurn(user_id="alice", notebook_id=notebook_id, message="第一问"),
        repository=deps.repository,
        notebooks=deps.notebooks,
    )
    agen = chat_service.stream_events(
        prepared, graph=deps.graph, learner=deps.learner, repository=deps.repository
    )

    first = await agen.__anext__()
    assert first["type"] == "stage"
    await agen.aclose()

    assert deps.repository.conversations == {}
    assert deps.repository.messages == {}
    assert deps.repository.write_calls == []


@pytest.mark.asyncio
async def test_breaking_out_of_stream_writes_nothing(deps):
    """看到一部分 token 就 break（用户中途取消）：本轮同样不留痕。"""
    notebook_id = deps.notebook()
    prepared = await chat_service.prepare(
        chat_service.ChatTurn(user_id="alice", notebook_id=notebook_id, message="第一问"),
        repository=deps.repository,
        notebooks=deps.notebooks,
    )
    agen = chat_service.stream_events(
        prepared, graph=deps.graph, learner=deps.learner, repository=deps.repository
    )
    try:
        async for event in agen:
            if event["type"] == "token":
                break
    finally:
        await agen.aclose()

    assert deps.repository.conversations == {}
    assert deps.repository.messages == {}


def test_second_round_reuses_conversation_and_appends_two_messages(client, redis, deps):
    """已有会话的第二轮：不新建 conversation，只多 2 条 message，is_new=False。"""
    notebook_id = deps.notebook()
    headers = headers_for("alice")

    conversation_id = client.post(
        f"/api/notebooks/{notebook_id}/chat",
        json={"message": "第一问"},
        headers=headers,
    ).json()["conversation_id"]

    second = client.post(
        f"/api/notebooks/{notebook_id}/chat",
        json={"message": "第二问", "conversation_id": conversation_id},
        headers=headers,
    )
    assert second.status_code == 200, second.text

    assert list(deps.repository.conversations) == [conversation_id]
    rows = deps.repository.messages[conversation_id]
    assert [row["role"] for row in rows] == ["user", "assistant", "user", "assistant"]
    assert [call["is_new"] for call in deps.repository.write_calls] == [True, False]


# --------------------------------------------------------------------------
# 会话管理：重命名 / 置顶 / 删除（B3）
# --------------------------------------------------------------------------


def _new_conversation(client, notebook_id: str, message: str, user: str = "alice") -> str:
    """跑一轮对话拿一个真实会话 id（新会话走流结束落库那条路）。"""
    resp = client.post(
        f"/api/notebooks/{notebook_id}/chat",
        json={"message": message},
        headers=headers_for(user),
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["conversation_id"]


def _list_ids(client, notebook_id: str, user: str = "alice") -> list[str]:
    resp = client.get(
        f"/api/notebooks/{notebook_id}/conversations", headers=headers_for(user)
    )
    assert resp.status_code == 200, resp.text
    return [row["conversation_id"] for row in resp.json()["conversations"]]


def test_conversation_can_be_renamed(client, redis, deps):
    """改名后返回更新后的摘要，列表也立刻反映新标题。"""
    notebook_id = deps.notebook()
    headers = headers_for("alice")
    conversation_id = _new_conversation(client, notebook_id, "原问题")

    resp = client.patch(
        f"/api/notebooks/{notebook_id}/conversations/{conversation_id}",
        json={"title": "  新标题  "},
        headers=headers,
    )

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["conversation_id"] == conversation_id
    assert body["title"] == "新标题"  # 前后空白被 strip
    assert body["is_pinned"] is False
    assert body["message_count"] == 2
    assert body["created_at"] and body["last_message_at"]

    listing = client.get(
        f"/api/notebooks/{notebook_id}/conversations", headers=headers
    ).json()["conversations"]
    assert listing[0]["title"] == "新标题"
    assert listing[0]["is_pinned"] is False


@pytest.mark.parametrize(
    "payload",
    [
        {},  # 两个字段都没给：空 PATCH 是客户端 bug
        {"title": "   "},  # strip 后为空
        {"title": "长" * 101},  # 超过 100 字（不静默截断）
    ],
)
def test_conversation_patch_rejects_bad_payload(client, redis, deps, payload):
    notebook_id = deps.notebook()
    headers = headers_for("alice")
    conversation_id = _new_conversation(client, notebook_id, "问一句")

    resp = client.patch(
        f"/api/notebooks/{notebook_id}/conversations/{conversation_id}",
        json=payload,
        headers=headers,
    )

    assert resp.status_code == 422, resp.text
    assert resp.json()["code"] == 422


def test_pinned_conversation_sorts_first_and_unpin_restores(client, redis, deps):
    """置顶排最前；取消置顶后回到按最近消息的排序。"""
    notebook_id = deps.notebook()
    headers = headers_for("alice")

    first = _new_conversation(client, notebook_id, "第一问")
    second = _new_conversation(client, notebook_id, "第二问")
    third = _new_conversation(client, notebook_id, "第三问")
    assert _list_ids(client, notebook_id) == [third, second, first]

    pinned = client.patch(
        f"/api/notebooks/{notebook_id}/conversations/{first}",
        json={"is_pinned": True},
        headers=headers,
    )
    assert pinned.status_code == 200, pinned.text
    assert pinned.json()["is_pinned"] is True
    assert _list_ids(client, notebook_id) == [first, third, second]

    unpinned = client.patch(
        f"/api/notebooks/{notebook_id}/conversations/{first}",
        json={"is_pinned": False},
        headers=headers,
    )
    assert unpinned.status_code == 200, unpinned.text
    assert unpinned.json()["is_pinned"] is False
    assert _list_ids(client, notebook_id) == [third, second, first]


def test_conversation_patch_and_delete_require_ownership(client, redis, deps):
    """跨账号 403；同一用户拿别的笔记本的会话 id 则 404（不区分 403）。"""
    alice = headers_for("alice")

    bob_notebook = deps.notebook("bob")
    bob_conversation = _new_conversation(client, bob_notebook, "bob 的提问", user="bob")

    for method, kwargs in (("patch", {"json": {"title": "改"}}), ("delete", {})):
        resp = getattr(client, method)(
            f"/api/notebooks/{bob_notebook}/conversations/{bob_conversation}",
            headers=alice,
            **kwargs,
        )
        assert resp.status_code == 403, resp.text
        assert resp.json()["code"] == 403
    # bob 的会话没被 alice 动过
    assert bob_conversation in deps.repository.conversations

    mine = deps.notebook()
    other = deps.notebook()
    conversation_id = _new_conversation(client, mine, "我的提问")

    patched = client.patch(
        f"/api/notebooks/{other}/conversations/{conversation_id}",
        json={"title": "改"},
        headers=alice,
    )
    assert patched.status_code == 404
    deleted = client.delete(
        f"/api/notebooks/{other}/conversations/{conversation_id}", headers=alice
    )
    assert deleted.status_code == 404


def test_delete_conversation_removes_it_and_second_delete_is_404(client, redis, deps):
    notebook_id = deps.notebook()
    headers = headers_for("alice")
    conversation_id = _new_conversation(client, notebook_id, "要删的会话")
    assert len(deps.repository.messages[conversation_id]) == 2

    resp = client.delete(
        f"/api/notebooks/{notebook_id}/conversations/{conversation_id}", headers=headers
    )

    assert resp.status_code == 204, resp.text
    assert resp.content == b""
    assert conversation_id not in deps.repository.conversations
    assert conversation_id not in deps.repository.messages
    assert _list_ids(client, notebook_id) == []

    # 第二次删除按 404（不是幂等 204）
    again = client.delete(
        f"/api/notebooks/{notebook_id}/conversations/{conversation_id}", headers=headers
    )
    assert again.status_code == 404
    # 历史消息也取不到了
    messages = client.get(
        f"/api/notebooks/{notebook_id}/conversations/{conversation_id}/messages",
        headers=headers,
    )
    assert messages.status_code == 404


# --------------------------------------------------------------------------
# 重新生成上一条回答
# --------------------------------------------------------------------------


def test_regenerate_replaces_last_answer_without_duplicating_question(client, redis, deps):
    """单轮会话重新生成：user 行还是 1 条，assistant 还是 1 条，内容换新。"""
    notebook_id = deps.notebook()
    headers = headers_for("alice")
    conversation_id = _new_conversation(client, notebook_id, "第一问")

    deps.llm.answer_pieces = ["重新生成的回答。"]
    resp = client.post(
        f"/api/notebooks/{notebook_id}/chat/stream",
        json={
            "message": "请求体里的这句必须被忽略",
            "conversation_id": conversation_id,
            "regenerate": True,
        },
        headers=headers,
    )

    assert resp.status_code == 200, resp.text
    frames = parse_sse(resp.text)
    done = [frame for frame in frames if frame["type"] == "done"]
    assert len(done) == 1
    assert done[0]["conversation_id"] == conversation_id

    rows = deps.repository.messages[conversation_id]
    # 提问没有重复、回答被原地替换（不是又追加一条）
    assert [row["role"] for row in rows] == ["user", "assistant"]
    assert [row["content"] for row in rows] == ["第一问", "重新生成的回答。"]
    assert deps.repository.write_calls[-1]["replace_last_assistant"] is True
    assert deps.repository.write_calls[-1]["user_message"] is None
    # 列表里仍然只有这一个会话，标题也没被重新生成改掉
    assert list(deps.repository.conversations) == [conversation_id]
    assert deps.repository.conversations[conversation_id]["title"] == "第一问"


def test_regenerate_prompt_excludes_previous_answer(client, redis, deps):
    """两轮会话重新生成：prompt 里不能出现上一版回答，提问只能出现一次。"""
    notebook_id = deps.notebook()
    headers = headers_for("alice")
    conversation_id = _new_conversation(client, notebook_id, "第一问")

    deps.llm.answer_pieces = ["第二轮的旧回答。"]
    client.post(
        f"/api/notebooks/{notebook_id}/chat",
        json={"message": "第二问", "conversation_id": conversation_id},
        headers=headers,
    )

    deps.llm.answer_pieces = ["第二问的新回答。"]
    client.post(
        f"/api/notebooks/{notebook_id}/chat/stream",
        json={
            "message": "忽略我",
            "conversation_id": conversation_id,
            "regenerate": True,
        },
        headers=headers,
    )

    # 图实际收到的消息：第一轮的一问一答 + 第二轮提问（末尾旧回答不进 prompt）
    request = deps.llm.compose_requests()[-1]
    messages = request["messages"]
    assert [message["role"] for message in messages] == ["user", "assistant", "user"]
    joined = " ".join(message["content"] for message in messages)
    assert "第二轮的旧回答。" not in joined
    assert "忽略我" not in joined
    # 提问只出现一次：历史里没有、只有末尾这次
    assert sum("第二问" in message["content"] for message in messages) == 1

    # 库里：上一轮回答保留，末尾旧回答被换成新的
    rows = deps.repository.messages[conversation_id]
    assert [row["role"] for row in rows] == ["user", "assistant", "user", "assistant"]
    assert [row["content"] for row in rows] == [
        "第一问",
        FIXED_ANSWER,
        "第二问",
        "第二问的新回答。",
    ]


def test_regenerate_requires_conversation_id(client, redis, deps):
    """缺 conversation_id 在开流前就 422，不是一个 error 帧。"""
    notebook_id = deps.notebook()

    resp = client.post(
        f"/api/notebooks/{notebook_id}/chat/stream",
        json={"message": "重跑", "regenerate": True},
        headers=headers_for("alice"),
    )

    assert resp.status_code == 422, resp.text
    assert resp.json()["code"] == 422
    # 没开流，也没建任何会话
    assert deps.repository.conversations == {}


def test_regenerate_without_question_is_422(client, redis, deps):
    """会话里一条 user 消息都没有：没有可重新生成的提问。"""
    notebook_id = deps.notebook()
    conversation_id = str(uuid.uuid4())
    deps.repository.conversations[conversation_id] = {
        "conversation_id": conversation_id,
        "notebook_id": notebook_id,
        "title": "空会话",
        "is_pinned": False,
        "created_at": datetime.utcnow(),
        "last_message_at": None,
    }
    deps.repository.messages[conversation_id] = []

    resp = client.post(
        f"/api/notebooks/{notebook_id}/chat/stream",
        json={"message": "随便", "conversation_id": conversation_id, "regenerate": True},
        headers=headers_for("alice"),
    )

    assert resp.status_code == 422, resp.text
    assert resp.json()["code"] == 422


def test_regenerate_requires_ownership(client, redis, deps):
    """跨账号 403；跨笔记本的会话 id 404（与普通对话同一套口径）。"""
    alice = headers_for("alice")

    bob_notebook = deps.notebook("bob")
    bob_conversation = _new_conversation(client, bob_notebook, "bob 的提问", user="bob")
    cross_account = client.post(
        f"/api/notebooks/{bob_notebook}/chat/stream",
        json={
            "message": "重跑",
            "conversation_id": bob_conversation,
            "regenerate": True,
        },
        headers=alice,
    )
    assert cross_account.status_code == 403
    assert cross_account.json()["code"] == 403

    mine = deps.notebook()
    other = deps.notebook()
    conversation_id = _new_conversation(client, mine, "我的提问")
    cross_notebook = client.post(
        f"/api/notebooks/{other}/chat/stream",
        json={
            "message": "重跑",
            "conversation_id": conversation_id,
            "regenerate": True,
        },
        headers=alice,
    )
    assert cross_notebook.status_code == 404
    assert cross_notebook.json()["code"] == 404


def test_regenerate_without_trailing_answer_appends_one(client, redis, deps):
    """历史遗留「有提问没回答」：只补写回答，绝不能删上一轮的回答。"""
    notebook_id = deps.notebook()
    headers = headers_for("alice")
    conversation_id = _new_conversation(client, notebook_id, "第一问")

    # 造一条没有回答的提问（正常链路不会出现；取消语义是不留痕，这里模拟旧数据）
    deps.repository.messages[conversation_id].append(
        {
            "role": "user",
            "content": "第二问",
            "created_at": datetime.utcnow(),
            "sources": None,
            "stages": None,
            "selected_tools": None,
        }
    )

    deps.llm.answer_pieces = ["补写的回答。"]
    resp = client.post(
        f"/api/notebooks/{notebook_id}/chat/stream",
        json={"message": "重跑", "conversation_id": conversation_id, "regenerate": True},
        headers=headers,
    )

    assert resp.status_code == 200, resp.text
    rows = deps.repository.messages[conversation_id]
    assert [row["role"] for row in rows] == ["user", "assistant", "user", "assistant"]
    assert rows[1]["content"] == FIXED_ANSWER  # 上一轮回答没被误删
    assert rows[-1]["content"] == "补写的回答。"
    assert deps.repository.write_calls[-1]["replace_last_assistant"] is False


@pytest.mark.asyncio
async def test_cancelled_regenerate_keeps_old_answer(deps):
    """重新生成跑到一半断开：库里的旧回答原样保留，也不多写新回答。"""
    notebook_id = deps.notebook()
    conversation_id = await deps.repository.create_conversation(notebook_id, "会话")
    await deps.repository.write_turn(
        conversation_id=conversation_id,
        notebook_id=notebook_id,
        is_new=False,
        title="会话",
        user_message="第一问",
        answer="旧回答",
        sources=[],
        stages=[],
        selected_tools=[],
    )
    calls_before = list(deps.repository.write_calls)

    prepared = await chat_service.prepare(
        chat_service.ChatTurn(
            user_id="alice",
            notebook_id=notebook_id,
            message="请求体里的这句必须被忽略",
            conversation_id=conversation_id,
            regenerate=True,
        ),
        repository=deps.repository,
        notebooks=deps.notebooks,
    )
    # 提问取的是库里的那一句，末尾回答会被替换
    assert prepared.turn.message == "第一问"
    assert prepared.replace_last_assistant is True
    assert prepared.history == []

    agen = chat_service.stream_events(
        prepared, graph=deps.graph, learner=deps.learner, repository=deps.repository
    )
    first = await agen.__anext__()
    assert first["type"] == "stage"
    await agen.aclose()

    rows = deps.repository.messages[conversation_id]
    assert [row["content"] for row in rows] == ["第一问", "旧回答"]
    assert deps.repository.write_calls == calls_before


# --------------------------------------------------------------------------
# 3. 真实 PostgreSQL：重启后历史仍可读 / 检索按笔记本隔离 / 迁移幂等
# --------------------------------------------------------------------------

def requires_db(test):
    """真实服务用例：打 integration 标记，并在依赖不可达时跳过。"""
    return pytest.mark.integration(
        pytest.mark.skipif(
    not db_available(), reason="需要真实 PostgreSQL（连接不可达时跳过）"
        )(test)
    )


def test_graph_has_no_checkpointer():
    """图必须不带 checkpointer：否则表里的历史会被 add_messages 二次追加。"""
    assert getattr(build_graph(), "checkpointer", None) is None
    assert getattr(default_graph, "checkpointer", None) is None


@requires_db
@pytest.mark.asyncio
async def test_history_survives_restart_with_new_instances(monkeypatch):
    """验收 3：重启进程后（新建图 / 仓储 / 笔记本服务、换连接池），历史照样读得出来。

    走真实 HTTP + 真实 PostgreSQL：消息真的落在 messages 表里，第三轮是**新实例**
    从表里读回前两轮再喂给模型的。
    """
    from httpx import ASGITransport, AsyncClient

    from parsers.ingestion import FileIngestionService
    from services.chat_service import ChatRepository
    from services.notebook_service import NotebookService
    from storage import redis_client as redis_module

    user = unique_user("t_chat_restart")
    llm = FakeLLM()
    ingestion = FakeIngestion()
    stub = StubEmbedding()
    install_agent_deps(monkeypatch, llm, ingestion)
    monkeypatch.setattr(redis_module, "redis_client", FakeRedis())

    async def chat_round(client, notebook_id, message, conversation_id=None):
        payload = {"message": message}
        if conversation_id:
            payload["conversation_id"] = conversation_id
        resp = await client.post(
            f"/api/notebooks/{notebook_id}/chat",
            json=payload,
            headers=headers_for(user),
        )
        assert resp.status_code == 200, resp.text
        return resp.json()

    async with make_db() as db:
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
                conversation_id = first["conversation_id"]
                second = await chat_round(
                    client, notebook_id, "第二问：继续", conversation_id
                )
                assert second["conversation_id"] == conversation_id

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
                        client, notebook_id, "第三问：重启后还记得吗", conversation_id
                    )
                assert third["conversation_id"] == conversation_id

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
            async with make_db() as cleanup_db:
                await cleanup_user(cleanup_db, user)


@requires_db
@pytest.mark.asyncio
async def test_write_turn_orders_messages_and_reuses_conversation_in_real_db():
    """真实 PG 上验证两件事：1 微秒的时间差真的落库；续聊不再建会话。"""
    from services.chat_service import ChatRepository
    from services.notebook_service import NotebookService

    user = unique_user("t_chat_write")
    async with make_db() as db:
        notebooks = NotebookService(session_factory=db)
        notebook = await notebooks.create(user_id=user, title="整轮入库")
        repo = ChatRepository(session_factory=db)
        conversation_id = str(uuid.uuid4())

        async def write(is_new: bool, question: str, answer: str) -> None:
            await repo.write_turn(
                conversation_id=conversation_id,
                notebook_id=notebook["notebook_id"],
                is_new=is_new,
                title="整轮入库",
                user_message=question,
                answer=answer,
                sources=[],
                stages=["组织回答"],
                selected_tools=["knowledge_explainer", "quiz_generator"],
            )

        try:
            await write(True, "第一问", "第一答")
            rows = await repo.load_messages(conversation_id)
            assert [row["role"] for row in rows] == ["user", "assistant"]
            # 1 微秒差必须真的写进 timestamp，否则顺序由随机 UUID 决定
            assert rows[0]["created_at"] < rows[1]["created_at"]
            # 工具列表随消息落库，用户行是 NULL
            assert rows[1]["selected_tools"] == [
                "knowledge_explainer",
                "quiz_generator",
            ]
            assert rows[0]["selected_tools"] is None

            await write(False, "第二问", "第二答")
            rows = await repo.load_messages(conversation_id)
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
async def test_conversation_pin_and_rename_in_real_db():
    """真实 PG 上验证置顶排序与 COALESCE 局部更新（内存替身测不到这段 SQL）。"""
    from services.chat_service import ChatRepository
    from services.notebook_service import NotebookService

    user = unique_user("t_conv_pin")
    async with make_db() as db:
        notebooks = NotebookService(session_factory=db)
        notebook = await notebooks.create(user_id=user, title="置顶")
        repo = ChatRepository(session_factory=db)
        older, newer = str(uuid.uuid4()), str(uuid.uuid4())

        async def write(cid: str, is_new: bool, question: str) -> None:
            await repo.write_turn(
                conversation_id=cid,
                notebook_id=notebook["notebook_id"],
                is_new=is_new,
                title=question,
                user_message=question,
                answer="答",
            )

        try:
            await write(older, True, "旧会话")
            await write(newer, True, "新会话")
            rows = await repo.list_conversations(notebook["notebook_id"])
            assert [row["conversation_id"] for row in rows] == [newer, older]

            updated = await repo.update_conversation(older, is_pinned=True)
            assert updated["conversation_id"] == older
            assert updated["is_pinned"] is True
            assert updated["title"] == "旧会话"  # 没传 title 就保持原值
            assert updated["message_count"] == 2

            rows = await repo.list_conversations(notebook["notebook_id"])
            assert [row["conversation_id"] for row in rows] == [older, newer]
            assert rows[0]["is_pinned"] is True

            # 只改标题，不动置顶状态
            renamed = await repo.update_conversation(older, title="改名后")
            assert renamed["title"] == "改名后"
            assert renamed["is_pinned"] is True
        finally:
            await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_delete_conversation_removes_messages_in_real_db():
    """真实库上删会话：conversations 与它的 messages 都不能留残留行。"""
    from sqlalchemy import text

    from services.chat_service import ChatRepository, delete_conversation
    from services.notebook_service import NotebookService

    user = unique_user("t_conv_delete")
    async with make_db() as db:
        notebooks = NotebookService(session_factory=db)
        notebook = await notebooks.create(user_id=user, title="删除会话")
        repo = ChatRepository(session_factory=db)
        conversation_id = str(uuid.uuid4())
        try:
            await repo.write_turn(
                conversation_id=conversation_id,
                notebook_id=notebook["notebook_id"],
                is_new=True,
                title="要删的会话",
                user_message="问一句",
                answer="答一句",
                selected_tools=[],
            )
            assert len(await repo.load_messages(conversation_id)) == 2

            await delete_conversation(
                notebook["notebook_id"],
                conversation_id,
                user,
                repository=repo,
                notebooks=notebooks,
            )

            assert await repo.get_conversation(conversation_id) is None
            async with db() as session:
                left = (
                    await session.execute(
                        text(
                            "SELECT COUNT(*) FROM messages "
                            "WHERE conversation_id = :cid"
                        ),
                        {"cid": uuid.UUID(conversation_id)},
                    )
                ).scalar_one()
            assert left == 0, "删会话后 messages 里还有残留行"
        finally:
            await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_migration_006_conversation_pin_is_idempotent(monkeypatch):
    """迁移 006 重复执行不报错、不重复加列，且列确实存在。

    迁移脚本内部用的是进程级全局引擎（storage.database.get_session）。测试里必须
    换成 make_db 的 NullPool 工厂：全局引擎的连接池会把连接绑在创建它的 event loop
    上，换一个测试的 loop 再复用就会 "Event loop is closed"，还会污染后面的模块。
    """
    import importlib.util
    import sys
    from pathlib import Path

    from sqlalchemy import text

    backend_root = Path(__file__).resolve().parents[1]
    name = "migration_006_conversation_pin"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(
            name, backend_root / "migrations" / "006_conversation_pin.py"
        )
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    migration = sys.modules[name]

    async with make_db() as db:
        monkeypatch.setattr(migration, "get_session", db)
        await migration.up()  # 先保证列存在（新库上这里是新增）
        assert await migration.up() is False, "第二次执行不该重复加列"

        async with db() as session:
            row = (
                await session.execute(
                    text(
                        "SELECT data_type, is_nullable, column_default "
                        "FROM information_schema.columns "
                        "WHERE table_name = 'conversations' AND column_name = 'is_pinned'"
                    )
                )
            ).mappings().first()
    assert row is not None, "conversations.is_pinned 不存在"
    assert row["data_type"] == "boolean"
    assert row["is_nullable"] == "NO"
    assert "false" in (row["column_default"] or "")


@requires_db
@pytest.mark.asyncio
async def test_write_turn_replaces_trailing_assistant_in_real_db():
    """真实 PG 上验证重新生成那一段 DELETE 子查询：只换末尾回答，提问不动。"""
    from services.chat_service import ChatRepository
    from services.notebook_service import NotebookService

    user = unique_user("t_chat_regen")
    async with make_db() as db:
        notebooks = NotebookService(session_factory=db)
        notebook = await notebooks.create(user_id=user, title="重新生成")
        repo = ChatRepository(session_factory=db)
        conversation_id = str(uuid.uuid4())
        try:
            await repo.write_turn(
                conversation_id=conversation_id,
                notebook_id=notebook["notebook_id"],
                is_new=True,
                title="标题",
                user_message="第一问",
                answer="旧回答",
            )
            await repo.write_turn(
                conversation_id=conversation_id,
                notebook_id=notebook["notebook_id"],
                is_new=False,
                title="标题",
                user_message=None,
                answer="新回答",
                replace_last_assistant=True,
            )

            rows = await repo.load_messages(conversation_id)
            assert [row["role"] for row in rows] == ["user", "assistant"]
            assert [row["content"] for row in rows] == ["第一问", "新回答"]
            assert rows[0]["created_at"] < rows[1]["created_at"]
            # 会话没被新建，标题也没动
            meta = await repo.get_conversation(conversation_id)
            assert meta["title"] == "标题"
            assert len(await repo.list_conversations(notebook["notebook_id"])) == 1
        finally:
            await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_retrieval_only_hits_current_notebook(monkeypatch):
    """验收 4：两个笔记本各一个文件，检索互不串。"""
    from parsers.ingestion import FileIngestionService
    from services.notebook_service import NotebookService
    from storage.models import Chunk, DocumentFile, NotebookFile

    user = unique_user("t_chat_scope")
    async with make_db() as db:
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
            rows_a = await search.search(query="时间片", notebook_id=notebook_a["notebook_id"])
            rows_b = await search.search(query="死锁", notebook_id=notebook_b["notebook_id"])

            assert [row["content"] for row in rows_a] == ["A 独有的内容：时间片轮转"]
            assert [row["content"] for row in rows_b] == ["B 独有的内容：死锁避免"]
            assert [row["doc_title"] for row in rows_a] == ["A 的讲义"]
        finally:
            await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_conversation_checkpoints_table_is_gone_or_empty():
    """验收 5：旧 checkpointer 表不再有写入（迁移 002 后应当已经不存在）。"""
    from sqlalchemy import text

    async with make_db() as db:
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
async def test_migrations_are_rerunnable_after_legacy_tables_are_dropped():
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

    async with make_db() as db:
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


def test_assistant_message_persists_stages(client, redis, deps):
    """「本轮流程」必须随消息落库。

    原先 stages 只在流式过程中存在前端内存里，点开历史会话就从数据库重建消息——
    没有 stages，流程框直接消失（用户实测到「原本有，点一下左侧会话就没了」）。
    """
    notebook_id = deps.notebook()
    deps.ingestion.seed(
        notebook_id,
        [{"doc_title": "操作系统", "chunk_index": 0, "score": 0.9, "content": "时间片轮转"}],
    )

    resp = client.post(
        f"/api/notebooks/{notebook_id}/chat",
        json={"message": "时间片"},
        headers=headers_for("alice"),
    )
    assert resp.status_code == 200, resp.text

    conversation_id = resp.json()["conversation_id"]
    assistant = deps.repository.messages[conversation_id][1]

    assert assistant["role"] == "assistant"
    stages = assistant.get("stages")
    assert stages, f"assistant 消息没有持久化 stages：{assistant}"
    assert all(isinstance(x, str) and x for x in stages), stages
    assert len(stages) == len(set(stages)), f"阶段有重复：{stages}"


def test_user_message_has_no_stages(client, redis, deps):
    """用户提问不经过图，stages 必须为空。"""
    notebook_id = deps.notebook()
    deps.ingestion.seed(notebook_id, [])

    resp = client.post(
        f"/api/notebooks/{notebook_id}/chat",
        json={"message": "随便问问"},
        headers=headers_for("alice"),
    )
    rows = deps.repository.messages[resp.json()["conversation_id"]]

    assert rows[0]["role"] == "user"
    assert not rows[0].get("stages"), f"用户消息不该有 stages：{rows[0]}"


def test_assistant_message_persists_selected_tools(client, redis, deps):
    """本轮选中的工具必须随消息落库，否则历史会话回看时工具列表就丢了。"""
    notebook_id = deps.notebook()
    deps.ingestion.seed(
        notebook_id,
        [{"doc_title": "操作系统", "chunk_index": 0, "score": 0.9, "content": "时间片轮转"}],
    )

    resp = client.post(
        f"/api/notebooks/{notebook_id}/chat",
        json={"message": "时间片"},
        headers=headers_for("alice"),
    )
    assert resp.status_code == 200, resp.text

    conversation_id = resp.json()["conversation_id"]
    rows = deps.repository.messages[conversation_id]
    assert rows[0]["selected_tools"] is None, "用户提问不该带工具列表"
    assert rows[1]["selected_tools"] == ["knowledge_explainer", "quiz_generator"]


def test_history_endpoint_returns_selected_tools(client, redis, deps):
    """读历史消息的接口要带 selected_tools：Pydantic 模型少字段会**静默**丢掉。"""
    notebook_id = deps.notebook()
    deps.ingestion.seed(notebook_id, [])

    resp = client.post(
        f"/api/notebooks/{notebook_id}/chat",
        json={"message": "问一句"},
        headers=headers_for("alice"),
    )
    conversation_id = resp.json()["conversation_id"]

    hist = client.get(
        f"/api/notebooks/{notebook_id}/conversations/{conversation_id}/messages",
        headers=headers_for("alice"),
    )
    assert hist.status_code == 200, hist.text
    messages = hist.json()["messages"]
    assert messages[0]["selected_tools"] is None
    assert messages[1]["selected_tools"] == ["knowledge_explainer", "quiz_generator"]


def test_message_model_and_api_item_declare_selected_tools():
    """列、读取链路、Pydantic 响应模型三处都要有，漏一处就静默丢字段。"""
    from api.chat import MessageItem
    from storage.models import Message

    assert "selected_tools" in Message.__table__.columns
    assert "selected_tools" in MessageItem.model_fields


def test_history_endpoint_returns_stages(client, redis, deps):
    """读历史消息的接口也要带 stages，否则前端仍旧渲染不出流程框。"""
    notebook_id = deps.notebook()
    deps.ingestion.seed(notebook_id, [])

    resp = client.post(
        f"/api/notebooks/{notebook_id}/chat",
        json={"message": "问一句"},
        headers=headers_for("alice"),
    )
    conversation_id = resp.json()["conversation_id"]

    hist = client.get(
        f"/api/notebooks/{notebook_id}/conversations/{conversation_id}/messages",
        headers=headers_for("alice"),
    )
    assert hist.status_code == 200, hist.text
    assistant = [m for m in hist.json()["messages"] if m["role"] == "assistant"][0]
    assert assistant.get("stages"), f"历史接口没返回 stages：{assistant}"


def test_stage_records_carry_real_data(client, redis, deps):
    """阶段记录不能只有节点名，要带上该步拿到的真实数据。

    只存「检索文档」「提取知识点」这类固定词的话，界面上的「本轮流程」等于什么
    都没说；用户也分不清 agent 是查到了东西还是空手而归。
    """
    notebook_id = deps.notebook()
    deps.ingestion.seed(
        notebook_id,
        [
            {"doc_title": "操作系统", "chunk_index": 0, "score": 0.9, "content": "时间片轮转"},
            {"doc_title": "操作系统", "chunk_index": 1, "score": 0.7, "content": "调度算法"},
        ],
    )

    resp = client.post(
        f"/api/notebooks/{notebook_id}/chat",
        json={"message": "时间片"},
        headers=headers_for("alice"),
    )
    rows = deps.repository.messages[resp.json()["conversation_id"]]
    stages = rows[1]["stages"]

    joined = " | ".join(stages)
    # 至少有一处带上了数字（检索到几段 / 几个知识点 / 几个工具）
    assert any(ch.isdigit() for stage in stages for ch in stage), f"阶段记录里没有任何真实数据：{joined}"
    # 并且保留了「标签 · 数据」的格式，前端与历史渲染才一致
    assert any(" · " in stage for stage in stages), f"阶段记录缺少「标签 · 数据」格式：{joined}"

# 文件内既有纯内存用例，也有需要真实库的；后者另带 integration 标记
pytestmark = pytest.mark.unit
