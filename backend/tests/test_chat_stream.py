"""对话 HTTP 契约：SSE 帧（含 seq / last_seq）、两端点同源、引用来源、错误呈现、工具并发。

测试 seam：
- LLM / 检索 / 笔记本归属 / 会话仓储全部换成 tests/chat_test_utils.py 的替身；
- 图用真实 build_graph()（真实节点、真实 LangGraph 装配，且**没有 checkpointer**），
  所以这里测到的就是生产执行路径本身。

真实 PostgreSQL 上的验收（重启后历史仍在、跨笔记本检索隔离、checkpoints 不写入）
见 tests/test_chat_history_db.py。

运行：
    cd backend
    .venv\\Scripts\\python.exe -m pytest tests/test_chat_stream.py -v
"""

import asyncio
import json
import uuid

import pytest
from fastapi.testclient import TestClient

from agent import events
from agent import nodes as nodes_mod
from agent.graph import build_graph
from main import app
from tools import learning_tools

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


class Deps:
    """一次测试用到的全套替身 + 真实图。"""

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


# --------------------------------------------------------------------------
# SSE 帧契约
# --------------------------------------------------------------------------


def test_every_sse_frame_carries_a_dense_seq(client, redis, deps):
    """每帧带 seq：从 1 开始、逐帧 +1，中间不跳号。

    前端只靠这个字段判断「收全了没有」：跳号 = 中间的帧丢了，正面回答就不可信。
    """
    notebook_id = deps.notebook()

    resp = client.post(
        f"/api/notebooks/{notebook_id}/chat/stream",
        json={"message": "讲一下时间片轮转", "learning_path": "C"},
        headers=headers_for("alice"),
    )

    frames = parse_sse(resp.text)
    # 期望值是独立算出来的 1..N，不是拿实现里的计数器再算一遍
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

    # 四种帧都要出现：进度 / 来源 / 增量正文 / 收尾
    assert "stage" in kinds
    assert "sources" in kinds
    assert "token" in kinds
    assert kinds[-1] == "done"

    # stage 覆盖本轮路径上的全部阶段，且都有中文 label
    stages = [frame["stage"] for frame in frames if frame["type"] == "stage"]
    assert stages == [
        "load_context",
        "retrieve",
        "extract_kp",
        "select_tools",
        "execute_tools",
        "compose",
    ]
    for frame in frames:
        if frame["type"] == "stage":
            assert frame["label"], f"阶段缺 label：{frame}"


def test_done_frame_carries_conversation_id(client, redis, deps):
    """done 帧用 conversation_id（旧字段 session_id 已按 ADR-001 改名）。"""
    notebook_id = deps.notebook()

    resp = client.post(
        f"/api/notebooks/{notebook_id}/chat/stream",
        json={"message": "讲一下时间片轮转"},
        headers=headers_for("alice"),
    )

    done = [f for f in parse_sse(resp.text) if f["type"] == "done"]
    assert len(done) == 1
    assert "session_id" not in done[0]
    conversation_id = done[0]["conversation_id"]
    # 会话确实落库了，且属于这个笔记本
    assert deps.repository.conversations[conversation_id]["notebook_id"] == notebook_id
    assert done[0]["knowledge_points"] == ["时间片轮转"]
    assert done[0]["selected_tools"] == ["knowledge_explainer", "quiz_generator"]


def test_done_frame_carries_last_seq(client, redis, deps):
    """done 额外带 last_seq（= 自己的 seq = 本次流的总帧数）。

    只查 seq 有没有跳号查不出「尾部丢帧」：最后一帧丢了，前面的序号照样是稠密的。
    带上总数，前端才能把「收全了」判定完整。
    """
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
    # 末帧总数与客户端实际收到的帧数一致：它不是另一个计数器
    assert done["last_seq"] == len(frames)


def test_streaming_success_records_one_completed_run(client, redis, deps):
    """成功一轮在流收尾后写一条终态 run，帧数与前端看到的 last_seq 是同一口径。

    断言跨两处实现：执行器数帧、传输层编号。两者不一致时前端就会把「收全了」
    判错，所以这里让它们对一个数。
    """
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
    assert run["conversation_id"] == done["conversation_id"]
    assert run["status"] == "completed"
    assert run["attempt_no"] == 1
    assert run["message_id"] is None
    # 帧数口径与 last_seq 一致（含 done 帧本身）
    assert run["frame_count"] == done["last_seq"] == len(frames)
    # 耗时来自真实计时（假 LLM 很快，只要求是非负整数，不做墙钟阈值断言）
    assert isinstance(run["first_token_ms"], int) and run["first_token_ms"] >= 0
    assert isinstance(run["total_ms"], int) and run["total_ms"] >= 0


def test_path_a_and_b_emit_analysis_stages(client, redis, deps):
    notebook_id = deps.notebook()

    for path, expected in (("A", "analyze_a"), ("B", "analyze_b")):
        resp = client.post(
            f"/api/notebooks/{notebook_id}/chat/stream",
            json={"message": "讲一下进程调度", "learning_path": path},
            headers=headers_for("alice"),
        )

        stages = [f["stage"] for f in parse_sse(resp.text) if f["type"] == "stage"]
        assert expected in stages, f"路径 {path} 缺 {expected} 阶段：{stages}"


# --------------------------------------------------------------------------
# 两个端点共用一条执行路径
# --------------------------------------------------------------------------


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


def test_json_endpoint_returns_conversation_id_and_sources(client, redis, deps):
    notebook_id = deps.notebook()
    _seed_sources(deps, notebook_id)

    resp = client.post(
        f"/api/notebooks/{notebook_id}/chat",
        json={"message": "时间片"},
        headers=headers_for("alice"),
    )

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["conversation_id"]
    assert body["response"] == FIXED_ANSWER
    assert [row["doc_title"] for row in body["sources"]] == ["操作系统", "操作系统"]
    # 契约字段逐个对上，前端不多不少刚够渲染（后两个是原文定位要的）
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
    # 页码原样透传（不是 0-based，也不是被截断的字符串）
    assert [row["file_id"] for row in body["sources"]] == ["file-op-sys", "file-op-sys"]
    assert [row["page_number"] for row in body["sources"]] == [3, 5]


def test_chat_request_contract_has_no_user_id_or_document_ids():
    """身份一律取 JWT，检索范围一律取笔记本：请求体里不该再有这两个字段。"""
    import api.chat as chat_module

    fields = chat_module.ChatRequest.model_fields
    assert "user_id" not in fields
    assert "document_ids" not in fields
    assert "session_id" not in fields
    assert {"message", "learning_path", "conversation_id"} <= set(fields)


# --------------------------------------------------------------------------
# 检索范围 = 当前笔记本
# --------------------------------------------------------------------------


def test_sources_do_not_leak_across_notebooks(client, redis, deps):
    """两个笔记本各自的文件互不串：检索入参是 notebook_id，来源只来自本笔记本。"""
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

    # 检索确实带的是本笔记本 id
    assert deps.ingestion.calls[-1]["notebook_id"] == mine


# --------------------------------------------------------------------------
# 错误呈现
# --------------------------------------------------------------------------


class _FailingGraph:
    """图跑到一半就炸：用来验证"流打开之后怎么报错"。"""

    async def astream(self, *args, **kwargs):
        raise RuntimeError("provider 挂了")
        yield  # pragma: no cover - 让它成为异步生成器


class _UpstreamFailingGraph:
    """上游连接失败：异常里带着整段网关报文（key / trace），失败说明不许照抄。"""

    PAYLOAD = '{"error":"invalid api key","trace":"secret-trace"}'

    async def astream(self, *args, **kwargs):
        import httpx

        raise httpx.ConnectError(self.PAYLOAD)
        yield  # pragma: no cover - 让它成为异步生成器


def test_failed_new_question_leaves_a_retryable_failed_answer(
    client, redis, deps, monkeypatch
):
    """新提问失败：库里「提问 + failed 回答」两行同属本轮，运行记录 also failed。

    失败必须写进历史（agent-plan-v1 §1.6 的最关键裁决）：`_regenerate_context` 用
    库里最后一条 user 当提问、`write_turn(replace_last_assistant=True)` 删末尾
    assistant。失败不写的话，用户点重试会把**上一题**再跑一遍，还删掉一条正确回答。
    """
    import api.chat as chat_module

    notebook_id = deps.notebook()
    monkeypatch.setattr(chat_module, "graph", _FailsAfterFirstFrame())

    resp = client.post(
        f"/api/notebooks/{notebook_id}/chat/stream",
        json={"message": "第一问"},
        headers=headers_for("alice"),
    )

    frames = parse_sse(resp.text)
    assert [frame["type"] for frame in frames] == ["stage", "error"]
    # error 帧带 code：前端据此选提示；旧前端忽略新字段也照常工作
    assert frames[-1]["code"] == "internal"
    assert "provider 挂了" in frames[-1]["message"]

    # 失败写库只有一个调用点（执行器），接口层不许再补一次
    assert len(deps.repository.write_calls) == 1
    call = deps.repository.write_calls[0]
    assert call["status"] == "failed"
    assert call["error_code"] == "internal"
    assert call["is_new"] is True

    conversation_id = call["conversation_id"]
    rows = deps.repository.messages[conversation_id]
    assert [row["role"] for row in rows] == ["user", "assistant"]
    assert rows[0]["content"] == "第一问"
    answer = rows[1]
    assert answer["status"] == "failed"
    assert answer["error_code"] == "internal"
    # 正文是失败说明，不是半截回答（这一轮还没吐过 token）
    assert answer["content"].startswith("生成失败：")
    assert len(answer["content"]) <= 200
    assert answer["content"] == call["answer"]

    # 运行记录：一条 failed，error_code 与消息行同一口径
    assert len(deps.repository.runs) == 1
    run = deps.repository.runs[0]
    assert run["conversation_id"] == conversation_id
    assert run["status"] == "failed"
    assert run["error_code"] == answer["error_code"]
    assert run["attempt_no"] == 1
    assert run["step_count"] == 1
    # 失败前发出过 1 帧 stage；error 帧由传输层发，不在执行器的计数里
    assert run["frame_count"] == 1
    # 没有 token 就没有首字可测（None 才是「没测到」，0 是「测到了约等于零」）
    assert run["first_token_ms"] is None
    assert run["total_ms"] is not None

    # 历史接口把 failed 行原样透出：前端据此渲染失败气泡 + 重试按钮
    hist = client.get(
        f"/api/notebooks/{notebook_id}/conversations/{conversation_id}/messages",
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
    """失败说明是 ≤200 字中文文案，不是网关报文的复读机（agent-plan-v1 §5-2）。"""
    import api.chat as chat_module

    notebook_id = deps.notebook()
    monkeypatch.setattr(chat_module, "graph", _UpstreamFailingGraph())

    resp = client.post(
        f"/api/notebooks/{notebook_id}/chat/stream",
        json={"message": "第一问"},
        headers=headers_for("alice"),
    )

    frames = parse_sse(resp.text)
    assert frames[-1]["code"] == "upstream_error"

    conversation_id = deps.repository.write_calls[0]["conversation_id"]
    answer = deps.repository.messages[conversation_id][1]
    assert answer["status"] == "failed"
    assert answer["error_code"] == "upstream_error"
    assert len(answer["content"]) <= 200
    assert "invalid api key" not in answer["content"]
    assert "secret-trace" not in answer["content"]
    assert answer["content"].startswith("生成失败：")


def test_failed_turn_still_reports_the_original_error_when_run_write_fails(
    client, redis, deps, monkeypatch
):
    """运行记录写失败只记日志：用户仍拿到 code 的 error 帧，而不是「数据库写挂了」。

    度量表不能把已经定性的失败改成另一个错误——原始异常必须照旧抛到接口层。
    """
    import api.chat as chat_module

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
    # 消息仍然写进去了：失败写库与运行记录是两个事务
    assert len(deps.repository.write_calls) == 1
    assert deps.repository.write_calls[0]["status"] == "failed"


def test_stream_emits_error_frame_instead_of_dropping_connection(
    client, redis, deps, monkeypatch
):
    import api.chat as chat_module

    notebook_id = deps.notebook()
    monkeypatch.setattr(chat_module, "graph", _FailingGraph())

    resp = client.post(
        f"/api/notebooks/{notebook_id}/chat/stream",
        json={"message": "hi"},
        headers=headers_for("alice"),
    )

    assert resp.status_code == 200  # 流已经打开，不能靠改状态码表达失败
    errors = [f for f in parse_sse(resp.text) if f["type"] == "error"]
    assert errors, "没有 error 帧"
    assert "provider 挂了" in errors[0]["message"]


class _FailsAfterFirstFrame:
    """先发一帧再炸：验证 error 帧接在已发出的帧之后继续编号。"""

    async def astream(self, *args, **kwargs):
        yield "custom", events.stage("retrieve")
        raise RuntimeError("provider 挂了")


def test_error_frame_continues_the_sequence(client, redis, deps, monkeypatch):
    """流中途失败：error 帧也是这一路输出的一帧，seq 接着已发出的帧走。

    没有 done 帧，前端因此判「不完整」；error 帧带序号则保证它不会和已收到的帧
    撞号（撞号会被当成重复帧丢掉，错误文案就看不见了）。
    """
    import api.chat as chat_module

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


def test_json_endpoint_still_reports_500_envelope(client, redis, deps, monkeypatch):
    """一次性 JSON 端点失败：仍是 500 envelope，但失败轮同样留痕（同一条执行路径）。"""
    import api.chat as chat_module

    notebook_id = deps.notebook()
    monkeypatch.setattr(chat_module, "graph", _FailingGraph())

    resp = client.post(
        f"/api/notebooks/{notebook_id}/chat",
        json={"message": "hi"},
        headers=headers_for("alice"),
    )

    assert resp.status_code == 500
    assert resp.json()["code"] == 500
    # 用户看到统一失败说明，不透出上游报文
    assert resp.json()["message"].startswith("生成失败：")
    # 两个端点共用 stream_events：失败写库不该只在 SSE 那条路上发生
    assert len(deps.repository.write_calls) == 1
    assert deps.repository.write_calls[0]["status"] == "failed"


def test_stream_requires_token(client, redis, deps):
    notebook_id = deps.notebook()

    resp = client.post(f"/api/notebooks/{notebook_id}/chat/stream", json={"message": "hi"})

    assert resp.status_code == 401
    assert resp.json()["code"] == 401


def test_stream_rejects_foreign_notebook_before_opening(client, redis, deps):
    """别人的笔记本：流没打开就该拿到 403 envelope，而不是一个 error 帧。"""
    notebook_id = deps.notebook("bob")

    resp = client.post(
        f"/api/notebooks/{notebook_id}/chat/stream",
        json={"message": "hi"},
        headers=headers_for("alice"),
    )

    assert resp.status_code == 403
    assert resp.content.decode().startswith('{"code"')  # 是 envelope，不是 SSE
    assert resp.json()["code"] == 403


def test_stream_rejects_missing_notebook(client, redis, deps):
    resp = client.post(
        f"/api/notebooks/{uuid.uuid4()}/chat/stream",
        json={"message": "hi"},
        headers=headers_for("alice"),
    )

    assert resp.status_code == 404
    assert resp.json()["code"] == 404


def test_conversation_from_another_notebook_is_404(client, redis, deps):
    """用别的笔记本的 conversation_id 续聊：按不存在处理，避免跨笔记本探测。"""
    mine = deps.notebook()
    other = deps.notebook()
    foreign_conversation = asyncio.run(
        deps.repository.create_conversation(other, "别人的会话")
    )

    resp = client.post(
        f"/api/notebooks/{mine}/chat/stream",
        json={"message": "hi", "conversation_id": foreign_conversation},
        headers=headers_for("alice"),
    )

    assert resp.status_code == 404
    assert resp.json()["code"] == 404


# --------------------------------------------------------------------------
# 真流式：帧要分多次发出（ASGI 级）
# --------------------------------------------------------------------------


async def _drive_asgi(path: str, payload: dict, token: str) -> list[dict]:
    """按 ASGI 消息为单位直接驱动 app，拿到每一个 http.response.body 分块。

    TestClient 会把响应体全收完再给，看得到"内容对不对"，看不到"是不是边生成边
    发出"。这里自己喂 receive/send，中间件栈与 SSE 编码都是真的。
    """
    body = json.dumps(payload).encode()
    request_sent = False

    async def receive():
        nonlocal request_sent
        if not request_sent:
            request_sent = True
            return {"type": "http.request", "body": body, "more_body": False}
        await asyncio.sleep(3600)  # 客户端仍在线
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
    """帧必须分多次发出：首块带最早的阶段，末块带收尾帧。

    如果哪一层把响应缓冲起来，body 会攒成一整块——前端就会"等半天，然后一次
    全吐出来"，流式白做。
    """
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
    assert "load_context" in chunks[0], f"首块不是最早的事件：{chunks[0]}"
    assert '"type":"done"' in chunks[-1], f"末块不是收尾帧：{chunks[-1]}"


# --------------------------------------------------------------------------
# 工具并发：用区间重叠判并发，不用挂钟阈值
# --------------------------------------------------------------------------


class _RecordingTool:
    """假工具：记录进入/退出时刻，模拟工具内部的同步 LLM 调用。"""

    def __init__(self, name: str, spans: dict[str, tuple[float, float]], sleep: float):
        self.name = name
        self._spans = spans
        self._sleep = sleep

    def invoke(self, args):
        import time

        enter = time.perf_counter()
        time.sleep(self._sleep)
        exit_ = time.perf_counter()
        self._spans[self.name] = (enter, exit_)
        return f"{self.name} 的输出"


def _tool_state(tool_names: list[str]) -> dict:
    return {
        "user_id": "alice",
        "notebook_id": str(uuid.uuid4()),
        "conversation_id": str(uuid.uuid4()),
        "learning_path": "C",
        "messages": [],
        "retrieved_context": [{"content": "时间片轮转"}],
        "knowledge_points": ["时间片轮转", "进程调度"],
        "understanding_gaps": [],
        "exam_points": [],
        "selected_tools": tool_names,
        "tool_results": [],
        "user_preference": {},
        "final_response": "",
        "retry_count": 0,
    }


def test_execute_tools_runs_concurrently(monkeypatch):
    """3 个工具的执行区间必须有两段重叠。

    只判重叠、不判总耗时：挂钟阈值在 CI 上会被调度抖动打脸，而"两个工具同时在跑"
    这件事本身才是并发的定义。
    """
    spans: dict[str, tuple[float, float]] = {}
    names = ["knowledge_explainer", "quiz_generator", "analogy_generator"]
    for name in names:
        monkeypatch.setattr(learning_tools, name, _RecordingTool(name, spans, sleep=0.2))

    result = asyncio.run(nodes_mod.execute_tools(_tool_state(names)))

    assert [r["tool"] for r in result["tool_results"]] == names, "结果顺序变了"
    assert len(spans) == 3

    ordered = sorted(spans.values())
    overlaps = [
        (a, b)
        for i, a in enumerate(ordered)
        for b in ordered[i + 1:]
        if b[0] < a[1]  # b 在 a 退出前进入 → 区间重叠
    ]
    assert overlaps, f"3 个工具没有同时在跑，实际区间：{ordered}"


def test_execute_tools_keeps_going_when_one_tool_fails(monkeypatch):
    class _Broken:
        name = "quiz_generator"

        def invoke(self, args):
            raise RuntimeError("出题失败")

    monkeypatch.setattr(learning_tools, "quiz_generator", _Broken())
    monkeypatch.setattr(
        learning_tools, "knowledge_explainer", _RecordingTool("knowledge_explainer", {}, 0.0)
    )

    result = asyncio.run(
        nodes_mod.execute_tools(_tool_state(["quiz_generator", "knowledge_explainer"]))
    )

    assert [r["tool"] for r in result["tool_results"]] == ["knowledge_explainer"]


def test_execute_tools_advances_retry_counter():
    """工具全挂时 retry_count 要推进，否则图会在 select_tools 上空转。"""
    state = _tool_state([])

    result = asyncio.run(nodes_mod.execute_tools(state))

    assert result["retry_count"] == state["retry_count"] + 1
    assert result["tool_results"] == []


# 只依赖内存替身 / 纯函数，不连 PostgreSQL、Redis 或外部 LLM
pytestmark = pytest.mark.unit
