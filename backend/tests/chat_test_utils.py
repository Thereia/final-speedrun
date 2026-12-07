
from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta

import httpx

from conftest import FakeRedis, headers_for  # noqa: F401
from domain import MESSAGE_STATUS_OK

ANSWER_PIECES = ["时间片是", "调度器分给", "进程的 CPU 时间单位。"]
FIXED_ANSWER = "".join(ANSWER_PIECES)
TOOL_OUTPUT = "工具输出：时间片轮转讲解"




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

    def __init__(self, answer_pieces: list[str] | None = None) -> None:
        self.requests: list[dict] = []
        self.answer_pieces = list(ANSWER_PIECES if answer_pieces is None else answer_pieces)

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
        from infra.llm.chat import ChatClient

        return ChatClient(
            base_url="https://provider.invalid/v1",
            api_key="test-key",
            model="test-model",
            http_client=httpx.Client(transport=httpx.MockTransport(self.handler)),
        )

    def prompts(self) -> list[str]:
        return [request["messages"][-1]["content"] for request in self.requests]

    def compose_requests(self) -> list[dict]:
        return [request for request in self.requests if request.get("stream")]




class FakePreferenceStore:

    def __init__(self, snapshot: str = "") -> None:
        self.snapshot = snapshot
        self.loads: list[str] = []

    async def load(self, user_id: str) -> str:
        self.loads.append(user_id)
        return self.snapshot

    async def commit(self, *args, **kwargs):
        raise AssertionError("对话链路不应写偏好")


class FakeReviewScheduler:

    def __init__(self) -> None:
        self.turns: list[tuple[str, str]] = []
        self.opens: list[tuple[str, str]] = []

    def on_turn_completed(self, user_id: str, notebook_id: str):
        self.turns.append((user_id, notebook_id))

    def maybe_review_on_open(self, user_id: str, notebook_id: str):
        self.opens.append((user_id, notebook_id))


class FakeNotebookService:

    def __init__(self) -> None:
        self.owned: dict[str, str] = {}
        self.calls: list[dict] = []

    def add(self, notebook_id: str, user_id: str) -> str:
        self.owned[notebook_id] = user_id
        return notebook_id

    def new(self, user_id: str) -> str:
        return self.add(str(uuid.uuid4()), user_id)

    async def require_notebook(self, notebook_id: str, user_id: str) -> dict:
        from exceptions import NotFoundException

        self.calls.append({"notebook_id": notebook_id, "user_id": user_id})
        if self.owned.get(notebook_id) != user_id:
            raise NotFoundException("笔记本不存在")
        return {
            "notebook_id": notebook_id,
            "user_id": self.owned[notebook_id],
            "title": "测试笔记本",
        }


class FakeIngestion:

    def __init__(self) -> None:
        self.rows: dict[str, list[dict]] = {}
        self.exams: dict[str, list[dict]] = {}
        self.calls: list[dict] = []
        self.exam_calls: list[dict] = []

    def seed(self, notebook_id: str, rows: list[dict]) -> None:
        self.rows.setdefault(notebook_id, []).extend(rows)

    def seed_exams(self, notebook_id: str, rows: list[dict]) -> None:
        self.exams.setdefault(notebook_id, []).extend(rows)

    async def search(
        self,
        *,
        query: str,
        notebook_id: str,
        user_id: str,
        limit: int = 5,
        file_ids: list[str] | None = None,
    ) -> list[dict]:
        self.calls.append(
            {
                "query": query,
                "notebook_id": notebook_id,
                "user_id": user_id,
                "limit": limit,
                "file_ids": file_ids,
            }
        )
        rows = self.rows.get(notebook_id, [])
        if file_ids is not None:
            scoped = set(file_ids)
            rows = [row for row in rows if row.get("file_id") in scoped]
        return list(rows)

    async def list_exam_files(
        self,
        notebook_id: str,
        user_id: str,
        file_ids: list[str] | None = None,
    ) -> list[dict]:
        self.exam_calls.append(
            {
                "notebook_id": notebook_id,
                "user_id": user_id,
                "file_ids": file_ids,
            }
        )
        rows = self.exams.get(notebook_id, [])
        if file_ids is not None:
            scoped = set(file_ids)
            rows = [row for row in rows if row.get("file_id") in scoped]
        return list(rows)




class InMemoryChatRepository:

    def __init__(self) -> None:
        self.messages: dict[str, list[dict]] = {}
        self.last_message_at: dict[str, datetime] = {}
        self.write_calls: list[dict] = []
        self.runs: list[dict] = []
        self.files: dict[str, dict[str, dict]] = {}
        self._clock = datetime(2026, 1, 1, 12, 0, 0)

    def _tick(self) -> datetime:
        self._clock += timedelta(milliseconds=10)
        return self._clock

    def rows(self, notebook_id: str) -> list[dict]:
        return self.messages.setdefault(notebook_id, [])

    async def load_messages(self, notebook_id: str) -> list[dict]:
        return list(self.messages.get(notebook_id, []))

    def seed_file(
        self,
        notebook_id: str,
        file_id: str,
        *,
        category: str = "material",
        is_enabled: bool = True,
    ) -> None:
        self.files.setdefault(notebook_id, {})[file_id] = {
            "category": category,
            "is_enabled": is_enabled,
        }

    async def eligible_file_ids(
        self, notebook_id: str, user_id: str, file_ids: list[str]
    ) -> list[str]:
        owned = self.files.get(notebook_id, {})
        return [
            file_id
            for file_id in file_ids
            if owned.get(file_id, {}).get("is_enabled", False)
        ]

    async def write_turn(
        self,
        *,
        notebook_id,
        answer,
        user_message=None,
        user_file_ids=None,
        sources=None,
        stages=None,
        selected_tools=None,
        replace_last_assistant=False,
        status=MESSAGE_STATUS_OK,
        error_code=None,
    ) -> None:
        now = self._tick()
        self.rows(notebook_id)

        assistant_at = now + timedelta(microseconds=1)
        if replace_last_assistant:
            rows = self.messages[notebook_id]
            for index in range(len(rows) - 1, -1, -1):
                if rows[index]["role"] == "assistant":
                    del rows[index]
                    break
        if user_message is not None:
            self.messages[notebook_id].append(
                {
                    "role": "user",
                    "content": user_message,
                    "created_at": now,
                    "sources": None,
                    "stages": None,
                    "selected_tools": None,
                    "file_ids": list(user_file_ids) if user_file_ids else None,
                    "status": "ok",
                    "error_code": None,
                }
            )
        else:
            last_user = next(
                (
                    row
                    for row in reversed(self.messages[notebook_id])
                    if row["role"] == "user"
                ),
                None,
            )
            if last_user is not None:
                last_user["file_ids"] = list(user_file_ids) if user_file_ids else None
        self.messages[notebook_id].append(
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
        self.last_message_at[notebook_id] = assistant_at
        self.write_calls.append(
            {
                "notebook_id": notebook_id,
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
        notebook_id,
        status,
        attempt_no=1,
        step_count=1,
        message_id=None,
        error_code=None,
        first_token_ms=None,
        total_ms=None,
        frame_count=None,
    ) -> None:
        self.runs.append(
            {
                "notebook_id": notebook_id,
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

    def contents(self, notebook_id: str) -> list[tuple[str, str]]:
        return [
            (row["role"], row["content"])
            for row in self.messages.get(notebook_id, [])
        ]

    def seed_history(self, notebook_id: str, rows: list[tuple[str, str]]) -> None:
        for role, content in rows:
            self.rows(notebook_id).append(
                {"role": role, "content": content, "created_at": self._tick()}
            )




def install_agent_deps(monkeypatch, llm: FakeLLM, ingestion: FakeIngestion):
    from modules.chat.agent import nodes as nodes_mod
    from modules.chat.tools import learning_tools

    client = llm.client()
    monkeypatch.setattr(nodes_mod, "_llm", client)
    monkeypatch.setattr(learning_tools, "_llm", client)
    monkeypatch.setattr(nodes_mod, "_ingestion", ingestion)
    return client


def install_api_deps(
    monkeypatch,
    *,
    graph,
    repository: InMemoryChatRepository,
    notebooks: FakeNotebookService,
    preferences: FakePreferenceStore | None = None,
    scheduler: FakeReviewScheduler | None = None,
):
    import modules.chat.api as chat_module

    preferences = preferences or FakePreferenceStore()
    scheduler = scheduler or FakeReviewScheduler()
    monkeypatch.setattr(chat_module, "graph", graph)
    monkeypatch.setattr(chat_module, "repository", repository)
    monkeypatch.setattr(chat_module, "notebooks", notebooks)
    monkeypatch.setattr(chat_module, "preferences", preferences)
    monkeypatch.setattr(chat_module, "scheduler", scheduler)
    return preferences, scheduler


def parse_sse(body: str) -> list[dict]:
    parsed: list[dict] = []
    for line in body.splitlines():
        if not line.strip():
            continue
        assert line.startswith("data: "), f"不是 data: 帧：{line!r}"
        parsed.append(json.loads(line[len("data: "):]))
    return parsed
