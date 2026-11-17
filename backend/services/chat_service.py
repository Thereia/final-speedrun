"""对话用例编排。

一次对话要做哪几步，全部写在这里：

    会话归属校验 → 触发偏好学习 → 跑 Agent 图 → 组装结果

api/chat.py 只剩 HTTP 适配（参数校验、身份注入、把结果编码成 JSON / SSE），
两个端点共用本模块，所以流式不是"第二份对话逻辑"——它只是同一个用例的另一种
呈现方式：

    run(turn)              一次性 JSON：把事件流收干，拼成 ChatResult
    prepare(turn)          先做归属校验（403 能在流打开前就返回）
    stream_events(turn)    逐帧产出事件（形状见 agent/events.py）

依赖注入
--------
graph 与 learner 由调用方传入（默认取进程级单例）。api 层持有它们并把模块级
对象传进来，测试替身才能从 api 那一侧整体换掉。
"""

import uuid
from dataclasses import dataclass, replace
from typing import AsyncIterator

import structlog
from langchain_core.messages import HumanMessage

from agent import events
from agent.graph import graph as default_graph
from agent.state import AgentState
from cache.keys import SESSION_UID_KEY, SESSION_UID_TTL
from exceptions import PermissionException
from preferences.learner import PreferenceLearner
from storage.redis_client import get_redis

logger = structlog.get_logger()

# 进程级单例：底层 graph（带 MemorySaver）与偏好学习器都可复用
default_learner = PreferenceLearner()

# 图的两种输出流：custom = 节点写的事件，values = 每个节点之后的完整状态。
# 前者驱动 SSE，后者给收尾帧取 knowledge_points / selected_tools。
STREAM_MODES = ["custom", "values"]


@dataclass(frozen=True)
class ChatTurn:
    """一轮对话的输入。user_id 来自 JWT，不接受请求体里的身份。"""

    user_id: str
    message: str
    session_id: str = ""  # 空 = 新会话
    learning_path: str = "C"
    document_ids: list[str] | None = None


@dataclass(frozen=True)
class ChatResult:
    """一轮对话的结果：一次性 JSON 端点直接用它填响应体。"""

    session_id: str
    response: str
    knowledge_points: list[str]
    selected_tools: list[str]
    sources: list[dict]


async def prepare(turn: ChatTurn) -> ChatTurn:
    """确定本轮 session_id 并校验归属，返回填好 session_id 的 turn。

    新会话直接生成 id；复用已有 id 时先比对 Redis 里的归属人，防止拿别人的
    session_id 读取其对话上下文。归属缓存不可用时放行：与缓存层一致，不因
    Redis 抖动让对话整体 5xx。
    """
    session_id = turn.session_id or str(uuid.uuid4())
    owner_key = SESSION_UID_KEY.format(session_id=session_id)

    try:
        redis = await get_redis()
        if turn.session_id:
            cached_uid = await redis.get(owner_key)
            if cached_uid is not None:
                # Redis 客户端配了 decode_responses=True，正常拿到 str；
                # 兼容测试/自定义客户端的 bytes 返回值
                owner = (
                    cached_uid.decode()
                    if isinstance(cached_uid, bytes)
                    else str(cached_uid)
                )
                if owner != turn.user_id:
                    raise PermissionException("session 不属于当前用户")
        await redis.setex(owner_key, SESSION_UID_TTL, turn.user_id)
    except PermissionException:
        raise
    except Exception as exc:
        logger.warning(
            "session_owner_cache_unavailable", error=str(exc), session_id=session_id
        )

    return replace(turn, session_id=session_id)


def _initial_state(turn: ChatTurn) -> AgentState:
    return {
        "user_id": turn.user_id,
        "session_id": turn.session_id,
        "learning_path": turn.learning_path,
        "document_ids": turn.document_ids,
        "messages": [HumanMessage(content=turn.message)],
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
    turn: ChatTurn,
    *,
    graph=None,
    learner=None,
) -> AsyncIterator[dict]:
    """跑一轮对话，逐帧产出事件（stage / sources / token / done）。

    调用前必须先 await prepare(turn)：本函数假定 turn.session_id 已确定。
    """
    graph = default_graph if graph is None else graph
    learner = default_learner if learner is None else learner

    # 触发偏好学习（异步，不阻塞主流程）；带上会话 id 让 LLM 请求归入同一会话
    await learner.learn(
        user_id=turn.user_id,
        user_message=turn.message,
        session_id=turn.session_id,
    )

    # thread_id 对应会话，支持跨请求状态恢复
    config = {"configurable": {"thread_id": turn.session_id}}
    final_state: dict = {}

    async for mode, chunk in graph.astream(
        _initial_state(turn), config=config, stream_mode=STREAM_MODES
    ):
        if mode == "custom":
            # 节点写的帧原样转发，服务层不重排、不改写
            if isinstance(chunk, dict) and "type" in chunk:
                yield chunk
        else:
            final_state = chunk

    yield events.done(
        session_id=turn.session_id,
        knowledge_points=final_state.get("knowledge_points", []),
        selected_tools=final_state.get("selected_tools", []),
    )


async def run(turn: ChatTurn, *, graph=None, learner=None) -> ChatResult:
    """一次性 JSON 用例：自己完成归属校验，然后把事件流收干。

    答案正文由 token 帧拼接而成，与 SSE 端点出的是同一份增量序列——两条端点
    的最终文本因此天然一致，不做二次生成。
    """
    prepared = await prepare(turn)

    text_parts: list[str] = []
    sources: list[dict] = []
    done: dict = {}

    async for event in stream_events(prepared, graph=graph, learner=learner):
        kind = event.get("type")
        if kind == "token":
            text_parts.append(event.get("text", ""))
        elif kind == "sources":
            sources = event.get("sources", [])
        elif kind == "done":
            done = event

    return ChatResult(
        session_id=prepared.session_id,
        response="".join(text_parts),
        knowledge_points=done.get("knowledge_points", []),
        selected_tools=done.get("selected_tools", []),
        sources=sources,
    )
