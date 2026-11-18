"""对话用例编排。

一次对话要做哪几步，全部写在这里：

    笔记本归属校验 → 找/建会话 → 读历史（按 token 预算截断）→ 偏好学习
    → 跑 Agent 图 → 写回消息 → 组装结果

api/chat.py 只剩 HTTP 适配（参数校验、身份注入、把结果编码成 JSON / SSE），
两个端点共用本模块，所以流式不是"第二份对话逻辑"——它只是同一个用例的另一种
呈现方式：

    run(turn)              一次性 JSON：把事件流收干，拼成 ChatResult
    prepare(turn)          归属校验 + 会话定位 + 历史加载（403/404 能在流打开前返回）
    stream_events(turn)    逐帧产出事件（形状见 agent/events.py）

为什么不用 checkpointer
----------------------
图里不再有 MemorySaver（见 agent/graph.py）：上下文每轮从 messages 表重建后整段
喂进 `state["messages"]`。两边同时存会让 add_messages 把重建的历史当成新消息追加
（实测 2 条变 6 条）。所以「哪条历史进得了 prompt」只有这里一处决定。

上下文窗口：存全部，喂最近一段
------------------------------
所有消息都进表、一条不截断；喂模型时按 token 预算取最近一段，但至少保留
最近 4 条（2 轮）。参数在 config（CHAT_HISTORY_MAX_TOKENS / CHAT_HISTORY_MIN_MESSAGES）：
本网关首字延迟随 prompt 长度陡增，上下文大小直接影响用户等待。

依赖注入
--------
graph / learner / repository / notebook_service 都由调用方传入（默认取进程级
单例）。api 层持有它们并把模块级对象传进来，测试替身才能从 api 那一侧整体换掉。
"""

import json
import uuid
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import AsyncIterator, Iterable

import structlog
from langchain_core.messages import AIMessage, HumanMessage
from sqlalchemy import text

from agent import events
from agent.graph import graph as default_graph
from agent.state import AgentState
from config import get_settings
from exceptions import NotFoundException
from preferences.learner import PreferenceLearner
from services.notebook_service import NotebookService, notebook_service
from storage.database import get_session

logger = structlog.get_logger()

# 进程级单例：都无状态（图没有 checkpointer；仓储只持有 session 工厂，构造时不连库），
# 可安全复用到整个进程生命周期
default_learner = PreferenceLearner()

# 图的两种输出流：custom = 节点写的事件，values = 每个节点之后的完整状态。
# 前者驱动 SSE，后者给收尾帧取 knowledge_points / selected_tools。
STREAM_MODES = ["custom", "values"]

# 会话标题长度：取首条用户消息的前 N 个字符，不额外调 LLM（ADR-001）
TITLE_MAX_CHARS = 20
FALLBACK_TITLE = "新对话"

# 每条消息除正文外的固定开销（role、分隔符、模板包装）按 4 token 估
MESSAGE_TOKEN_OVERHEAD = 4


@dataclass(frozen=True)
class ChatTurn:
    """一轮对话的输入。user_id 来自 JWT，不接受请求体里的身份。"""

    user_id: str
    notebook_id: str
    message: str
    learning_path: str = "C"
    conversation_id: str = ""  # 空 = 在本笔记本内新开会话


@dataclass(frozen=True)
class PreparedTurn:
    """校验与历史加载之后的一轮对话。

    turn 里的 notebook_id / conversation_id 已规范化（都是标准 UUID 字符串），
    history 是已经按 token 预算截断、可以直接喂给图的那一段。
    """

    turn: ChatTurn
    notebook_id: str
    conversation_id: str
    history: list[dict]


@dataclass(frozen=True)
class ChatResult:
    """一轮对话的结果：一次性 JSON 端点直接用它填响应体。"""

    conversation_id: str
    response: str
    knowledge_points: list[str]
    selected_tools: list[str]
    sources: list[dict]


# --------------------------------------------------------------------------
# 仓储：conversations / messages 的读写只此一处
# --------------------------------------------------------------------------


class ChatRepository:
    """会话与消息的数据访问。

    session_factory 可注入：单测用内存替身，真实链路用 storage.database.get_session。
    """

    def __init__(self, session_factory=get_session) -> None:
        self._session = session_factory

    async def create_conversation(self, notebook_id: str, title: str) -> str:
        conversation_id = uuid.uuid4()
        now = datetime.utcnow()
        async with self._session() as session:
            await session.execute(
                text(
                    "INSERT INTO conversations "
                    "(id, notebook_id, title, created_at, last_message_at) "
                    "VALUES (:id, :notebook_id, :title, :now, :now)"
                ),
                {
                    "id": conversation_id,
                    "notebook_id": uuid.UUID(str(notebook_id)),
                    "title": title,
                    "now": now,
                },
            )
        logger.info(
            "conversation_created",
            conversation_id=str(conversation_id),
            notebook_id=notebook_id,
        )
        return str(conversation_id)

    async def get_conversation(self, conversation_id: str) -> dict | None:
        """取会话元信息；不存在返回 None（由调用方决定 404 口径）。"""
        try:
            cid = uuid.UUID(str(conversation_id))
        except (TypeError, ValueError):
            return None

        async with self._session() as session:
            row = (
                await session.execute(
                    text(
                        "SELECT id, notebook_id, title, created_at, last_message_at "
                        "FROM conversations WHERE id = :id"
                    ),
                    {"id": cid},
                )
            ).mappings().first()

        if row is None:
            return None
        return {
            "conversation_id": str(row["id"]),
            "notebook_id": str(row["notebook_id"]),
            "title": row["title"],
            "created_at": row["created_at"],
            "last_message_at": row["last_message_at"],
        }

    async def load_messages(self, conversation_id: str) -> list[dict]:
        """按 created_at 升序取全部消息（截断在内存里做，见 select_recent）。

        一并带出 sources：历史面板要展示「这条回答引用了哪些切片」，而喂模型的
        那一侧只取 content，多带一个字段不影响 prompt。
        """
        async with self._session() as session:
            rows = (
                await session.execute(
                    text(
                        "SELECT role, content, sources, stages, created_at FROM messages "
                        "WHERE conversation_id = :cid ORDER BY created_at, id"
                    ),
                    {"cid": uuid.UUID(str(conversation_id))},
                )
            ).mappings().all()

        return [
            {
                "role": row["role"],
                "content": row["content"],
                "sources": row["sources"],
                "stages": row["stages"],
                "created_at": row["created_at"],
            }
            for row in rows
        ]

    async def list_conversations(self, notebook_id: str) -> list[dict]:
        """笔记本内的会话列表：最近消息倒序，附消息条数（左侧历史会话列表用）。"""
        async with self._session() as session:
            rows = (
                await session.execute(
                    text(
                        "SELECT c.id, c.title, c.created_at, c.last_message_at, "
                        "       COUNT(m.id) AS message_count "
                        "FROM conversations c "
                        "LEFT JOIN messages m ON m.conversation_id = c.id "
                        "WHERE c.notebook_id = :nid "
                        "GROUP BY c.id "
                        "ORDER BY c.last_message_at DESC NULLS LAST, c.created_at DESC"
                    ),
                    {"nid": uuid.UUID(str(notebook_id))},
                )
            ).mappings().all()

        return [
            {
                "conversation_id": str(row["id"]),
                "title": row["title"],
                "created_at": _iso(row["created_at"]),
                "last_message_at": _iso(row["last_message_at"]),
                "message_count": row["message_count"],
            }
            for row in rows
        ]

    async def append_message(
        self,
        conversation_id: str,
        role: str,
        content: str,
        sources: list[dict] | None = None,
        stages: list[str] | None = None,
    ) -> None:
        """写一条消息，并把会话的 last_message_at 推到这条消息的时间。"""
        cid = uuid.UUID(str(conversation_id))
        now = datetime.utcnow()
        async with self._session() as session:
            await session.execute(
                text(
                    "INSERT INTO messages "
                    "(id, conversation_id, role, content, sources, stages, created_at) "
                    "VALUES (:id, :cid, :role, :content, CAST(:sources AS jsonb), "
                    "CAST(:stages AS jsonb), :now)"
                ),
                {
                    "id": uuid.uuid4(),
                    "cid": cid,
                    "role": role,
                    "content": content,
                    "sources": _json(sources) if sources is not None else None,
                    "stages": _json(stages) if stages is not None else None,
                    "now": now,
                },
            )
            await session.execute(
                text("UPDATE conversations SET last_message_at = :now WHERE id = :cid"),
                {"now": now, "cid": cid},
            )


def _json(value) -> str:
    """JSONB 列用 CAST(:param AS jsonb) 写入，需要先序列化成字符串。"""
    return json.dumps(value, ensure_ascii=False)


default_repository = ChatRepository()


# --------------------------------------------------------------------------
# 上下文窗口：token 预算 + 最少保留条数
# --------------------------------------------------------------------------


def estimate_tokens(text: str) -> int:
    """粗估 token 数；只用来做"取最近一段"的预算判断，不追求精确。

    中日韩字符按 1 token/字（与主流分词器对中文的实际切分接近），其余字符按
    4 字符/token。比按 len(text)/4 统一估更贴合本项目的真实语料（中文课件）。
    """
    if not text:
        return 0
    cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    others = len(text) - cjk
    return cjk + max(0, others) // 4 + MESSAGE_TOKEN_OVERHEAD


def select_recent(
    history: list[dict],
    *,
    max_tokens: int | None = None,
    min_messages: int | None = None,
) -> list[dict]:
    """从最新往回取，直到超出预算；**至少保留最近 min_messages 条**。

    为什么要有下限：单条消息就可能超预算（用户贴一篇长文），如果严格按预算
    截，会把整个历史切成 0 条，模型当场失忆。下限保证最后 2 轮永远在。
    """
    if not history:
        return []

    settings = get_settings()
    budget = settings.chat_history_max_tokens if max_tokens is None else max_tokens
    floor = settings.chat_history_min_messages if min_messages is None else min_messages
    floor = min(floor, len(history))

    selected: list[dict] = []
    used = 0
    for row in reversed(history):
        cost = estimate_tokens(row.get("content") or "")
        if len(selected) >= floor and used + cost > budget:
            break
        selected.append(row)
        used += cost

    selected.reverse()
    return selected


def _title_from(message: str) -> str:
    """用首条用户消息的前 20 个字做会话标题（不额外调 LLM）。"""
    title = " ".join((message or "").split())[:TITLE_MAX_CHARS]
    return title or FALLBACK_TITLE


def _iso(value: datetime | None) -> str | None:
    """把库里的时间序列化成带时区的 ISO 8601。

    库里存的是 naive UTC（`datetime.utcnow()`）。直接 `.isoformat()` 会得到
    `2026-11-17T14:33:00`——没有时区信息，前端 `new Date()` 会按**本地**解析，
    于是会话列表与历史消息统一差 8 小时。补上 UTC 标记后前端才能正确换算。
    """
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.isoformat()


# --------------------------------------------------------------------------
# 用例
# --------------------------------------------------------------------------


async def list_conversations(
    notebook_id: str,
    user_id: str,
    *,
    repository: ChatRepository | None = None,
    notebooks: NotebookService | None = None,
) -> list[dict]:
    """笔记本内的历史会话列表（左侧栏用）。先判归属，再查。"""
    repo = repository or default_repository
    notebooks = notebooks or notebook_service
    notebook = await notebooks.require_notebook(notebook_id, user_id)
    return await repo.list_conversations(notebook["notebook_id"])


async def load_conversation_messages(
    notebook_id: str,
    conversation_id: str,
    user_id: str,
    *,
    repository: ChatRepository | None = None,
    notebooks: NotebookService | None = None,
) -> list[dict]:
    """取某个历史会话的全部消息（切换会话后回填界面用）。

    同样先判笔记本归属；会话不属于该笔记本时按 404 处理，不区分 403。
    """
    repo = repository or default_repository
    notebooks = notebooks or notebook_service
    notebook = await notebooks.require_notebook(notebook_id, user_id)

    conversation = await repo.get_conversation(conversation_id)
    if conversation is None or conversation["notebook_id"] != notebook["notebook_id"]:
        raise NotFoundException("会话不存在")

    rows = await repo.load_messages(conversation["conversation_id"])
    return [
        {
            "role": row["role"],
            "content": row["content"],
            "created_at": _iso(row.get("created_at")),
            "sources": row.get("sources"),
            "stages": row.get("stages"),
        }
        for row in rows
    ]


# --------------------------------------------------------------------------
# 用例
# --------------------------------------------------------------------------


async def prepare(
    turn: ChatTurn,
    *,
    repository: ChatRepository | None = None,
    notebooks: NotebookService | None = None,
) -> PreparedTurn:
    """校验归属、定位会话、加载历史。

    顺序有讲究：**先判笔记本归属再碰会话**。会话 ID 是客户端传的，如果先按
    conversation_id 查再校验，就会出现"用别人的会话 ID 试探出它存在与否"的信道；
    先确认这个笔记本属于当前用户，之后任何不属于该笔记本的会话一律按 404 处理。
    """
    repo = repository or default_repository
    notebooks = notebooks or notebook_service

    notebook = await notebooks.require_notebook(turn.notebook_id, turn.user_id)
    notebook_id = notebook["notebook_id"]

    if turn.conversation_id:
        conversation = await repo.get_conversation(turn.conversation_id)
        # 不属于本笔记本 = 不存在（不区分 403/404，避免跨笔记本探测）
        if conversation is None or conversation["notebook_id"] != notebook_id:
            raise NotFoundException("会话不存在")
        conversation_id = conversation["conversation_id"]
    else:
        conversation_id = await repo.create_conversation(
            notebook_id, _title_from(turn.message)
        )

    history = await repo.load_messages(conversation_id)
    selected = select_recent(history)

    prepared_turn = replace(
        turn,
        notebook_id=notebook_id,
        conversation_id=conversation_id,
    )
    logger.info(
        "chat_turn_prepared",
        conversation_id=conversation_id,
        notebook_id=notebook_id,
        history_total=len(history),
        history_used=len(selected),
    )
    return PreparedTurn(
        turn=prepared_turn,
        notebook_id=notebook_id,
        conversation_id=conversation_id,
        history=selected,
    )


def _history_messages(history: Iterable[dict]) -> list:
    """DB 行 → LangChain 消息（role 只有 user / assistant 两种）。"""
    messages = []
    for row in history:
        content = row.get("content") or ""
        if row.get("role") == "assistant":
            messages.append(AIMessage(content=content))
        else:
            messages.append(HumanMessage(content=content))
    return messages


def _initial_state(prepared: PreparedTurn) -> AgentState:
    turn = prepared.turn
    return {
        "user_id": turn.user_id,
        "notebook_id": prepared.notebook_id,
        "conversation_id": prepared.conversation_id,
        "learning_path": turn.learning_path,
        # 历史 + 本轮提问；图末尾会把本轮回答也追加成 AIMessage（仅本轮可见）
        "messages": [*_history_messages(prepared.history), HumanMessage(content=turn.message)],
        "retrieved_context": [],
        "knowledge_points": [],
        "understanding_gaps": [],
        "exam_points": [],
        "selected_tools": [],
        "tool_results": [],
        "user_preference": {},
        "final_response": "",
        "retry_count": 0,
    }


async def stream_events(
    prepared: PreparedTurn,
    *,
    graph=None,
    learner=None,
    repository: ChatRepository | None = None,
) -> AsyncIterator[dict]:
    """跑一轮对话，逐帧产出事件（stage / sources / token / done），并把消息落库。

    调用前必须先 await prepare(turn)：本函数假定 notebook_id / conversation_id
    已校验，历史已加载。
    """
    graph = default_graph if graph is None else graph
    learner = default_learner if learner is None else learner
    repo = repository or default_repository

    turn = prepared.turn
    conversation_id = prepared.conversation_id

    # 触发偏好学习（异步，不阻塞主流程）；带上会话 id 让 LLM 请求归入同一会话
    await learner.learn(
        user_id=turn.user_id,
        user_message=turn.message,
        session_id=conversation_id,
    )

    # 用户消息先落库：模型挂了也要留下"用户问过什么"，否则这轮提问直接蒸发
    await repo.append_message(conversation_id, "user", turn.message)

    final_state: dict = {}
    answer_parts: list[str] = []
    sources: list[dict] = []
    # 本轮经过的阶段（中文文案，按到达顺序去重）。落库后历史会话也能看到流程。
    stage_labels: list[str] = []

    async for mode, chunk in graph.astream(
        _initial_state(prepared), stream_mode=STREAM_MODES
    ):
        if mode == "custom":
            # 节点写的帧原样转发，服务层不重排、不改写
            if isinstance(chunk, dict) and "type" in chunk:
                if chunk["type"] == "token":
                    answer_parts.append(chunk.get("text", ""))
                elif chunk["type"] == "sources":
                    sources = chunk.get("sources", [])
                elif chunk["type"] == "stage":
                    # 阶段文案 + 该步拿到的真实数据，拼成一行存库。
                    # 只存节点名的话，历史会话里的「本轮流程」永远只有六个固定词。
                    label = chunk.get("label")
                    if label:
                        detail = chunk.get("detail")
                        text = f"{label} · {detail}" if detail else label
                        if text not in stage_labels:
                            stage_labels.append(text)
                yield chunk
        else:
            final_state = chunk

    # 作答正文以"用户实际看到的 token 序列"为准；两者本应一致，取不到时回落到状态
    answer = "".join(answer_parts) or final_state.get("final_response", "")
    await repo.append_message(
        conversation_id, "assistant", answer, sources, stage_labels
    )

    yield events.done(
        conversation_id=conversation_id,
        knowledge_points=final_state.get("knowledge_points", []),
        selected_tools=final_state.get("selected_tools", []),
    )


async def run(
    turn: ChatTurn,
    *,
    graph=None,
    learner=None,
    repository: ChatRepository | None = None,
    notebooks: NotebookService | None = None,
) -> ChatResult:
    """一次性 JSON 用例：自己完成校验与落库，然后把事件流收干。

    答案正文由 token 帧拼接而成，与 SSE 端点出的是同一份增量序列——两条端点
    的最终文本因此天然一致，不做二次生成。
    """
    prepared = await prepare(turn, repository=repository, notebooks=notebooks)

    text_parts: list[str] = []
    sources: list[dict] = []
    done: dict = {}

    async for event in stream_events(
        prepared, graph=graph, learner=learner, repository=repository
    ):
        kind = event.get("type")
        if kind == "token":
            text_parts.append(event.get("text", ""))
        elif kind == "sources":
            sources = event.get("sources", [])
        elif kind == "done":
            done = event

    return ChatResult(
        conversation_id=prepared.conversation_id,
        response="".join(text_parts),
        knowledge_points=done.get("knowledge_points", []),
        selected_tools=done.get("selected_tools", []),
        sources=sources,
    )
