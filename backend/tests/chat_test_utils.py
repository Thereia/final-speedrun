"""对话链路测试的共用夹具（文件名不带 test_，不会被收集）。

对话用例现在的依赖比之前多了一环：会话与消息要落库。为了让"帧契约、多轮上下文、
token 预算"这些不依赖真实数据库的断言跑得又快又稳，这里提供内存版仓储、内存版
笔记本归属校验和按请求体分派的假 LLM；真实 PostgreSQL 的验收（重启后历史仍在、
跨笔记本检索隔离）见 tests/test_chat_history_db.py。

用法：
    from chat_test_utils import FakeLLM, InMemoryChatRepository, FakeNotebookService, ...
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta

import httpx

# FakeRedis / headers_for 的唯一实现在 conftest.py（进程级引导也在那里，导入它就
# 完成了 chdir + sys.path + 默认环境变量）。这里只做 re-export，所以
# `from chat_test_utils import headers_for` 这类老导入照旧可用。
from conftest import FakeRedis, headers_for  # noqa: F401
from domain import MESSAGE_STATUS_OK

# 假 LLM 的固定答案：JSON 端点与 SSE 端点必须拼出同一句话
ANSWER_PIECES = ["时间片是", "调度器分给", "进程的 CPU 时间单位。"]
FIXED_ANSWER = "".join(ANSWER_PIECES)
TOOL_OUTPUT = "工具输出：时间片轮转讲解"


# --------------------------------------------------------------------------
# 假 LLM
# --------------------------------------------------------------------------


def completion(content: str) -> dict:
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


def sse_body(pieces: list[str]) -> bytes:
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
    """按请求体分派假 LLM，并记录每一次出网请求（断言多轮上下文用）。"""

    def __init__(self, answer_pieces: list[str] | None = None) -> None:
        self.requests: list[dict] = []
        self.answer_pieces = list(ANSWER_PIECES if answer_pieces is None else answer_pieces)

    # -- 请求分派 --------------------------------------------------------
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
            return httpx.Response(200, json=completion(json.dumps(body, ensure_ascii=False)))

        if payload.get("stream"):
            return httpx.Response(
                200,
                content=sse_body(self.answer_pieces),
                headers={"content-type": "text/event-stream"},
            )

        return httpx.Response(200, json=completion(TOOL_OUTPUT))

    def client(self):
        from llm.chat import ChatClient

        return ChatClient(
            base_url="https://provider.invalid/v1",
            api_key="test-key",
            model="test-model",
            http_client=httpx.Client(transport=httpx.MockTransport(self.handler)),
        )

    # -- 断言辅助 --------------------------------------------------------
    def prompts(self) -> list[str]:
        """所有请求里最后一条消息的正文（按发出顺序）。"""
        return [request["messages"][-1]["content"] for request in self.requests]

    def compose_requests(self) -> list[dict]:
        """只取「整合回答」那次流式请求——它才是最后一跳。"""
        return [request for request in self.requests if request.get("stream")]


# --------------------------------------------------------------------------
# 假 Redis / 假四个外部依赖
# --------------------------------------------------------------------------


class FakeLearner:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    async def learn(self, user_id: str, user_message: str, session_id=None) -> None:
        self.calls.append(
            {"user_id": user_id, "user_message": user_message, "session_id": session_id}
        )


class FakePreferenceManager:
    async def get_effective_config(self, user_id: str) -> dict:
        return {
            "output_format": "一两行背景引入+公式+适用场景",
            "depth": "detailed",
            "example_quality_threshold": 0.6,
            "preferred_tools": [],
        }


class FakeNotebookService:
    """内存版笔记本归属校验：行为与 NotebookService.require_notebook 一致。"""

    def __init__(self) -> None:
        self.owned: dict[str, str] = {}  # notebook_id -> user_id
        self.calls: list[dict] = []

    def add(self, notebook_id: str, user_id: str) -> str:
        self.owned[notebook_id] = user_id
        return notebook_id

    def new(self, user_id: str) -> str:
        return self.add(str(uuid.uuid4()), user_id)

    async def require_notebook(self, notebook_id: str, user_id: str) -> dict:
        from exceptions import NotFoundException, PermissionException

        self.calls.append({"notebook_id": notebook_id, "user_id": user_id})
        if notebook_id not in self.owned:
            raise NotFoundException("笔记本不存在")
        if self.owned[notebook_id] != user_id:
            raise PermissionException("无权访问该笔记本")
        return {
            "notebook_id": notebook_id,
            "user_id": self.owned[notebook_id],
            "title": "测试笔记本",
        }


class FakeIngestion:
    """内存版笔记本内检索；rows 按 notebook_id 分开，天然能断言"互不串"。"""

    def __init__(self) -> None:
        self.rows: dict[str, list[dict]] = {}
        self.calls: list[dict] = []

    def seed(self, notebook_id: str, rows: list[dict]) -> None:
        self.rows.setdefault(notebook_id, []).extend(rows)

    async def search(
        self, *, query: str, notebook_id: str, user_id: str, limit: int = 5
    ) -> list[dict]:
        self.calls.append(
            {"query": query, "notebook_id": notebook_id, "user_id": user_id, "limit": limit}
        )
        return list(self.rows.get(notebook_id, []))


# --------------------------------------------------------------------------
# 内存版仓储
# --------------------------------------------------------------------------


class InMemoryChatRepository:
    """ChatRepository 的内存替身：同一套方法签名，语义按 created_at 升序。

    真实仓储见 services/chat_service.py：这是唯一一处「测试替身换掉真实实现也不
    改变业务语义」的接缝，所以两条路径都测：内存替身跑契约，真实 PG 跑持久化。
    """

    def __init__(self) -> None:
        self.conversations: dict[str, dict] = {}
        self.messages: dict[str, list[dict]] = {}
        self.write_calls: list[dict] = []
        # 每次成功轮一条终态运行记录（与真实仓储 generation_runs 同形）
        self.runs: list[dict] = []
        self.deleted: list[str] = []
        self._clock = datetime(2026, 1, 1, 12, 0, 0)

    def _tick(self) -> datetime:
        self._clock += timedelta(milliseconds=10)
        return self._clock

    async def create_conversation(self, notebook_id: str, title: str) -> str:
        conversation_id = str(uuid.uuid4())
        now = self._tick()
        self.conversations[conversation_id] = {
            "conversation_id": conversation_id,
            "notebook_id": notebook_id,
            "title": title,
            "is_pinned": False,
            # 与真实表对齐：NULL 表示未归档
            "is_archived": False,
            "created_at": now,
            "last_message_at": now,
        }
        self.messages[conversation_id] = []
        return conversation_id

    async def get_conversation(self, conversation_id: str) -> dict | None:
        return self.conversations.get(conversation_id)

    async def load_messages(self, conversation_id: str) -> list[dict]:
        return list(self.messages.get(conversation_id, []))

    async def list_conversations(self, notebook_id: str) -> list[dict]:
        rows = [
            meta
            for meta in self.conversations.values()
            if meta["notebook_id"] == notebook_id
        ]
        # 与真实仓储同一套排序：置顶优先，再按最近消息倒序
        rows.sort(
            key=lambda meta: (
                not meta["is_pinned"],
                -(meta["last_message_at"] or meta["created_at"]).timestamp(),
            )
        )
        return [
            {
                "conversation_id": meta["conversation_id"],
                "title": meta["title"],
                "created_at": meta["created_at"].isoformat(),
                "last_message_at": (
                    meta["last_message_at"].isoformat() if meta["last_message_at"] else None
                ),
                "message_count": len(self.messages[meta["conversation_id"]]),
                "is_pinned": meta["is_pinned"],
                "is_archived": meta.get("is_archived", False),
            }
            for meta in rows
        ]

    async def update_conversation(
        self,
        conversation_id: str,
        *,
        title: str | None = None,
        is_pinned: bool | None = None,
        is_archived: bool | None = None,
    ) -> dict | None:
        meta = self.conversations.get(conversation_id)
        if meta is None:
            return None
        if title is not None:
            meta["title"] = title
        if is_pinned is not None:
            meta["is_pinned"] = is_pinned
        if is_archived is not None:
            meta["is_archived"] = is_archived
        return {
            "conversation_id": meta["conversation_id"],
            "title": meta["title"],
            "created_at": meta["created_at"].isoformat(),
            "last_message_at": (
                meta["last_message_at"].isoformat()
                if meta["last_message_at"]
                else None
            ),
            "message_count": len(self.messages[conversation_id]),
            "is_pinned": meta["is_pinned"],
            "is_archived": meta.get("is_archived", False),
        }

    async def delete_conversation(self, conversation_id: str) -> None:
        self.conversations.pop(conversation_id, None)
        self.messages.pop(conversation_id, None)
        self.deleted.append(conversation_id)

    async def write_turn(
        self,
        *,
        conversation_id,
        notebook_id,
        is_new,
        title,
        answer,
        user_message=None,
        sources=None,
        stages=None,
        selected_tools=None,
        replace_last_assistant=False,
        status=MESSAGE_STATUS_OK,
        error_code=None,
    ) -> None:
        """与真实仓储同语义：整轮一次写；is_new 时连 conversations 行也一起建。

        user_message=None = 本轮不新增提问；replace_last_assistant=True = 先删掉
        末尾那条 assistant 再写新的（重新生成）。status / error_code 是回答行的
        终态：失败轮同样走这一个方法（正文是失败说明，不是半截回答）。
        """
        now = self._tick()
        if is_new:
            self.conversations[conversation_id] = {
                "conversation_id": conversation_id,
                "notebook_id": notebook_id,
                "title": title,
                "is_pinned": False,
                "created_at": now,
                "last_message_at": now,
            }
            self.messages[conversation_id] = []
        elif conversation_id not in self.messages:
            raise AssertionError(f"向不存在的会话写消息：{conversation_id}")

        # 助手消息比提问晚 1 微秒，顺序才不会因为时间戳相同而随机（同真实仓储）
        assistant_at = now + timedelta(microseconds=1)
        if replace_last_assistant:
            rows = self.messages[conversation_id]
            for index in range(len(rows) - 1, -1, -1):
                if rows[index]["role"] == "assistant":
                    del rows[index]
                    break
        if user_message is not None:
            self.messages[conversation_id].append(
                {
                    "role": "user",
                    "content": user_message,
                    "created_at": now,
                    "sources": None,
                    "stages": None,
                    "selected_tools": None,
                    # 提问行永远是 ok：失败的是回答，不是提问（与真实仓储的列默认值一致）
                    "status": "ok",
                    "error_code": None,
                }
            )
        self.messages[conversation_id].append(
            {
                "role": "assistant",
                "content": answer,
                "created_at": assistant_at,
                "sources": sources,
                "stages": stages,
                "selected_tools": selected_tools,
                "status": status,
                "error_code": error_code,
            }
        )
        self.conversations[conversation_id]["last_message_at"] = assistant_at
        self.write_calls.append(
            {
                "conversation_id": conversation_id,
                "is_new": is_new,
                "user_message": user_message,
                "answer": answer,
                "replace_last_assistant": replace_last_assistant,
                "status": status,
                "error_code": error_code,
            }
        )

    async def write_run(
        self,
        *,
        conversation_id,
        status,
        attempt_no=1,
        step_count=1,
        message_id=None,
        error_code=None,
        first_token_ms=None,
        total_ms=None,
        frame_count=None,
    ) -> None:
        """与真实仓储同形：成功轮一条终态记录；不预写 running。"""
        self.runs.append(
            {
                "conversation_id": conversation_id,
                "status": status,
                "attempt_no": attempt_no,
                "step_count": step_count,
                "message_id": message_id,
                "error_code": error_code,
                "first_token_ms": first_token_ms,
                "total_ms": total_ms,
                "frame_count": frame_count,
                "created_at": self._tick(),
            }
        )

    # -- 断言辅助 --------------------------------------------------------
    def contents(self, conversation_id: str) -> list[tuple[str, str]]:
        return [
            (row["role"], row["content"])
            for row in self.messages.get(conversation_id, [])
        ]

    def seed_history(self, conversation_id: str, rows: list[tuple[str, str]]) -> None:
        """直接铺历史（省掉跑图的成本），按传入顺序标时间。"""
        for role, content in rows:
            self.messages[conversation_id].append(
                {"role": role, "content": content, "created_at": self._tick()}
            )


# --------------------------------------------------------------------------
# 装配辅助
# --------------------------------------------------------------------------


def install_agent_deps(monkeypatch, llm: FakeLLM, ingestion: FakeIngestion):
    """把节点（agent/nodes.py）与工具（tools/learning_tools.py）的外部依赖换成替身。"""
    from agent import nodes as nodes_mod
    from tools import learning_tools

    client = llm.client()
    monkeypatch.setattr(nodes_mod, "_llm", client)
    monkeypatch.setattr(learning_tools, "_llm", client)
    monkeypatch.setattr(nodes_mod, "_ingestion", ingestion)
    monkeypatch.setattr(nodes_mod, "_pref_manager", FakePreferenceManager())
    return client


def install_api_deps(
    monkeypatch,
    *,
    graph,
    learner: FakeLearner,
    repository: InMemoryChatRepository,
    notebooks: FakeNotebookService,
):
    """把 api/chat.py 层持有的四个依赖整体换成替身（它按模块级名字取用）。"""
    import api.chat as chat_module

    monkeypatch.setattr(chat_module, "graph", graph)
    monkeypatch.setattr(chat_module, "learner", learner)
    monkeypatch.setattr(chat_module, "repository", repository)
    monkeypatch.setattr(chat_module, "notebooks", notebooks)


def parse_sse(body: str) -> list[dict]:
    """逐行解析 SSE：非空行必须是 `data: ` 开头的合法 JSON。"""
    parsed: list[dict] = []
    for line in body.splitlines():
        if not line.strip():
            continue
        assert line.startswith("data: "), f"不是 data: 帧：{line!r}"
        parsed.append(json.loads(line[len("data: "):]))
    return parsed
