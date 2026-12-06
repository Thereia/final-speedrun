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


class FakePreferenceStore:
    """偏好存储替身：load 返回固定快照，commit 一旦被对话链路调用就报错。

    对话链路只读偏好；写只发生在复盘调度器里，替身不该走到那里。
    """

    def __init__(self, snapshot: str = "") -> None:
        self.snapshot = snapshot
        self.loads: list[str] = []

    async def load(self, user_id: str) -> str:
        self.loads.append(user_id)
        return self.snapshot

    async def commit(self, *args, **kwargs):
        raise AssertionError("对话链路不应写偏好")


class FakeReviewScheduler:
    """复盘调度替身：只记录触发点，不排后台任务（用例不必等异步任务落地）。"""

    def __init__(self) -> None:
        self.turns: list[tuple[str, str]] = []
        self.opens: list[tuple[str, str]] = []

    def on_turn_completed(self, user_id: str, notebook_id: str):
        self.turns.append((user_id, notebook_id))

    def maybe_review_on_open(self, user_id: str, notebook_id: str):
        self.opens.append((user_id, notebook_id))


class FakeNotebookService:
    """内存版笔记本归属校验：行为与 NotebookService.require_notebook 一致。

    归属口径是「不是我的 = 不存在」：查不到与他人所有都抛 NotFoundException（404），
    不再有 403 分叉。
    """

    def __init__(self) -> None:
        self.owned: dict[str, str] = {}  # notebook_id -> user_id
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
    """内存版笔记本内检索；rows 按 notebook_id 分开，天然能断言"互不串"。

    `file_ids` 与真实实现同义：None 不限定，给了就只回这些文件的行（预检索与
    补搜共用这一份过滤，所以「范围一路窄到底」能在 API 层被断言）。
    """

    def __init__(self) -> None:
        self.rows: dict[str, list[dict]] = {}
        self.exams: dict[str, list[dict]] = {}
        self.calls: list[dict] = []
        self.exam_calls: list[dict] = []

    def seed(self, notebook_id: str, rows: list[dict]) -> None:
        self.rows.setdefault(notebook_id, []).extend(rows)

    def seed_exams(self, notebook_id: str, rows: list[dict]) -> None:
        """试卷名单（`read_document` 用）。字段形状与 list_exam_files 一致。"""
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


# --------------------------------------------------------------------------
# 内存版仓储
# --------------------------------------------------------------------------


class InMemoryChatRepository:
    """ChatRepository 的内存替身：同一套方法签名，语义按 created_at 升序。

    会话层已合并进笔记本：消息直接按 notebook_id 分组，没有 conversations 表，
    也没有「懒建会话行」这一步（笔记本由 POST /notebooks 显式创建）。

    真实仓储见 services/chat_service.py：这是唯一一处「测试替身换掉真实实现也不
    改变业务语义」的接缝，所以两条路径都测：内存替身跑契约，真实 PG 跑持久化。
    """

    def __init__(self) -> None:
        self.messages: dict[str, list[dict]] = {}
        # 每个笔记本最后一次落消息的时间（真实仓储写 notebooks.last_message_at）
        self.last_message_at: dict[str, datetime] = {}
        self.write_calls: list[dict] = []
        # 每次成功轮一条终态运行记录（与真实仓储 generation_runs 同形）
        self.runs: list[dict] = []
        # notebook_id -> {file_id: {"category", "is_enabled"}}：eligible_file_ids 的底表
        self.files: dict[str, dict[str, dict]] = {}
        self._clock = datetime(2026, 1, 1, 12, 0, 0)

    def _tick(self) -> datetime:
        self._clock += timedelta(milliseconds=10)
        return self._clock

    def rows(self, notebook_id: str) -> list[dict]:
        """某个笔记本的消息行（不存在时是空列表，不是 KeyError）。"""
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
        """铺一份资料进这本笔记本（判 file_ids 归属用）。"""
        self.files.setdefault(notebook_id, {})[file_id] = {
            "category": category,
            "is_enabled": is_enabled,
        }

    async def eligible_file_ids(
        self, notebook_id: str, user_id: str, file_ids: list[str]
    ) -> list[str]:
        """与真实 SQL 同口径：只回本笔记本里已启用的那几份。

        其他笔记本的资料天然不在这个字典里，所以「别人的 id」会缺席 → 调用方 404。
        真实实现还多一道 `user_id` 判定，靠 FakeNotebookService 的归属校验兜住。
        """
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
        """与真实仓储同语义：整轮一次写，并推进 last_message_at。

        user_message=None = 本轮不新增提问；replace_last_assistant=True = 先删掉
        末尾那条 assistant 再写新的（重新生成）。status / error_code 是回答行的
        终态：失败轮同样走这一个方法（正文是失败说明，不是半截回答）。

        `user_file_ids` 落在提问行上（迁移 031）：None = 全部资料。重新生成不新增
        提问，但把库里那条提问的范围改成这一轮的（与真实仓储的 UPDATE 一致）。
        """
        now = self._tick()
        self.rows(notebook_id)

        # 助手消息比提问晚 1 微秒，顺序才不会因为时间戳相同而随机（同真实仓储）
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
                    # 「全部」只有 None 一种写法（真实仓储写的是 SQL NULL）
                    "file_ids": list(user_file_ids) if user_file_ids else None,
                    # 提问行永远是 ok：失败的是回答，不是提问（与真实仓储的列默认值一致）
                    "status": "ok",
                    "error_code": None,
                }
            )
        else:
            # 重新生成：不新增提问，但这一轮的范围要落到库里那条提问上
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
        """与真实仓储同形：成功轮一条终态记录；不预写 running。"""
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

    # -- 断言辅助 --------------------------------------------------------
    def contents(self, notebook_id: str) -> list[tuple[str, str]]:
        return [
            (row["role"], row["content"])
            for row in self.messages.get(notebook_id, [])
        ]

    def seed_history(self, notebook_id: str, rows: list[tuple[str, str]]) -> None:
        """直接铺历史（省掉跑图的成本），按传入顺序标时间。"""
        for role, content in rows:
            self.rows(notebook_id).append(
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
    """把 api/chat.py 层持有的依赖整体换成替身（它按模块级名字取用）。"""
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
    """逐行解析 SSE：非空行必须是 `data: ` 开头的合法 JSON。"""
    parsed: list[dict] = []
    for line in body.splitlines():
        if not line.strip():
            continue
        assert line.startswith("data: "), f"不是 data: 帧：{line!r}"
        parsed.append(json.loads(line[len("data: "):]))
    return parsed
