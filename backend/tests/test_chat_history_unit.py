
import asyncio
from datetime import datetime

import pytest

from modules.chat.agent.graph import build_graph, graph as default_graph
from chat_history_fixtures import (
    ExplodingGraph,
    RecordingGraph,
    chat_once,
    deps,
)
from chat_test_utils import FIXED_ANSWER, headers_for, parse_sse
from modules.chat import service as chat_service


async def _drain_background() -> None:
    from modules.chat.agent.runner import drain_background_writes

    await drain_background_writes()


pytestmark = pytest.mark.unit




def test_second_round_sees_previous_user_and_assistant(api_client, deps):
    notebook_id = deps.notebook()
    first_question = "第一问：时间片轮转是什么？"
    second_question = "第二问：那它和优先级调度怎么选？"

    first = api_client.post(
        f"/api/notebooks/{notebook_id}/chat",
        json={"message": first_question},
        headers=headers_for("alice"),
    )
    assert first.status_code == 200, first.text
    assert first.json()["notebook_id"] == notebook_id

    second = api_client.post(
        f"/api/notebooks/{notebook_id}/chat",
        json={"message": second_question},
        headers=headers_for("alice"),
    )
    assert second.status_code == 200, second.text
    assert second.json()["notebook_id"] == notebook_id

    compose_request = deps.llm.compose_requests()[-1]
    messages = compose_request["messages"]

    assert [m["role"] for m in messages] == ["user", "assistant", "user"]
    assert first_question in messages[0]["content"]
    assert messages[1]["content"] == FIXED_ANSWER
    assert second_question in messages[2]["content"]


def test_messages_are_persisted_with_role_and_sources(api_client, deps):
    notebook_id = deps.notebook()
    deps.ingestion.seed(
        notebook_id,
        [
            {
                "number": 1,
                "doc_title": "操作系统",
                "chunk_index": 0,
                "score": 0.9,
                "content": "时间片轮转",
                "file_id": "file-op-sys",
                "page_number": 3,
            }
        ],
    )

    resp = api_client.post(
        f"/api/notebooks/{notebook_id}/chat",
        json={"message": "时间片"},
        headers=headers_for("alice"),
    )
    assert resp.status_code == 200, resp.text
    rows = deps.repository.rows(notebook_id)

    assert [(row["role"], row["content"]) for row in rows] == [
        ("user", "时间片"),
        ("assistant", FIXED_ANSWER),
    ]
    assert rows[1]["sources"] == [
        {
            "number": 1,
            "doc_title": "操作系统",
            "chunk_index": 0,
            "score": 0.9,
            "content": "时间片轮转",
            "file_id": "file-op-sys",
            "page_number": 3,
        }
    ]
    assert rows[0]["sources"] is None
    assert deps.repository.last_message_at[notebook_id] >= rows[1]["created_at"]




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
    history = [
        {"role": "user", "content": "长" * 20_000},
        {"role": "assistant", "content": "也长" * 10_000},
        {"role": "user", "content": "还是长" * 10_000},
        {"role": "assistant", "content": "继续长" * 10_000},
    ]

    selected = chat_service.select_recent(history, max_tokens=100, min_messages=4)

    assert selected == history


def test_request_uses_truncated_history(api_client, deps, monkeypatch):
    notebook_id = deps.notebook()
    recorder = RecordingGraph()
    import modules.chat.api as chat_module

    deps.repository.seed_history(
        notebook_id,
        [
            ("user" if index % 2 == 0 else "assistant", f"第{index}条" * 900)
            for index in range(10)
        ],
    )

    monkeypatch.setattr(chat_module, "graph", recorder)
    resp = api_client.post(
        f"/api/notebooks/{notebook_id}/chat",
        json={"message": "最新一问"},
        headers=headers_for("alice"),
    )

    assert resp.status_code == 200, resp.text
    state_messages = recorder.states[0]["messages"]
    assert len(state_messages) == 5
    assert state_messages[0].content.startswith("第6条")
    assert state_messages[-1].content == "最新一问"


def test_estimate_tokens_counts_cjk_and_ascii_differently():
    assert chat_service.estimate_tokens("中文五个字") == 5 + chat_service.MESSAGE_TOKEN_OVERHEAD
    assert chat_service.estimate_tokens("abcdefgh") == 2 + chat_service.MESSAGE_TOKEN_OVERHEAD
    assert chat_service.estimate_tokens("") == 0




def test_notebook_messages_include_sources(api_client, deps):
    notebook_id = deps.notebook()
    deps.ingestion.seed(
        notebook_id,
        [{"doc_title": "操作系统", "chunk_index": 0, "score": 0.9, "content": "时间片轮转"}],
    )
    headers = headers_for("alice")

    api_client.post(
        f"/api/notebooks/{notebook_id}/chat", json={"message": "时间片"}, headers=headers
    )

    resp = api_client.get(
        f"/api/notebooks/{notebook_id}/messages",
        headers=headers,
    )

    assert resp.status_code == 200, resp.text
    messages = resp.json()["messages"]
    assert [row["role"] for row in messages] == ["user", "assistant"]
    assert messages[0]["content"] == "时间片"
    assert messages[0]["sources"] is None
    assert messages[1]["content"] == FIXED_ANSWER
    assert messages[1]["sources"][0]["doc_title"] == "操作系统"


def test_messages_of_foreign_notebook_are_404(api_client, deps):
    other = deps.notebook("bob")

    resp = api_client.get(
        f"/api/notebooks/{other}/messages", headers=headers_for("alice")
    )

    assert resp.status_code == 404
    assert resp.json()["code"] == 404




def test_turn_is_written_only_after_stream_ends(api_client, deps):
    notebook_id = deps.notebook()

    resp = api_client.post(
        f"/api/notebooks/{notebook_id}/chat/stream",
        json={"message": "第一问"},
        headers=headers_for("alice"),
    )
    assert resp.status_code == 200, resp.text

    done = [frame for frame in parse_sse(resp.text) if frame["type"] == "done"]
    assert len(done) == 1
    assert done[0]["notebook_id"] == notebook_id
    assert "conversation_id" not in done[0]

    rows = deps.repository.rows(notebook_id)
    assert [row["role"] for row in rows] == ["user", "assistant"]
    assert rows[0]["content"] == "第一问"
    assert rows[1]["content"] == FIXED_ANSWER
    assert rows[0]["created_at"] < rows[1]["created_at"]
    assert "is_new" not in deps.repository.write_calls[0]
    assert "title" not in deps.repository.write_calls[0]


@pytest.mark.asyncio
async def test_prepare_loads_history_from_the_notebook(deps):
    """prepare 只做两件事：判归属 + 读本笔记本历史（没有第二层 id 要定位）。"""
    notebook_id = deps.notebook()
    deps.repository.seed_history(
        notebook_id, [("user", "上一问"), ("assistant", "上一答")]
    )

    prepared = await chat_service.prepare(
        chat_service.ChatTurn(
            user_id="alice",
            notebook_id=notebook_id,
            message="追问",
        ),
        repository=deps.repository,
        notebooks=deps.notebooks,
        preferences=deps.preferences,
    )

    assert prepared.notebook_id == notebook_id
    assert [row["content"] for row in prepared.history] == ["上一问", "上一答"]


def test_graph_failure_writes_a_failed_turn_instead_of_nothing(api_client, deps, monkeypatch):
    import modules.chat.api as chat_module

    notebook_id = deps.notebook()
    monkeypatch.setattr(chat_module, "graph", ExplodingGraph())

    resp = api_client.post(
        f"/api/notebooks/{notebook_id}/chat/stream",
        json={"message": "第一问"},
        headers=headers_for("alice"),
    )

    assert resp.status_code == 200
    assert [frame["type"] for frame in parse_sse(resp.text)][-1] == "error"

    assert len(deps.repository.write_calls) == 1
    call = deps.repository.write_calls[0]
    assert call["notebook_id"] == notebook_id
    assert call["status"] == "failed"
    rows = deps.repository.rows(notebook_id)
    assert [row["role"] for row in rows] == ["user", "assistant"]
    assert rows[1]["status"] == "failed"
    assert rows[1]["content"].startswith("生成失败：")
    assert [run["status"] for run in deps.repository.runs] == ["failed"]


@pytest.mark.asyncio
async def test_closing_stream_early_writes_interrupted(deps):
    """消费方提前 aclose：本轮留下「已中断」记录，而不是整轮消失。

    这是 ADR-002 对旧「取消零残留」的取代：提问与半截回答都保留，状态是
    interrupted，用户可以重试。
    """
    notebook_id = deps.notebook()
    prepared = await chat_service.prepare(
        chat_service.ChatTurn(user_id="alice", notebook_id=notebook_id, message="第一问"),
        repository=deps.repository,
        notebooks=deps.notebooks,
        preferences=deps.preferences,
    )
    agen = chat_service.stream_events(
        prepared,
        graph=deps.graph,
        repository=deps.repository,
        scheduler=deps.scheduler,
    )

    first = await agen.__anext__()
    assert first["type"] == "stage"
    await agen.aclose()
    await _drain_background()

    rows = deps.repository.rows(prepared.notebook_id)
    assert [row["role"] for row in rows] == ["user", "assistant"]
    assert rows[1]["status"] == "interrupted"
    assert rows[1]["error_code"] == "cancelled"
    assert [run["status"] for run in deps.repository.runs] == ["interrupted"]


@pytest.mark.asyncio
async def test_breaking_out_of_stream_writes_interrupted(deps):
    """看到一部分 token 就 break（用户中途取消）：半截正文随记录保留。"""
    notebook_id = deps.notebook()
    prepared = await chat_service.prepare(
        chat_service.ChatTurn(user_id="alice", notebook_id=notebook_id, message="第一问"),
        repository=deps.repository,
        notebooks=deps.notebooks,
        preferences=deps.preferences,
    )
    agen = chat_service.stream_events(
        prepared,
        graph=deps.graph,
        repository=deps.repository,
        scheduler=deps.scheduler,
    )
    seen = []
    try:
        async for event in agen:
            if event["type"] == "token":
                seen.append(event["text"])
                break
    finally:
        await agen.aclose()
    await _drain_background()

    rows = deps.repository.rows(prepared.notebook_id)
    assert rows[1]["status"] == "interrupted"
    assert rows[1]["content"] == "".join(seen)
    assert [run["status"] for run in deps.repository.runs] == ["interrupted"]


def test_second_round_appends_two_messages_in_place(api_client, deps):
    notebook_id = deps.notebook()
    headers = headers_for("alice")

    api_client.post(
        f"/api/notebooks/{notebook_id}/chat",
        json={"message": "第一问"},
        headers=headers,
    )
    second = api_client.post(
        f"/api/notebooks/{notebook_id}/chat",
        json={"message": "第二问"},
        headers=headers,
    )
    assert second.status_code == 200, second.text

    rows = deps.repository.rows(notebook_id)
    assert [row["role"] for row in rows] == ["user", "assistant", "user", "assistant"]
    assert [call["notebook_id"] for call in deps.repository.write_calls] == [
        notebook_id,
        notebook_id,
    ]






def test_regenerate_replaces_last_answer_without_duplicating_question(api_client, deps):
    notebook_id = deps.notebook()
    headers = headers_for("alice")
    chat_once(api_client, notebook_id, "第一问")

    deps.llm.answer_pieces = ["重新生成的回答。"]
    resp = api_client.post(
        f"/api/notebooks/{notebook_id}/chat/stream",
        json={
            "message": "请求体里的这句必须被忽略",
            "regenerate": True,
        },
        headers=headers,
    )

    assert resp.status_code == 200, resp.text
    frames = parse_sse(resp.text)
    done = [frame for frame in frames if frame["type"] == "done"]
    assert len(done) == 1
    assert done[0]["notebook_id"] == notebook_id
    assert "conversation_id" not in done[0]

    rows = deps.repository.rows(notebook_id)
    assert [row["role"] for row in rows] == ["user", "assistant"]
    assert [row["content"] for row in rows] == ["第一问", "重新生成的回答。"]
    assert deps.repository.write_calls[-1]["replace_last_assistant"] is True
    assert deps.repository.write_calls[-1]["user_message"] is None


def test_regenerate_prompt_excludes_previous_answer(api_client, deps):
    notebook_id = deps.notebook()
    headers = headers_for("alice")
    chat_once(api_client, notebook_id, "第一问")

    deps.llm.answer_pieces = ["第二轮的旧回答。"]
    api_client.post(
        f"/api/notebooks/{notebook_id}/chat",
        json={"message": "第二问"},
        headers=headers,
    )

    deps.llm.answer_pieces = ["第二问的新回答。"]
    api_client.post(
        f"/api/notebooks/{notebook_id}/chat/stream",
        json={
            "message": "忽略我",
            "regenerate": True,
        },
        headers=headers,
    )

    request = deps.llm.compose_requests()[-1]
    messages = request["messages"]
    assert [message["role"] for message in messages] == ["user", "assistant", "user"]
    joined = " ".join(message["content"] for message in messages)
    assert "第二轮的旧回答。" not in joined
    assert "忽略我" not in joined
    assert sum("第二问" in message["content"] for message in messages) == 1

    rows = deps.repository.rows(notebook_id)
    assert [row["role"] for row in rows] == ["user", "assistant", "user", "assistant"]
    assert [row["content"] for row in rows] == [
        "第一问",
        FIXED_ANSWER,
        "第二问",
        "第二问的新回答。",
    ]


def test_regenerate_without_question_is_422(api_client, deps):
    notebook_id = deps.notebook()

    resp = api_client.post(
        f"/api/notebooks/{notebook_id}/chat/stream",
        json={"message": "随便", "regenerate": True},
        headers=headers_for("alice"),
    )

    assert resp.status_code == 422, resp.text
    assert resp.json()["code"] == 422


def test_regenerate_requires_ownership(api_client, deps):
    alice = headers_for("alice")

    bob_notebook = deps.notebook("bob")
    chat_once(api_client, bob_notebook, "bob 的提问", user="bob")
    cross_account = api_client.post(
        f"/api/notebooks/{bob_notebook}/chat/stream",
        json={"message": "重跑", "regenerate": True},
        headers=alice,
    )
    assert cross_account.status_code == 404
    assert cross_account.json()["code"] == 404


def test_regenerate_without_trailing_answer_appends_one(api_client, deps):
    notebook_id = deps.notebook()
    headers = headers_for("alice")
    chat_once(api_client, notebook_id, "第一问")

    deps.repository.rows(notebook_id).append(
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
    resp = api_client.post(
        f"/api/notebooks/{notebook_id}/chat/stream",
        json={"message": "重跑", "regenerate": True},
        headers=headers,
    )

    assert resp.status_code == 200, resp.text
    rows = deps.repository.rows(notebook_id)
    assert [row["role"] for row in rows] == ["user", "assistant", "user", "assistant"]
    assert rows[1]["content"] == FIXED_ANSWER
    assert rows[-1]["content"] == "补写的回答。"
    assert deps.repository.write_calls[-1]["replace_last_assistant"] is False


def test_failed_regenerate_keeps_the_old_answer_and_only_writes_run(
    api_client, deps, monkeypatch
):
    import modules.chat.api as chat_module

    notebook_id = deps.notebook()
    chat_once(api_client, notebook_id, "第一问")

    rows_before = [dict(row) for row in deps.repository.rows(notebook_id)]
    calls_before = list(deps.repository.write_calls)
    runs_before = len(deps.repository.runs)
    assert [row["status"] for row in rows_before] == ["ok", "ok"]

    monkeypatch.setattr(chat_module, "graph", ExplodingGraph())
    resp = api_client.post(
        f"/api/notebooks/{notebook_id}/chat/stream",
        json={
            "message": "请求体里的这句必须被忽略",
            "regenerate": True,
        },
        headers=headers_for("alice"),
    )

    assert resp.status_code == 200
    frames = parse_sse(resp.text)
    assert [frame["type"] for frame in frames] == ["error"]
    assert frames[0]["code"] == "internal"

    assert deps.repository.rows(notebook_id) == rows_before
    assert deps.repository.write_calls == calls_before
    assert len(deps.repository.runs) == runs_before + 1
    run = deps.repository.runs[-1]
    assert run["notebook_id"] == notebook_id
    assert run["status"] == "failed"
    assert run["error_code"] == "internal"
    assert run["attempt_no"] == 1
    assert run["step_count"] == 1


def test_retry_after_failure_replaces_the_failed_answer_in_place(
    api_client, deps, monkeypatch
):
    import modules.chat.api as chat_module

    notebook_id = deps.notebook()

    monkeypatch.setattr(chat_module, "graph", ExplodingGraph())
    failed = api_client.post(
        f"/api/notebooks/{notebook_id}/chat/stream",
        json={"message": "第一问"},
        headers=headers_for("alice"),
    )
    assert failed.status_code == 200
    assert [row["status"] for row in deps.repository.rows(notebook_id)] == [
        "ok",
        "failed",
    ]

    monkeypatch.setattr(chat_module, "graph", deps.graph)
    retry = api_client.post(
        f"/api/notebooks/{notebook_id}/chat/stream",
        json={
            "message": "请求体里的这句必须被忽略",
            "regenerate": True,
        },
        headers=headers_for("alice"),
    )
    assert retry.status_code == 200
    assert [frame["type"] for frame in parse_sse(retry.text)][-1] == "done"

    rows = deps.repository.rows(notebook_id)
    assert [row["role"] for row in rows] == ["user", "assistant"], "重试新增了提问行"
    assert rows[0]["content"] == "第一问"
    assert rows[1]["status"] == "ok"
    assert rows[1]["content"] == FIXED_ANSWER
    assert deps.repository.write_calls[-1]["replace_last_assistant"] is True
    assert deps.repository.write_calls[-1]["user_message"] is None


@pytest.mark.asyncio
async def test_cancelled_regenerate_keeps_old_answer(deps):
    """重新生成跑到一半断开：库里的旧回答原样保留，也不多写新回答。"""
    notebook_id = deps.notebook()
    await deps.repository.write_turn(
        notebook_id=notebook_id,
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
            regenerate=True,
        ),
        repository=deps.repository,
        notebooks=deps.notebooks,
        preferences=deps.preferences,
    )
    assert prepared.turn.message == "第一问"
    assert prepared.replace_last_assistant is True
    assert prepared.history == []

    agen = chat_service.stream_events(
        prepared,
        graph=deps.graph,
        repository=deps.repository,
        scheduler=deps.scheduler,
    )
    first = await agen.__anext__()
    assert first["type"] == "stage"
    await agen.aclose()
    await _drain_background()

    rows = deps.repository.rows(notebook_id)
    assert [row["content"] for row in rows] == ["第一问", "旧回答"]
    assert deps.repository.write_calls == calls_before




def test_graph_has_no_checkpointer():
    assert getattr(build_graph(), "checkpointer", None) is None
    assert getattr(default_graph, "checkpointer", None) is None




def test_assistant_message_persists_stages(api_client, deps):
    notebook_id = deps.notebook()
    deps.ingestion.seed(
        notebook_id,
        [{"doc_title": "操作系统", "chunk_index": 0, "score": 0.9, "content": "时间片轮转"}],
    )

    resp = api_client.post(
        f"/api/notebooks/{notebook_id}/chat",
        json={"message": "时间片"},
        headers=headers_for("alice"),
    )
    assert resp.status_code == 200, resp.text


    assistant = deps.repository.rows(notebook_id)[1]

    assert assistant["role"] == "assistant"
    stages = assistant.get("stages")
    assert stages, f"assistant 消息没有持久化 stages：{assistant}"
    assert all(isinstance(x, str) and x for x in stages), stages
    assert len(stages) == len(set(stages)), f"阶段有重复：{stages}"


def test_user_message_has_no_stages(api_client, deps):
    notebook_id = deps.notebook()
    deps.ingestion.seed(notebook_id, [])

    resp = api_client.post(
        f"/api/notebooks/{notebook_id}/chat",
        json={"message": "随便问问"},
        headers=headers_for("alice"),
    )
    rows = deps.repository.rows(notebook_id)

    assert rows[0]["role"] == "user"
    assert not rows[0].get("stages"), f"用户消息不该有 stages：{rows[0]}"


def test_assistant_message_persists_selected_tools(api_client, deps):
    notebook_id = deps.notebook()
    deps.ingestion.seed(
        notebook_id,
        [{"doc_title": "操作系统", "chunk_index": 0, "score": 0.9, "content": "时间片轮转"}],
    )

    resp = api_client.post(
        f"/api/notebooks/{notebook_id}/chat",
        json={"message": "时间片"},
        headers=headers_for("alice"),
    )
    assert resp.status_code == 200, resp.text


    rows = deps.repository.rows(notebook_id)
    assert rows[0]["selected_tools"] is None, "用户提问不该带工具列表"
    assert rows[1]["selected_tools"] == []


def test_history_endpoint_returns_selected_tools(api_client, deps):
    notebook_id = deps.notebook()
    deps.ingestion.seed(notebook_id, [])

    resp = api_client.post(
        f"/api/notebooks/{notebook_id}/chat",
        json={"message": "问一句"},
        headers=headers_for("alice"),
    )
    

    hist = api_client.get(
        f"/api/notebooks/{notebook_id}/messages",
        headers=headers_for("alice"),
    )
    assert hist.status_code == 200, hist.text
    messages = hist.json()["messages"]
    assert messages[0]["selected_tools"] is None
    assert messages[1]["selected_tools"] == []


def test_message_model_and_api_item_declare_selected_tools():
    from modules.chat.api import MessageItem
    from storage.models import Message

    assert "selected_tools" in Message.__table__.columns
    assert "selected_tools" in MessageItem.model_fields


def test_history_endpoint_returns_stages(api_client, deps):
    notebook_id = deps.notebook()
    deps.ingestion.seed(notebook_id, [])

    resp = api_client.post(
        f"/api/notebooks/{notebook_id}/chat",
        json={"message": "问一句"},
        headers=headers_for("alice"),
    )
    

    hist = api_client.get(
        f"/api/notebooks/{notebook_id}/messages",
        headers=headers_for("alice"),
    )
    assert hist.status_code == 200, hist.text
    assistant = [m for m in hist.json()["messages"] if m["role"] == "assistant"][0]
    assert assistant.get("stages"), f"历史接口没返回 stages：{assistant}"


def test_stage_records_carry_real_data(api_client, deps):
    notebook_id = deps.notebook()
    deps.ingestion.seed(
        notebook_id,
        [
            {"doc_title": "操作系统", "chunk_index": 0, "score": 0.9, "content": "时间片轮转"},
            {"doc_title": "操作系统", "chunk_index": 1, "score": 0.7, "content": "调度算法"},
        ],
    )

    resp = api_client.post(
        f"/api/notebooks/{notebook_id}/chat",
        json={"message": "时间片"},
        headers=headers_for("alice"),
    )
    rows = deps.repository.rows(notebook_id)
    stages = rows[1]["stages"]

    joined = " | ".join(stages)
    assert any(ch.isdigit() for stage in stages for ch in stage), f"阶段记录里没有任何真实数据：{joined}"
    assert any(" · " in stage for stage in stages), f"阶段记录缺少「标签 · 数据」格式：{joined}"



def test_chat_injects_frozen_preference_snapshot(api_client, deps):
    deps.preferences.snapshot = "- 先给结论"
    notebook_id = deps.notebook()

    resp = api_client.post(
        f"/api/notebooks/{notebook_id}/chat",
        json={"message": "讲一下 FIRST 集"},
        headers=headers_for("alice"),
    )

    assert resp.status_code == 200, resp.text
    assert deps.preferences.loads == ["alice"], "一轮应只读一次偏好"
    compose = deps.llm.compose_requests()[-1]
    assert compose["messages"][0]["role"] == "system"
    assert "- 先给结论" in compose["messages"][0]["content"]


def test_preference_load_failure_does_not_break_chat(api_client, deps):
    class _BrokenStore:
        async def load(self, user_id):
            raise RuntimeError("preference db down")

    import modules.chat.api as chat_module

    chat_module.preferences = _BrokenStore()
    notebook_id = deps.notebook()

    resp = api_client.post(
        f"/api/notebooks/{notebook_id}/chat",
        json={"message": "讲一下 FIRST 集"},
        headers=headers_for("alice"),
    )

    assert resp.status_code == 200, resp.text
    compose = deps.llm.compose_requests()[-1]
    assert all(m["role"] != "system" for m in compose["messages"])


def test_successful_turn_notifies_review_scheduler(api_client, deps):
    notebook_id = deps.notebook()

    resp = api_client.post(
        f"/api/notebooks/{notebook_id}/chat",
        json={"message": "讲一下 FIRST 集"},
        headers=headers_for("alice"),
    )

    assert resp.status_code == 200, resp.text
    assert deps.scheduler.turns == [("alice", notebook_id)]


def test_failed_turn_does_not_notify_review_scheduler(api_client, deps, monkeypatch):
    import modules.chat.api as chat_module

    notebook_id = deps.notebook()
    monkeypatch.setattr(chat_module, "graph", ExplodingGraph())

    api_client.post(
        f"/api/notebooks/{notebook_id}/chat/stream",
        json={"message": "讲一下 FIRST 集"},
        headers=headers_for("alice"),
    )

    assert deps.scheduler.turns == []
