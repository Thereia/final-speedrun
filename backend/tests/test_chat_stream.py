"""对话链路服务化 + SSE 流式 + 引用来源 + 工具并发。

测试 seam：
- LLM：ChatClient + httpx.MockTransport，按请求体分派（JSON 抽取 / 流式生成 /
  工具调用），断言的都是"节点真的发出了什么请求、用户真的收到了什么文本"。
- 图：用真实的 build_graph()（真实节点、真实 LangGraph 装配），只替换外部依赖
  （LLM、文档检索、偏好读库），因此测到的是生产执行路径本身。
- Redis：内存假客户端，与 test_integration 同款。

运行：
    cd backend
    .venv\\Scripts\\python.exe -m pytest tests/test_chat_stream.py -v
"""

import asyncio
import json
import os
import sys
import time
from pathlib import Path

import httpx
import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
os.chdir(BACKEND_ROOT)
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

if not (BACKEND_ROOT / ".env").exists():
    os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://test:test@localhost:5432/test")
    os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")
    os.environ.setdefault("ZHIPU_API_KEY", "test-key")
    os.environ.setdefault("SECRET_KEY", "test-secret")

from fastapi.testclient import TestClient

import api.chat as chat_module
from agent import nodes as nodes_mod
from agent.graph import build_graph
from auth.jwt import create_access_token
from cache.keys import SESSION_UID_KEY
from llm.chat import ChatClient
from main import app
from tools import learning_tools

# 假 LLM 的固定答案：SSE 与 JSON 两个端点必须拼出同一句话
ANSWER_PIECES = ["时间片是", "调度器分给", "进程的 CPU 时间单位。"]
FIXED_ANSWER = "".join(ANSWER_PIECES)
TOOL_OUTPUT = "工具输出：时间片轮转讲解"


# --------------------------------------------------------------------------
# 假 Redis / 假依赖
# --------------------------------------------------------------------------


class _FakeRedis:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    async def get(self, key: str):
        return self.values.get(key)

    async def setex(self, key: str, ttl: int, value) -> bool:
        self.values[key] = value if isinstance(value, str) else str(value)
        return True

    async def exists(self, key: str) -> int:
        return 1 if key in self.values else 0

    async def incr(self, key: str) -> int:
        return 1

    async def expire(self, key: str, ttl: int) -> bool:
        return True


class _FakeLearner:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    async def learn(self, user_id: str, user_message: str, session_id=None) -> None:
        self.calls.append(
            {"user_id": user_id, "user_message": user_message, "session_id": session_id}
        )


class _FakeIngestion:
    """带 document_id 的检索结果，document_ids 过滤语义与真实 SQL 一致。"""

    #: 断言的锚点：(enter_ts, exit_ts) 由并发用例写入
    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.rows = [
            {
                "document_id": "doc-compiler",
                "doc_title": "编译原理",
                "chunk_index": 0,
                "score": 0.91,
                "content": "FIRST 集用于构造预测分析表",
                "page_number": 1,
                "category": "课件",
            },
            {
                "document_id": "doc-os",
                "doc_title": "操作系统",
                "chunk_index": 2,
                "score": 0.53,
                "content": "时间片轮转让每个进程轮流使用 CPU",
                "page_number": 3,
                "category": "课件",
            },
        ]

    async def search(self, query, user_id, limit=5, document_ids=None):
        self.calls.append(
            {
                "query": query,
                "user_id": user_id,
                "limit": limit,
                "document_ids": document_ids,
            }
        )
        if document_ids:
            return [r for r in self.rows if r["document_id"] in document_ids]
        return list(self.rows)


class _FakePreferenceManager:
    async def get_effective_config(self, user_id: str) -> dict:
        return {
            "output_format": "一两行背景引入+公式+适用场景",
            "depth": "detailed",
            "example_quality_threshold": 0.6,
            "preferred_tools": [],
        }


# --------------------------------------------------------------------------
# 假 LLM：按请求体分派
# --------------------------------------------------------------------------


def _completion(content: str) -> dict:
    return {
        "id": "chatcmpl-test",
        "object": "chat.completion",
        "created": 0,
        "model": "test-model",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
    }


def _sse_body(pieces: list[str]) -> bytes:
    """拼一段真实的流式响应体，末尾故意带一个 choices 为空的 usage 分片。

    真实端点就会这样收尾，谁没跳过空 choices 就会在这里 IndexError。
    """
    frames: list[dict] = [
        {
            "id": "c1",
            "object": "chat.completion.chunk",
            "created": 0,
            "model": "test-model",
            "choices": [
                {"index": 0, "delta": {"role": "assistant", "content": ""}, "finish_reason": None}
            ],
        }
    ]
    frames += [
        {
            "id": "c1",
            "object": "chat.completion.chunk",
            "created": 0,
            "model": "test-model",
            "choices": [{"index": 0, "delta": {"content": piece}, "finish_reason": None}],
        }
        for piece in pieces
    ]
    frames += [
        # usage-only 分片：choices 是空数组
        {
            "id": "c1",
            "object": "chat.completion.chunk",
            "created": 0,
            "model": "test-model",
            "choices": [],
            "usage": {"prompt_tokens": 10, "completion_tokens": 4, "total_tokens": 14},
        },
        {
            "id": "c1",
            "object": "chat.completion.chunk",
            "created": 0,
            "model": "test-model",
            "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
        },
    ]
    body = "".join(f"data: {json.dumps(f, ensure_ascii=False)}\n\n" for f in frames)
    return (body + "data: [DONE]\n\n").encode()


class FakeLLM:
    """按请求体分派假 LLM，并记录每一次出网请求。"""

    def __init__(self) -> None:
        self.requests: list[dict] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        self.requests.append(payload)
        prompt = payload["messages"][-1]["content"]

        if payload.get("response_format"):
            if "提取知识点" in prompt:
                body = {"knowledge_points": ["时间片轮转"]}
            elif "选择最合适的工具" in prompt:
                body = {"selected_tools": ["knowledge_explainer", "quiz_generator"]}
            else:
                body = {}
            return httpx.Response(200, json=_completion(json.dumps(body, ensure_ascii=False)))

        if payload.get("stream"):
            return httpx.Response(
                200, content=_sse_body(ANSWER_PIECES), headers={"content-type": "text/event-stream"}
            )

        return httpx.Response(200, json=_completion(TOOL_OUTPUT))

    def client(self) -> ChatClient:
        return ChatClient(
            base_url="https://provider.invalid/v1",
            api_key="test-key",
            model="test-model",
            http_client=httpx.Client(transport=httpx.MockTransport(self.handler)),
        )


# --------------------------------------------------------------------------
# fixtures
# --------------------------------------------------------------------------


@pytest.fixture
def redis(monkeypatch) -> _FakeRedis:
    from storage import redis_client as redis_module

    fake = _FakeRedis()
    monkeypatch.setattr(redis_module, "redis_client", fake)
    return fake


@pytest.fixture
def graph(monkeypatch):
    """真实图 + 假外部依赖。"""
    llm = FakeLLM()
    client = llm.client()
    monkeypatch.setattr(nodes_mod, "_llm", client)
    monkeypatch.setattr(learning_tools, "_llm", client)

    ingestion = _FakeIngestion()
    monkeypatch.setattr(nodes_mod, "_ingestion", ingestion)
    monkeypatch.setattr(nodes_mod, "_pref_manager", _FakePreferenceManager())

    built = build_graph()
    monkeypatch.setattr(chat_module, "graph", built)
    return built


@pytest.fixture
def learner(monkeypatch) -> _FakeLearner:
    fake = _FakeLearner()
    monkeypatch.setattr(chat_module, "learner", fake)
    return fake


@pytest.fixture
def client() -> TestClient:
    return TestClient(app)


def _headers(username: str = "alice") -> dict[str, str]:
    token, _ = create_access_token(username)
    return {"Authorization": f"Bearer {token}"}


def _frames(body: str) -> list[dict]:
    """逐行解析 SSE：非空行必须是 `data: ` 开头的合法 JSON。"""
    parsed: list[dict] = []
    for line in body.splitlines():
        if not line.strip():
            continue
        assert line.startswith("data: "), f"不是 data: 帧：{line!r}"
        parsed.append(json.loads(line[len("data: "):]))
    return parsed


def _kinds(frames: list[dict]) -> list[str]:
    return [f.get("type") for f in frames]


async def _drive_asgi(payload: dict, token: str) -> list[dict]:
    """以 ASGI 消息为单位直接驱动 app，拿到每一个 http.response.body 分块。

    TestClient 会把响应体全收完再给，看得到"内容对不对"，看不到"是不是边生成边
    发出"。这里按 ASGI 协议自己喂 receive/send，中间件栈、SSE 编码都是真的。
    客户端保持连接（receive 不返回 disconnect），否则中间件会当成断连并取消响应。
    """
    body = json.dumps(payload).encode()
    request_sent = False

    async def receive():
        nonlocal request_sent
        if not request_sent:
            request_sent = True
            return {"type": "http.request", "body": body, "more_body": False}
        await asyncio.sleep(3600)  # 客户端仍在线
        return {"type": "http.disconnect"}  # pragma: no cover - 收尾时不会走到

    messages: list[dict] = []

    async def send(message):
        messages.append(message)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/api/chat/stream",
        "raw_path": b"/api/chat/stream",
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


def test_sse_frames_leave_the_app_incrementally(client, redis, graph, learner):
    """帧必须分多次发出：首块只带前几个阶段，末块才带正文和收尾。

    如果哪一层把响应缓冲起来，body 会攒成一整块——前端就会"等半天，然后一次
    全吐出来"，流式白做。
    """
    token, _ = create_access_token("alice")

    messages = asyncio.run(_drive_asgi({"message": "时间片"}, token))

    start = [m for m in messages if m["type"] == "http.response.start"]
    assert start and start[0]["status"] == 200
    assert dict(start[0]["headers"])[b"content-type"].startswith(b"text/event-stream")

    bodies = [m.get("body", b"") for m in messages if m["type"] == "http.response.body"]
    chunks = [chunk.decode() for chunk in bodies if chunk]

    assert len(chunks) >= 3, f"响应体被攒成了一块：{chunks}"
    assert "load_context" in chunks[0], f"首块不是最早的事件：{chunks[0]}"
    assert '"type":"done"' in chunks[-1], f"末块不是收尾帧：{chunks[-1]}"


# --------------------------------------------------------------------------
# SSE 端点：帧契约
# --------------------------------------------------------------------------


def test_stream_endpoint_returns_event_stream_frames(client, redis, graph, learner):
    resp = client.post(
        "/api/chat/stream",
        json={"message": "讲一下时间片轮转", "learning_path": "C"},
        headers=_headers("alice"),
    )

    assert resp.status_code == 200, resp.text
    assert resp.headers["content-type"].startswith("text/event-stream")

    frames = _frames(resp.text)
    kinds = _kinds(frames)

    # 四种帧都要出现：进度 / 来源 / 增量正文 / 收尾
    assert "stage" in kinds
    assert "sources" in kinds
    assert "token" in kinds
    assert kinds[-1] == "done"

    # 帧里的 stage 覆盖本轮路径上的全部阶段，且都有中文 label
    stages = [f["stage"] for f in frames if f["type"] == "stage"]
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


def test_stream_path_a_and_b_emit_analysis_stages(client, redis, graph, learner):
    """路径 A / B 的专项分析阶段也要有事件，否则前端进度条卡在提取知识点。"""
    for path, expected in (("A", "analyze_a"), ("B", "analyze_b")):
        resp = client.post(
            "/api/chat/stream",
            json={"message": "讲一下进程调度", "learning_path": path},
            headers=_headers("alice"),
        )

        stages = [f["stage"] for f in _frames(resp.text) if f["type"] == "stage"]
        assert expected in stages, f"路径 {path} 缺 {expected} 阶段：{stages}"


def test_done_frame_carries_session_and_analysis(client, redis, graph, learner):
    resp = client.post(
        "/api/chat/stream",
        json={"message": "讲一下时间片轮转"},
        headers=_headers("alice"),
    )

    done = [f for f in _frames(resp.text) if f["type"] == "done"]
    assert len(done) == 1
    assert done[0]["session_id"]
    assert done[0]["knowledge_points"] == ["时间片轮转"]
    assert done[0]["selected_tools"] == ["knowledge_explainer", "quiz_generator"]


# --------------------------------------------------------------------------
# 两个端点共用一条执行路径：同一请求体 → 同一答案文本
# --------------------------------------------------------------------------


def test_stream_and_json_endpoints_produce_the_same_answer(client, redis, graph, learner):
    payload = {"message": "讲一下时间片轮转", "learning_path": "C"}

    json_resp = client.post("/api/chat/", json=payload, headers=_headers("alice"))
    stream_resp = client.post("/api/chat/stream", json=payload, headers=_headers("alice"))

    assert json_resp.status_code == 200, json_resp.text
    assert stream_resp.status_code == 200, stream_resp.text

    streamed_text = "".join(
        f["text"] for f in _frames(stream_resp.text) if f["type"] == "token"
    )

    assert json_resp.json()["response"] == FIXED_ANSWER
    assert streamed_text == FIXED_ANSWER
    assert json_resp.json()["response"] == streamed_text


def test_json_endpoint_keeps_original_contract(client, redis, graph, learner):
    resp = client.post(
        "/api/chat/", json={"message": "讲一下时间片轮转"}, headers=_headers("alice")
    )

    assert resp.status_code == 200, resp.text
    body = resp.json()
    # 四个原有字段一个不少、口径不变
    assert set(["session_id", "response", "knowledge_points", "selected_tools"]) <= set(body)
    assert body["knowledge_points"] == ["时间片轮转"]
    assert body["selected_tools"] == ["knowledge_explainer", "quiz_generator"]
    # sources 是新增字段，不改变旧字段语义
    assert isinstance(body["sources"], list)


# --------------------------------------------------------------------------
# 引用来源
# --------------------------------------------------------------------------


def test_sources_cover_full_retrieval_when_no_document_selected(client, redis, graph, learner):
    resp = client.post(
        "/api/chat/stream", json={"message": "时间片"}, headers=_headers("alice")
    )

    sources = [f for f in _frames(resp.text) if f["type"] == "sources"]
    assert len(sources) == 1
    rows = sources[0]["sources"]
    assert [row["doc_title"] for row in rows] == ["编译原理", "操作系统"]
    # 契约字段逐个对上，前端不多不少刚够渲染
    assert set(rows[0]) == {"doc_title", "chunk_index", "score", "content"}
    assert rows[1]["chunk_index"] == 2
    assert rows[1]["score"] == pytest.approx(0.53)


def test_sources_only_include_selected_documents(client, redis, graph, learner):
    resp = client.post(
        "/api/chat/stream",
        json={"message": "时间片", "document_ids": ["doc-os"]},
        headers=_headers("alice"),
    )

    rows = [f for f in _frames(resp.text) if f["type"] == "sources"][0]["sources"]
    assert [row["doc_title"] for row in rows] == ["操作系统"]

    # 过滤是检索那一跳做的，不是事后裁剪：检索入参必须带着选中文档
    assert nodes_mod._ingestion.calls[-1]["document_ids"] == ["doc-os"]


def test_json_endpoint_also_returns_sources(client, redis, graph, learner):
    resp = client.post(
        "/api/chat/",
        json={"message": "时间片", "document_ids": ["doc-compiler"]},
        headers=_headers("alice"),
    )

    assert [row["doc_title"] for row in resp.json()["sources"]] == ["编译原理"]


# --------------------------------------------------------------------------
# 错误呈现：SSE 用 error 帧，JSON 保持原有 envelope
# --------------------------------------------------------------------------


class _FailingGraph:
    """图跑到一半就炸：用来验证"流打开之后怎么报错"。"""

    async def astream(self, *args, **kwargs):
        raise RuntimeError("provider 挂了")
        yield  # pragma: no cover - 让它成为异步生成器


def test_stream_emits_error_frame_instead_of_dropping_connection(
    client, redis, graph, learner, monkeypatch
):
    monkeypatch.setattr(chat_module, "graph", _FailingGraph())

    resp = client.post(
        "/api/chat/stream", json={"message": "hi"}, headers=_headers("alice")
    )

    assert resp.status_code == 200  # 流已经打开，不能靠改状态码表达失败
    frames = _frames(resp.text)
    errors = [f for f in frames if f["type"] == "error"]
    assert errors, f"没有 error 帧：{frames}"
    assert "provider 挂了" in errors[0]["message"]


def test_stream_rejects_foreign_session_before_opening(client, redis, graph, learner):
    redis.values[SESSION_UID_KEY.format(session_id="s-bob")] = "bob"

    resp = client.post(
        "/api/chat/stream",
        json={"message": "hi", "session_id": "s-bob"},
        headers=_headers("alice"),
    )

    assert resp.status_code == 403
    assert resp.json()["code"] == 403


def test_stream_requires_token(client, redis, graph, learner):
    resp = client.post("/api/chat/stream", json={"message": "hi"})

    assert resp.status_code == 401
    assert resp.json()["code"] == 401


def test_json_endpoint_still_reports_500_envelope(client, redis, graph, learner, monkeypatch):
    monkeypatch.setattr(chat_module, "graph", _FailingGraph())

    resp = client.post("/api/chat/", json={"message": "hi"}, headers=_headers("alice"))

    assert resp.status_code == 500
    assert resp.json()["code"] == 500
    assert "对话失败" in resp.json()["message"]


# --------------------------------------------------------------------------
# 工具并发：用区间重叠判并发，不用挂钟阈值
# --------------------------------------------------------------------------


class _RecordingTool:
    """假工具：记录进入/退出时刻，模拟工具内部的同步 LLM 调用。"""

    def __init__(self, name: str, spans: dict[str, tuple[float, float]], sleep: float):
        self.name = name
        self._spans = spans
        self._sleep = sleep

    def invoke(self, args):  # LangChain @tool 的调用入口
        enter = time.perf_counter()
        time.sleep(self._sleep)
        exit_ = time.perf_counter()
        self._spans[self.name] = (enter, exit_)
        return f"{self.name} 的输出"


def _tool_state(tool_names: list[str]) -> dict:
    return {
        "user_id": "alice",
        "session_id": "sess-tools",
        "learning_path": "C",
        "document_ids": None,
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
        monkeypatch.setattr(
            learning_tools, name, _RecordingTool(name, spans, sleep=0.2)
        )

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
    """并发跑工具时，一个工具抛错不能带走另外两个的结果。"""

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
