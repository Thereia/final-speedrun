"""Agent 图节点。

每个节点除了读写状态，还会通过 LangGraph 注入的 StreamWriter 写"事件"（形状见
agent/events.py）。一次性 JSON 响应与 SSE 流式响应跑的是这同一批节点，区别只是
前者不消费这些事件——所以别在节点里判断"是不是流式"。

writer 参数的写法
-----------------
LangGraph 只按**注解**决定注入：签名里出现 `writer: StreamWriter`（同名同类型）
才会拿到真正的写入函数，注解写成 `StreamWriter | None` 就注入不进来。这里给
`= None` 的默认值，是为了让单测/同步调用方可以只传 state 直接调节点，此时事件
被丢弃，不影响返回值。
"""

import asyncio
import functools
from typing import Any

from langchain_core.messages import AIMessage

from langgraph.types import StreamWriter

from agent import events
from agent.state import AgentState
from parsers.ingestion import FileIngestionService
from preferences.manager import PreferenceManager
from config import get_chat_client
import structlog

logger = structlog.get_logger()

_llm = get_chat_client()
_ingestion = FileIngestionService()
_pref_manager = PreferenceManager()

# LangChain 消息类型 → OpenAI 兼容协议的 role
_OPENAI_ROLE = {
    "human": "user",
    "ai": "assistant",
    "system": "system",
    "tool": "tool",
}


def _emit(writer: StreamWriter | None, event: dict[str, Any]) -> None:
    """写一帧事件；没有 writer（直接调节点/一次性 JSON 路径）时丢弃。"""
    if writer is not None:
        writer(event)


def _llm_json(prompt: str, session_id: str | None = None) -> dict:
    """调用 LLM 返回 JSON。

    session_id 会作为会话级请求头带到 provider（若该端点需要），
    同一对话的多次调用必须传同一个值，才能命中同一份 provider 侧缓存。
    """
    return _llm.json(prompt, session_id=session_id)


def _llm_text(messages: list, session_id: str | None = None) -> str:
    """调用 LLM 返回文本"""
    return _llm.text(messages, session_id=session_id)


# ──────────────────────────────────────────────
# 节点函数
# ──────────────────────────────────────────────

async def load_user_context(
    state: AgentState, writer: StreamWriter = None
) -> AgentState:
    """节点1：加载用户偏好"""
    _emit(writer, events.stage("load_context"))
    pref = await _pref_manager.get_effective_config(state["user_id"])
    return {**state, "user_preference": pref}


async def retrieve_documents(
    state: AgentState, writer: StreamWriter = None
) -> AgentState:
    """节点2：在**当前笔记本**内做向量检索（chunks JOIN notebook_files）。

    检索范围不再是「本轮勾选了哪几个文档」，而是「这个笔记本里的全部文件」：
    同一份文件可以被多个笔记本引用，各自是独立检索域，所以这里只按
    notebook_id 过滤，不拼 user_id。
    """
    _emit(writer, events.stage("retrieve"))
    last_message = state["messages"][-1].content if state["messages"] else ""
    results = await _ingestion.search(
        query=last_message,
        notebook_id=state["notebook_id"],
        limit=5,
    )
    # 编号在进入状态前就分配好：写回答、引用校验、前端角标用的是同一套编号，
    # 不靠「列表下标」这种各算各的口径。
    results = [{**row, "number": index} for index, row in enumerate(results, 1)]
    _emit(writer, events.sources(results))
    return {**state, "retrieved_context": results}


async def compose_response(
    state: AgentState, writer: StreamWriter = None
) -> AgentState:
    """节点7：整合工具结果，流式生成最终回复。

    这是用户等得最久的一跳，所以逐块出字：LLM 每吐一块就写一个 token 事件，
    同时攒起来作为 final_response。一次性 JSON 路径不消费事件，直接用
    final_response——两条端点的答案文本因此来自同一份增量序列，不会各写各的。
    """
    evidence = state.get("retrieved_context", [])
    _emit(writer, events.stage("compose", f"基于 {len(evidence)} 段原文"))

    # 证据直达：每一段带编号、文档名、页码，生成端只看它，不再看「工具复述」。
    # 页码缺失时写「页码未知」，不猜第一页。
    evidence_text = "\n\n".join(
        (
            f"[{row.get('number')}] {row.get('doc_title') or '资料'}"
            f" · 第 {row['page_number']} 页\n{row.get('content') or ''}"
        )
        if row.get("page_number") is not None
        else (
            f"[{row.get('number')}] {row.get('doc_title') or '资料'}"
            f" · 页码未知\n{row.get('content') or ''}"
        )
        for row in evidence
    )
    if not evidence_text:
        evidence_text = "（本轮没有检索到任何片段）"

    mode = {
        "A": "理解驱动：先用直觉/类比讲清楚，再给原理和适用场景",
        "B": "应试驱动：突出考点、重要程度、易错点，语言紧凑",
        "C": "日常学习：直接回答问题，需要时给例子",
    }.get(state.get("learning_path", "C"), "日常学习：直接回答问题")

    # LangChain 的 message.type 是 human / ai / system，OpenAI 兼容协议只认
    # user / assistant / system。直接透传会被拒：
    #   400 chat message role `human` is not supported by the router
    history = [
        {"role": _OPENAI_ROLE.get(m.type, "user"), "content": m.content}
        for m in state["messages"][:-1]
    ]
    last_message = state["messages"][-1].content if state["messages"] else ""

    messages = history + [
        {
            "role": "user",
            "content": f"""请只依据下面这些资料片段回答用户问题。

用户问题：{last_message}

资料片段：
{evidence_text}

要求：
- 只能使用上面的片段作为事实依据；片段里没写的，直接说「资料未覆盖」，不要用常识补
- 引用具体内容时在句末标编号，例如 [1]；编号必须是上面出现过的
- 回答组织方式：{mode}
- 按用户偏好格式输出：{state.get('user_preference', {}).get('output_format', '')}
- 用中文，简洁直接""",
        }
    ]

    # SDK 的流式迭代是阻塞 I/O：每取一块都丢到线程里等，事件循环才不会被一个
    # 正在生成的回答独占（否则 SSE 之外的请求在生成期间全部排队）。
    stream = _llm.stream(messages, session_id=state["conversation_id"])
    sentinel = object()
    next_piece = functools.partial(next, stream, sentinel)
    pieces: list[str] = []
    while True:
        piece = await asyncio.to_thread(next_piece)
        if piece is sentinel:
            break
        pieces.append(piece)
        _emit(writer, events.token(piece))

    final = "".join(pieces)

    # 必须把本轮回答回写成 AIMessage。
    # 只写 final_response 的话，下一轮追问时 state["messages"] 里只有历次
    # 用户提问、没有任何一条助手回答——模型看不到自己上一轮说过什么，会重复
    # 或自相矛盾。这个缺陷单轮测试永远发现不了，只在多轮对话里暴露。
    if not final:
        return {**state, "final_response": final}
    return {
        **state,
        "final_response": final,
        "messages": [*state["messages"], AIMessage(content=final)],
    }
