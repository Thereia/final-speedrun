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
import json
import re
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


# 生成循环里唯一允许模型调用的工具：检索当前笔记本。
# 服务端强制范围，模型只能给查询词与条数——它改不了「搜哪个笔记本、哪些文件」。
SEARCH_TOOL_SPEC = {
    "type": "function",
    "function": {
        "name": "search_evidence",
        "description": (
            "在当前笔记本的资料片段里再检索一次，用于补充证据。"
            "已经给出的片段足够回答时不要调用。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "检索词，可换一种说法"},
                "limit": {
                    "type": "integer",
                    "description": "取几段，默认 3，最多 5",
                },
            },
            "required": ["query"],
        },
    },
}

# 每轮最多再补搜的次数（预检索不占这个额度）
MAX_EXTRA_SEARCHES = 2


def _format_snippet(row: dict) -> str:
    """一段证据给模型看的样子：编号 + 文档 · 页码 + 原文。"""
    page = (
        f"第 {row['page_number']} 页"
        if row.get("page_number") is not None
        else "页码未知"
    )
    return f"[{row.get('number')}] {row.get('doc_title') or '资料'} · {page}\n{row.get('content') or ''}"


async def compose_response(
    state: AgentState, writer: StreamWriter = None
) -> AgentState:
    """读编号原文生成回答；模型可在生成途中再调检索工具补证据。

    循环最多走 MAX_EXTRA_SEARCHES + 1 轮：每轮先流式出字，若这一轮以工具调用
    结束，就执行检索、把新片段编号后追加成 tool 消息，再进入下一轮；否则收尾。
    检索次数用尽后，模型再要求工具也只会收到「次数用尽」，必须基于已有证据作答。
    """
    # 编号是写回答与引用校验的共同口径；直接赶节点（单测/同步调用）的旧状态
    # 没有 number，这里按位置补上，口径与检索节点一致。
    evidence: list[dict] = [
        row if row.get("number") else {**row, "number": index}
        for index, row in enumerate(state.get("retrieved_context", []), 1)
    ]
    _emit(writer, events.stage("compose", f"基于 {len(evidence)} 段原文"))

    def next_number() -> int:
        return (evidence[-1]["number"] + 1) if evidence else 1

    evidence_text = "\n\n".join(_format_snippet(row) for row in evidence)
    if not evidence_text:
        evidence_text = "（本轮没有检索到任何片段）"

    mode = {
        "A": "理解驱动：先用直觉/类比讲清楚，再给原理和适用场景",
        "B": "应试驱动：突出考点、重要程度、易错点，语言紧凑",
        "C": "日常学习：直接回答问题，需要时给例子",
    }.get(state.get("learning_path", "C"), "日常学习：直接回答问题")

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
- 如果这些片段不足以回答，可以调用 search_evidence 再检索（最多 {MAX_EXTRA_SEARCHES} 次）
- 回答组织方式：{mode}
- 按用户偏好格式输出：{state.get('user_preference', {}).get('output_format', '')}
- 用中文，简洁直接""",
        }
    ]

    used_searches = 0
    exhausted_notified = False
    pieces: list[str] = []
    while True:
        # SDK 的流式迭代是阻塞 I/O：每取一块都丢到线程里等，事件循环才不会被
        # 一个正在生成的回答独占。
        stream = _llm.stream_with_tools(
            messages, [SEARCH_TOOL_SPEC], session_id=state["conversation_id"]
        )
        iterator = iter(stream)
        sentinel = object()
        calls: list[dict] = []
        round_text: list[str] = []
        while True:
            item = await asyncio.to_thread(next, iterator, sentinel)
            if item is sentinel:
                break
            kind, payload = item
            if kind == "text":
                round_text.append(payload)
                _emit(writer, events.token(payload))
            else:
                calls = payload

        # 已经推给用户的字必须进最终正文（也才能进引用校验）；不能因为这一轮
        # 以工具调用结束就丢掉。
        pieces.extend(round_text)

        if not calls:
            break

        # 额度已用完仍要工具：把「用尽」作为工具结果告诉它，再给一轮机会作答；
        # 下一轮还调工具就直接按已有文字收尾，避免死循环。
        if used_searches >= MAX_EXTRA_SEARCHES:
            if exhausted_notified:
                # 额度已用尽、它还在要工具：强制一轮不带工具的生成，保证这一轮
                # 要么给出正文，要么由下面的空正文检查判失败——不能静默存空回答。
                messages.append(
                    {
                        "role": "user",
                        "content": "检索次数已用尽。请直接基于已有片段回答，不要再调用工具。",
                    }
                )
                forced = _llm.stream(messages, session_id=state["conversation_id"])
                forced_iter = iter(forced)
                forced_sentinel = object()
                while True:
                    piece = await asyncio.to_thread(next, forced_iter, forced_sentinel)
                    if piece is forced_sentinel:
                        break
                    pieces.append(piece)
                    _emit(writer, events.token(piece))
                break
            messages.append(
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": call["id"],
                            "type": "function",
                            "function": {
                                "name": call["name"],
                                "arguments": call["arguments"] or "{}",
                            },
                        }
                        for call in calls
                    ],
                }
            )
            for call in calls:
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call["id"],
                        "content": "检索次数已用尽，请基于已有片段回答。",
                    }
                )
            exhausted_notified = True
            continue

        # 这一轮以工具调用结束：已出的字不算最终答案（正常模型不会既写正文又调工具）
        messages.append(
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": call["id"],
                        "type": "function",
                        "function": {
                            "name": call["name"],
                            "arguments": call["arguments"] or "{}",
                        },
                    }
                    for call in calls
                ],
            }
        )
        for call in calls:
            if used_searches >= MAX_EXTRA_SEARCHES:
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call["id"],
                        "content": "检索次数已用尽，请基于已有片段回答。",
                    }
                )
                continue
            # 工具参数来自模型，是不可信输入：任何形状/类型问题都降级成
            # 「这次检索没做成」，不能把整轮回答炸掉。
            try:
                args = json.loads(call.get("arguments") or "{}")
            except (json.JSONDecodeError, TypeError):
                args = {}
            if not isinstance(args, dict):
                args = {}
            query = str(args.get("query") or last_message).strip() or last_message
            try:
                limit = int(args.get("limit") or 3)
            except (TypeError, ValueError):
                limit = 3
            limit = max(1, min(limit, 5))
            _emit(writer, events.tool_call("search_evidence", {"query": query}))
            try:
                results = await _ingestion.search(
                    query=query, notebook_id=state["notebook_id"], limit=limit
                )
            except Exception as exc:
                logger.warning(
                    "extra_retrieval_failed",
                    conversation_id=state["conversation_id"],
                    error=str(exc),
                )
                _emit(writer, events.stage("retrieve", "补充检索失败 · 改用已有片段"))
                _emit(writer, events.tool_result("search_evidence", False, "检索失败"))
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call["id"],
                        "content": "检索失败，请基于已有片段回答。",
                    }
                )
                continue
            added: list[dict] = []
            # 同一片段可能被不同查询重复命中：按「文档 + 片段序号 + 正文」去重，
            # 否则 sources 里同一段会有两个编号，模型还可能分别引用。
            seen = {
                (row.get("doc_title"), row.get("chunk_index"), row.get("content"))
                for row in evidence
            }
            for row in results:
                key = (row.get("doc_title"), row.get("chunk_index"), row.get("content"))
                if key in seen:
                    continue
                seen.add(key)
                added.append({**row, "number": next_number()})
                evidence.append(added[-1])
            used_searches += 1
            _emit(
                writer,
                events.tool_result("search_evidence", True, f"新增 {len(added)} 段"),
            )
            if added:
                _emit(writer, events.sources(evidence))
            label = f"补充检索「{query[:20]}」"
            _emit(
                writer,
                events.stage("retrieve", f"{label} · {len(added)} 段"),
            )
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call["id"],
                    "content": "\n\n".join(_format_snippet(row) for row in added)
                    or "没有检索到新的片段。",
                }
            )

    final = "".join(pieces)

    # 引用校验：只认本轮登记簿里的编号；越界只记录，不改写已流出的正文
    known = {row["number"] for row in evidence}
    cited = {int(n) for n in re.findall(r"\[(\d+)\]", final)}
    invalid = sorted(cited - known)
    if invalid:
        logger.warning(
            "invalid_citations",
            conversation_id=state["conversation_id"],
            invalid=invalid,
            known=sorted(known),
        )

    if not final.strip():
        # 空回答不能当成功存进库：交给执行器的失败路径留痕、可重试
        raise RuntimeError("模型没有返回任何内容")
    return {
        **state,
        "final_response": final,
        "retrieved_context": evidence,
        "messages": [*state["messages"], AIMessage(content=final)],
    }
