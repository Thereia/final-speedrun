
import asyncio
import json
import uuid

import pytest
from fastapi.testclient import TestClient

from modules.chat.agent import events
from modules.chat.agent import nodes as nodes_mod
from modules.chat.agent.graph import build_graph
from main import app

from chat_test_utils import (
    FIXED_ANSWER,
    FakeIngestion,
    FakeLLM,
    FakeNotebookService,
    FakeRedis,
    InMemoryChatRepository,
    headers_for,
    install_agent_deps,
    install_api_deps,
    parse_sse,
)


class Deps:

    def __init__(self, monkeypatch):
        self.llm = FakeLLM()
        self.ingestion = FakeIngestion()
        self.notebooks = FakeNotebookService()
        self.repository = InMemoryChatRepository()
        install_agent_deps(monkeypatch, self.llm, self.ingestion)
        self.graph = build_graph()
        self.preferences, self.scheduler = install_api_deps(
            monkeypatch,
            graph=self.graph,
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


def _seed_sources(deps: Deps, notebook_id: str) -> None:
    deps.ingestion.seed(
        notebook_id,
        [
            {
                "doc_title": "操作系统",
                "chunk_index": 0,
                "score": 0.91,
                "content": "时间片轮转让每个进程轮流使用 CPU",
                "file_id": "file-op-sys",
                "page_number": 3,
            },
            {
                "doc_title": "操作系统",
                "chunk_index": 2,
                "score": 0.53,
                "content": "进程调度的目标是公平与吞吐",
                "file_id": "file-op-sys",
                "page_number": 5,
            },
        ],
    )




def test_every_sse_frame_carries_a_dense_seq(client, redis, deps):
    notebook_id = deps.notebook()

    resp = client.post(
        f"/api/notebooks/{notebook_id}/chat/stream",
        json={"message": "讲一下时间片轮转", "learning_path": "C"},
        headers=headers_for("alice"),
    )

    frames = parse_sse(resp.text)
    assert [frame["seq"] for frame in frames] == list(range(1, len(frames) + 1))


def test_stream_endpoint_returns_event_stream_frames(client, redis, deps):
    notebook_id = deps.notebook()

    resp = client.post(
        f"/api/notebooks/{notebook_id}/chat/stream",
        json={"message": "讲一下时间片轮转", "learning_path": "C"},
        headers=headers_for("alice"),
    )

    assert resp.status_code == 200, resp.text
    assert resp.headers["content-type"].startswith("text/event-stream")

    frames = parse_sse(resp.text)
    kinds = [frame["type"] for frame in frames]

    assert "stage" in kinds
    assert "sources" in kinds
    assert "token" in kinds
    assert kinds[-1] == "done"

    stages = [frame["stage"] for frame in frames if frame["type"] == "stage"]
    assert stages == ["retrieve", "compose"]
    for frame in frames:
        if frame["type"] == "stage":
            assert frame["label"], f"阶段缺 label：{frame}"


def test_done_frame_carries_notebook_id(client, redis, deps):
    notebook_id = deps.notebook()

    resp = client.post(
        f"/api/notebooks/{notebook_id}/chat/stream",
        json={"message": "讲一下时间片轮转"},
        headers=headers_for("alice"),
    )

    done = [f for f in parse_sse(resp.text) if f["type"] == "done"]
    assert len(done) == 1
    assert "session_id" not in done[0]
    assert "conversation_id" not in done[0]
    assert done[0]["notebook_id"] == notebook_id
    assert [row["role"] for row in deps.repository.rows(notebook_id)] == [
        "user",
        "assistant",
    ]
    assert done[0]["knowledge_points"] == []
    assert done[0]["selected_tools"] == []


def test_done_frame_carries_last_seq(client, redis, deps):
    notebook_id = deps.notebook()

    resp = client.post(
        f"/api/notebooks/{notebook_id}/chat/stream",
        json={"message": "讲一下时间片轮转"},
        headers=headers_for("alice"),
    )

    frames = parse_sse(resp.text)
    done = frames[-1]
    assert done["type"] == "done"
    assert done["last_seq"] == done["seq"]
    assert done["last_seq"] == len(frames)


def test_streaming_success_records_one_completed_run(client, redis, deps):
    notebook_id = deps.notebook()

    resp = client.post(
        f"/api/notebooks/{notebook_id}/chat/stream",
        json={"message": "讲一下时间片轮转"},
        headers=headers_for("alice"),
    )

    frames = parse_sse(resp.text)
    done = frames[-1]
    assert done["type"] == "done"

    runs = deps.repository.runs
    assert len(runs) == 1, f"成功一轮应当只写一条 run：{runs}"
    run = runs[0]
    assert run["notebook_id"] == done["notebook_id"]
    assert run["status"] == "completed"
    assert run["attempt_no"] == 1
    assert run["message_id"] is None
    assert run["frame_count"] == done["last_seq"] == len(frames)
    assert isinstance(run["first_token_ms"], int) and run["first_token_ms"] >= 0
    assert isinstance(run["total_ms"], int) and run["total_ms"] >= 0




def test_stream_and_json_endpoints_produce_the_same_answer(client, redis, deps):
    notebook_id = deps.notebook()
    payload = {"message": "讲一下时间片轮转", "learning_path": "C"}

    json_resp = client.post(
        f"/api/notebooks/{notebook_id}/chat",
        json=payload,
        headers=headers_for("alice"),
    )
    stream_resp = client.post(
        f"/api/notebooks/{notebook_id}/chat/stream",
        json=payload,
        headers=headers_for("alice"),
    )

    assert json_resp.status_code == 200, json_resp.text
    assert stream_resp.status_code == 200, stream_resp.text

    streamed_text = "".join(
        f["text"] for f in parse_sse(stream_resp.text) if f["type"] == "token"
    )

    assert json_resp.json()["response"] == FIXED_ANSWER
    assert streamed_text == FIXED_ANSWER
    assert json_resp.json()["response"] == streamed_text


def test_json_endpoint_returns_notebook_id_and_sources(client, redis, deps):
    notebook_id = deps.notebook()
    _seed_sources(deps, notebook_id)

    resp = client.post(
        f"/api/notebooks/{notebook_id}/chat",
        json={"message": "时间片"},
        headers=headers_for("alice"),
    )

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["notebook_id"]
    assert "conversation_id" not in body
    assert body["response"] == FIXED_ANSWER
    assert [row["doc_title"] for row in body["sources"]] == ["操作系统", "操作系统"]
    assert set(body["sources"][0]) == {
        "doc_title",
        "chunk_index",
        "score",
        "content",
        "file_id",
        "page_number",
    }
    assert body["sources"][1]["chunk_index"] == 2
    assert body["sources"][1]["score"] == pytest.approx(0.53)
    assert [row["file_id"] for row in body["sources"]] == ["file-op-sys", "file-op-sys"]
    assert [row["page_number"] for row in body["sources"]] == [3, 5]


def test_chat_request_contract_has_no_user_id_or_document_ids():
    import modules.chat.api as chat_module

    fields = chat_module.ChatRequest.model_fields
    assert "user_id" not in fields
    assert "document_ids" not in fields
    assert "session_id" not in fields
    assert "conversation_id" not in fields
    assert {"message", "learning_path"} <= set(fields)




def test_sources_do_not_leak_across_notebooks(client, redis, deps):
    mine = deps.notebook()
    other = deps.notebook()
    _seed_sources(deps, mine)
    deps.ingestion.seed(
        other,
        [
            {
                "doc_title": "别的东西",
                "chunk_index": 0,
                "score": 0.9,
                "content": "不该出现在我的回答里",
            }
        ],
    )

    resp = client.post(
        f"/api/notebooks/{mine}/chat/stream",
        json={"message": "时间片"},
        headers=headers_for("alice"),
    )

    rows = [f for f in parse_sse(resp.text) if f["type"] == "sources"][0]["sources"]
    assert {row["doc_title"] for row in rows} == {"操作系统"}
    assert all("不该出现" not in row["content"] for row in rows)

    assert deps.ingestion.calls[-1]["notebook_id"] == mine




class _FailingGraph:

    async def astream(self, *args, **kwargs):
        raise RuntimeError("provider 挂了")
        yield  # pragma: no cover - 让它成为异步生成器


class _UpstreamFailingGraph:

    PAYLOAD = '{"error":"invalid api key","trace":"secret-trace"}'

    async def astream(self, *args, **kwargs):
        import httpx

        raise httpx.ConnectError(self.PAYLOAD)
        yield  # pragma: no cover - 让它成为异步生成器


def test_failed_new_question_leaves_a_retryable_failed_answer(
    client, redis, deps, monkeypatch
):
    import modules.chat.api as chat_module

    notebook_id = deps.notebook()
    monkeypatch.setattr(chat_module, "graph", _FailsAfterFirstFrame())

    resp = client.post(
        f"/api/notebooks/{notebook_id}/chat/stream",
        json={"message": "第一问"},
        headers=headers_for("alice"),
    )

    frames = parse_sse(resp.text)
    assert [frame["type"] for frame in frames] == ["stage", "error"]
    assert frames[-1]["code"] == "internal"
    assert "provider 挂了" in frames[-1]["message"]

    assert len(deps.repository.write_calls) == 1
    call = deps.repository.write_calls[0]
    assert call["status"] == "failed"
    assert call["error_code"] == "internal"
    assert call["notebook_id"] == notebook_id

    rows = deps.repository.rows(notebook_id)
    assert [row["role"] for row in rows] == ["user", "assistant"]
    assert rows[0]["content"] == "第一问"
    answer = rows[1]
    assert answer["status"] == "failed"
    assert answer["error_code"] == "internal"
    assert answer["content"].startswith("生成失败：")
    assert len(answer["content"]) <= 200
    assert answer["content"] == call["answer"]

    assert len(deps.repository.runs) == 1
    run = deps.repository.runs[0]
    assert run["notebook_id"] == notebook_id
    assert run["status"] == "failed"
    assert run["error_code"] == answer["error_code"]
    assert run["attempt_no"] == 1
    assert run["step_count"] == 1
    assert run["frame_count"] == 1
    assert run["first_token_ms"] is None
    assert run["total_ms"] is not None

    hist = client.get(
        f"/api/notebooks/{notebook_id}/messages",
        headers=headers_for("alice"),
    )
    assert hist.status_code == 200, hist.text
    messages = hist.json()["messages"]
    assert [(m["role"], m["status"]) for m in messages] == [
        ("user", "ok"),
        ("assistant", "failed"),
    ]
    assert messages[1]["error_code"] == "internal"
    assert messages[1]["content"] == answer["content"]


def test_failed_answer_text_hides_the_upstream_payload(client, redis, deps, monkeypatch):
    import modules.chat.api as chat_module

    notebook_id = deps.notebook()
    monkeypatch.setattr(chat_module, "graph", _UpstreamFailingGraph())

    resp = client.post(
        f"/api/notebooks/{notebook_id}/chat/stream",
        json={"message": "第一问"},
        headers=headers_for("alice"),
    )

    frames = parse_sse(resp.text)
    assert frames[-1]["code"] == "upstream_error"

    answer = deps.repository.rows(notebook_id)[1]
    assert answer["status"] == "failed"
    assert answer["error_code"] == "upstream_error"
    assert len(answer["content"]) <= 200
    assert "invalid api key" not in answer["content"]
    assert "secret-trace" not in answer["content"]
    assert answer["content"].startswith("生成失败：")


def test_failed_turn_still_reports_the_original_error_when_run_write_fails(
    client, redis, deps, monkeypatch
):
    import modules.chat.api as chat_module

    async def exploding_write_run(**kwargs):
        raise RuntimeError("generation_runs 写挂了")

    monkeypatch.setattr(deps.repository, "write_run", exploding_write_run)
    notebook_id = deps.notebook()
    monkeypatch.setattr(chat_module, "graph", _FailsAfterFirstFrame())

    resp = client.post(
        f"/api/notebooks/{notebook_id}/chat/stream",
        json={"message": "第一问"},
        headers=headers_for("alice"),
    )

    frames = parse_sse(resp.text)
    assert [frame["type"] for frame in frames] == ["stage", "error"]
    assert frames[-1]["code"] == "internal"
    assert "generation_runs 写挂了" not in frames[-1]["message"]
    assert len(deps.repository.write_calls) == 1
    assert deps.repository.write_calls[0]["status"] == "failed"


def test_stream_emits_error_frame_instead_of_dropping_connection(
    client, redis, deps, monkeypatch
):
    import modules.chat.api as chat_module

    notebook_id = deps.notebook()
    monkeypatch.setattr(chat_module, "graph", _FailingGraph())

    resp = client.post(
        f"/api/notebooks/{notebook_id}/chat/stream",
        json={"message": "hi"},
        headers=headers_for("alice"),
    )

    assert resp.status_code == 200
    errors = [f for f in parse_sse(resp.text) if f["type"] == "error"]
    assert errors, "没有 error 帧"
    assert "provider 挂了" in errors[0]["message"]


class _FailsAfterFirstFrame:

    async def astream(self, *args, **kwargs):
        yield "custom", events.stage("retrieve")
        raise RuntimeError("provider 挂了")


def test_error_frame_continues_the_sequence(client, redis, deps, monkeypatch):
    import modules.chat.api as chat_module

    notebook_id = deps.notebook()
    monkeypatch.setattr(chat_module, "graph", _FailsAfterFirstFrame())

    resp = client.post(
        f"/api/notebooks/{notebook_id}/chat/stream",
        json={"message": "hi"},
        headers=headers_for("alice"),
    )

    frames = parse_sse(resp.text)
    assert [frame["type"] for frame in frames] == ["stage", "error"]
    assert [frame["seq"] for frame in frames] == [1, 2]


def test_json_endpoint_renders_upstream_failure_as_503_without_the_payload(
    client, redis, deps, monkeypatch
):
    import modules.chat.api as chat_module
    from exceptions import UpstreamError

    class _UpstreamErrorGraph:
        PAYLOAD = '{"error":"invalid api key","trace":"secret-trace"}'

        async def astream(self, *args, **kwargs):
            raise UpstreamError(f"chat_stream 调用失败（已尝试 3 次）：{self.PAYLOAD}")
            yield  # pragma: no cover - 让它成为异步生成器

    notebook_id = deps.notebook()
    monkeypatch.setattr(chat_module, "graph", _UpstreamErrorGraph())

    resp = client.post(
        f"/api/notebooks/{notebook_id}/chat",
        json={"message": "hi"},
        headers=headers_for("alice"),
    )

    assert resp.status_code == 503
    assert resp.json()["code"] == 503
    body = resp.json()["message"]
    assert body == "生成失败：上游服务返回错误，请稍后重试"
    assert "invalid api key" not in body
    assert "secret-trace" not in body


def test_json_endpoint_still_reports_500_envelope(client, redis, deps, monkeypatch):
    import modules.chat.api as chat_module

    notebook_id = deps.notebook()
    monkeypatch.setattr(chat_module, "graph", _FailingGraph())

    resp = client.post(
        f"/api/notebooks/{notebook_id}/chat",
        json={"message": "hi"},
        headers=headers_for("alice"),
    )

    assert resp.status_code == 500
    assert resp.json()["code"] == 500
    assert resp.json()["message"].startswith("生成失败：")
    assert len(deps.repository.write_calls) == 1
    assert deps.repository.write_calls[0]["status"] == "failed"


def test_stream_requires_token(client, redis, deps):
    notebook_id = deps.notebook()

    resp = client.post(f"/api/notebooks/{notebook_id}/chat/stream", json={"message": "hi"})

    assert resp.status_code == 401
    assert resp.json()["code"] == 401


def test_stream_rejects_foreign_notebook_before_opening(client, redis, deps):
    notebook_id = deps.notebook("bob")

    resp = client.post(
        f"/api/notebooks/{notebook_id}/chat/stream",
        json={"message": "hi"},
        headers=headers_for("alice"),
    )

    assert resp.status_code == 404
    assert resp.content.decode().startswith('{"code"')
    assert resp.json()["code"] == 404


def test_stream_rejects_missing_notebook(client, redis, deps):
    resp = client.post(
        f"/api/notebooks/{uuid.uuid4()}/chat/stream",
        json={"message": "hi"},
        headers=headers_for("alice"),
    )

    assert resp.status_code == 404
    assert resp.json()["code"] == 404


def test_foreign_notebook_chat_is_404_not_403(client, redis, deps):
    other = deps.notebook("bob")

    for path in (
        f"/api/notebooks/{other}/chat",
        f"/api/notebooks/{other}/chat/stream",
    ):
        resp = client.post(path, json={"message": "hi"}, headers=headers_for("alice"))
        assert resp.status_code == 404, (path, resp.text)
        assert resp.json()["code"] == 404




async def _drive_asgi(path: str, payload: dict, token: str) -> list[dict]:
    body = json.dumps(payload).encode()
    request_sent = False

    async def receive():
        nonlocal request_sent
        if not request_sent:
            request_sent = True
            return {"type": "http.request", "body": body, "more_body": False}
        await asyncio.sleep(3600)
        return {"type": "http.disconnect"}  # pragma: no cover - 收尾时走不到

    messages: list[dict] = []

    async def send(message):
        messages.append(message)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [
            (b"host", b"testserver"),
            (b"content-type", b"application/json"),
            (b"content-length", str(len(body)).encode()),
            (b"authorization", f"Bearer {token}".encode()),
        ],
        "client": ("127.0.0.1", 12345),
        "server": ("testserver", 80),
    }

    await app(scope, receive, send)
    return messages


def test_sse_frames_leave_the_app_incrementally(client, redis, deps):
    notebook_id = deps.notebook()
    token = headers_for("alice")["Authorization"].removeprefix("Bearer ")

    messages = asyncio.run(
        _drive_asgi(
            f"/api/notebooks/{notebook_id}/chat/stream", {"message": "时间片"}, token
        )
    )

    start = [m for m in messages if m["type"] == "http.response.start"]
    assert start and start[0]["status"] == 200
    assert dict(start[0]["headers"])[b"content-type"].startswith(b"text/event-stream")

    bodies = [m.get("body", b"") for m in messages if m["type"] == "http.response.body"]
    chunks = [chunk.decode() for chunk in bodies if chunk]

    assert len(chunks) >= 3, f"响应体被攒成了一块：{chunks}"
    assert "retrieve" in chunks[0], f"首块不是最早的事件：{chunks[0]}"
    assert '"type":"done"' in chunks[-1], f"末块不是收尾帧：{chunks[-1]}"


pytestmark = pytest.mark.unit
