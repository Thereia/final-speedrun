
import asyncio
import functools
import json
import re
import time
from typing import Any

from langchain_core.messages import AIMessage

from langgraph.types import StreamWriter

from modules.chat.agent import events
from modules.chat.agent.state import AgentState
from parsers.ingestion import FileIngestionService
from modules.preference.snapshot import build_snapshot
from modules.chat.tools import learning_tools
from config import get_chat_client, get_settings
import structlog

logger = structlog.get_logger()


class _LazyClient:

    def __getattr__(self, name: str):
        return getattr(get_chat_client(), name)


_llm = _LazyClient()
_ingestion = FileIngestionService()

CHAT_STREAM_BUDGET_S = 210.0

_OPENAI_ROLE = {
    "human": "user",
    "ai": "assistant",
    "system": "system",
    "tool": "tool",
}


def _emit(writer: StreamWriter | None, event: dict[str, Any]) -> None:
    if writer is not None:
        writer(event)


def _deadline_at(state: AgentState, budget_s: float) -> float:
    now = time.monotonic()
    turn_deadline = state.get("turn_deadline_at") or now + budget_s
    return min(turn_deadline, now + budget_s)



async def retrieve_documents(
    state: AgentState, writer: StreamWriter = None
) -> AgentState:
    _emit(writer, events.stage("retrieve"))
    last_message = state["messages"][-1].content if state["messages"] else ""
    file_ids = state.get("file_ids")
    results = await _ingestion.search(
        query=last_message,
        notebook_id=state["notebook_id"],
        user_id=state["user_id"],
        limit=5,
        file_ids=file_ids,
    )
    results = [{**row, "number": index} for index, row in enumerate(results, 1)]
    _emit(writer, events.sources(results))
    try:
        exam_files = await _ingestion.list_exam_files(
            state["notebook_id"], state["user_id"], file_ids=file_ids
        )
    except Exception as exc:
        logger.warning("list_exam_files_failed", error=str(exc))
        exam_files = []
    return {**state, "retrieved_context": results, "exam_files": exam_files}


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

PROCESSING_TOOL_SPECS = [
    {
        "type": "function",
        "function": {
            "name": "knowledge_explainer",
            "description": "深入讲解一个知识点；只能依据本轮资料片段。",
            "parameters": {
                "type": "object",
                "properties": {
                    "concept": {"type": "string", "description": "要讲解的概念"},
                    "depth": {
                        "type": "string",
                        "enum": ["brief", "detailed", "deep"],
                        "description": "讲解深度",
                    },
                },
                "required": ["concept"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "analogy_generator",
            "description": "用日常类比解释一个概念；只能依据本轮资料片段。",
            "parameters": {
                "type": "object",
                "properties": {
                    "concept": {"type": "string", "description": "要类比的概念"}
                },
                "required": ["concept"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "comparison_generator",
            "description": "对比两个或多个相似概念；只能依据本轮资料片段。",
            "parameters": {
                "type": "object",
                "properties": {
                    "concepts": {
                        "type": "string",
                        "description": "用逗号分隔的概念，例如「进程,线程」",
                    }
                },
                "required": ["concepts"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "exam_point_analyzer",
            "description": "分析本轮资料中的高频考点、重要程度与易混点。",
            "parameters": {"type": "object", "properties": {}},
        },
    },
]

READ_DOCUMENT_TOOL_SPEC = {
    "type": "function",
    "function": {
        "name": "read_document",
        "description": (
            "读取本笔记本里的试卷/作业原文（按页或整份）。"
            "向量检索不包含试卷，问题涉及试卷时必须用这个工具。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "file_name": {
                    "type": "string",
                    "description": "试卷/作业的文件名（可用部分匹配）",
                },
                "page_start": {"type": "integer", "description": "起始页，可省略"},
                "page_end": {"type": "integer", "description": "结束页，可省略"},
            },
            "required": ["file_name"],
        },
    },
}

CHAT_TOOL_SPECS = [
    SEARCH_TOOL_SPEC,
    READ_DOCUMENT_TOOL_SPEC,
    *PROCESSING_TOOL_SPECS,
]

_PROCESSING_NAMES = {
    spec["function"]["name"] for spec in PROCESSING_TOOL_SPECS
}

MAX_TOOL_ROUNDS = 3

TOOL_TIMEOUT_S = 60

MAX_CALLS_PER_ROUND = 2

MAX_EXTRA_SEARCHES = 2


def _format_snippet(row: dict) -> str:
    page = (
        f"第 {row['page_number']} 页"
        if row.get("page_number") is not None
        else "页码未知"
    )
    return f"[E{row.get('number')}] {row.get('doc_title') or '资料'} · {page}\n{row.get('content') or ''}"


def _normalized_evidence(state: AgentState) -> list[dict]:
    return [
        row if row.get("number") else {**row, "number": index}
        for index, row in enumerate(state.get("retrieved_context", []), 1)
    ]


def _build_messages(state: AgentState, evidence: list[dict]) -> list[dict]:
    evidence_text = "\n\n".join(_format_snippet(row) for row in evidence)
    if not evidence_text:
        evidence_text = "（本轮没有检索到任何片段）"
    mode = {
        "A": (
            "深度理解：先用直觉或类比讲清楚，再给原理与推导，最后说适用条件；"
            "需要时举例。不要套「背景 / 公式 / 适用场景」这类固定小标题"
        ),
        "B": (
            "考试专注：先给可以直接作答的结论或答案要点（分点），再列易错点或记忆点；"
            "不要写背景、公式、适用场景等模板小标题；计算题给步骤和结果"
        ),
        "C": (
            "日常解释：直接回答问题，一两段话说清；必要时举例；"
            "不要固定小标题，也不要套模板"
        ),
    }.get(state.get("learning_path", "C"), "日常解释：直接回答问题")
    last_message = state["messages"][-1].content if state["messages"] else ""
    exam_files = state.get("exam_files", []) or []
    exam_hint = ""
    if exam_files:
        names = "、".join(str(row.get("title") or "") for row in exam_files)
        exam_hint = (
            f"- 本笔记本还有试卷/作业：{names}。问题涉及它们时调用 read_document，"
            "可按页或整份读取；不要凭记忆编造题目"
        )
    history = [
        {"role": _OPENAI_ROLE.get(m.type, "user"), "content": m.content}
        for m in state["messages"][:-1]
    ]
    instruction = {
        "role": "user",
        "content": f"""请只依据下面这些资料片段回答用户问题。

用户问题：{last_message}

资料片段：
{evidence_text}

要求：
- 只能使用上面的片段作为事实依据；片段里没写的，直接说「资料里没有找到相关内容」，不要用常识补
- 引用具体内容时在句末用 `[E编号]`，例如 `[E1]`；编号必须是上面出现过的
- 列举用 `1.` 或 `-`，不要用 `[n]` 这种写法（会被当成引用）
- 如果这些片段不足以回答，可以调用 search_evidence 再检索（最多 {MAX_EXTRA_SEARCHES} 次）
{exam_hint}
- 需要换一种讲法时可调用讲解 / 类比 / 对比 / 考点工具；它们同样只能依据上面的片段
- 出题、闪卡、讲解视频不在这里生成，属于独立的复习产物
- 回答组织方式：{mode}
- 用中文，简洁直接
- 不要描述检索过程、片段编号或某一段是否缺失；资料不足时就用上面那句简单说明
- 如果用户只是问候、感谢或闲聊，直接简短回应（例如「你好，有什么想学的？」），不要引用资料、不要套用回答结构""",
    }
    messages = [*history, instruction, *state.get("tool_messages", [])]
    snapshot = build_snapshot(state.get("preference_snapshot") or "")
    if snapshot:
        messages.insert(0, {"role": "system", "content": snapshot})
    return messages



class _CitationFilter:

    _CITATION = re.compile(r"\[E(\d+)\]")
    _PARTIAL = re.compile(r"\[E?\d*")

    def __init__(self, known: set[int]) -> None:
        self._known = known
        self._buffer = ""
        self.removed: list[int] = []

    def feed(self, text: str) -> str:
        data = self._buffer + text
        self._buffer = ""
        out: list[str] = []
        index = 0
        while index < len(data):
            char = data[index]
            if char != "[":
                out.append(char)
                index += 1
                continue

            match = self._CITATION.match(data, index)
            if match:
                number = int(match.group(1))
                if number in self._known:
                    out.append(match.group(0))
                else:
                    self.removed.append(number)
                index = match.end()
                continue

            rest = data[index:]
            if self._PARTIAL.fullmatch(rest):
                self._buffer = rest
                break

            out.append(char)
            index += 1
        return "".join(out)

    def flush(self) -> str:
        rest, self._buffer = self._buffer, ""
        return rest


async def compose_response(
    state: AgentState, writer: StreamWriter = None
) -> AgentState:
    evidence = _normalized_evidence(state)
    _emit(writer, events.stage("compose", f"基于 {len(evidence)} 段原文"))

    messages = _build_messages(state, evidence)
    tools = [] if state.get("force_final") else CHAT_TOOL_SPECS
    stream = _llm.stream_with_tools(
        messages,
        tools,
        session_id=state["notebook_id"],
        deadline_at=_deadline_at(state, CHAT_STREAM_BUDGET_S),
        first_token_deadline_at=_deadline_at(
            state, get_settings().chat_first_token_timeout_s
        ),
        stage="chat_stream",
    )
    iterator = iter(stream)
    sentinel = object()
    round_text: list[str] = []
    calls: list[dict] = []
    known = {int(row["number"]) for row in evidence if row.get("number")}
    citation_filter = _CitationFilter(known)
    while True:
        item = await asyncio.to_thread(next, iterator, sentinel)
        if item is sentinel:
            break
        kind, payload = item
        if kind == "text":
            chunk = citation_filter.feed(payload)
            if chunk:
                round_text.append(chunk)
                _emit(writer, events.token(chunk))
        else:
            calls = payload

    tail = citation_filter.flush()
    if tail:
        round_text.append(tail)
        _emit(writer, events.token(tail))

    draft = state.get("draft_text", "") + "".join(round_text)

    if calls and not state.get("force_final"):
        return {
            **state,
            "retrieved_context": evidence,
            "pending_tool_calls": calls,
            "draft_text": draft,
            "invalid_citations": [
                *state.get("invalid_citations", []),
                *citation_filter.removed,
            ],
        }

    if not draft.strip():
        raise RuntimeError("模型没有返回任何内容")

    invalid = [*state.get("invalid_citations", []), *citation_filter.removed]
    if citation_filter.removed:
        logger.warning(
            "invalid_citations",
            notebook_id=state["notebook_id"],
            removed=sorted(set(citation_filter.removed)),
            known=sorted(known),
        )

    return {
        **state,
        "retrieved_context": evidence,
        "pending_tool_calls": [],
        "draft_text": draft,
        "final_response": draft,
        "invalid_citations": invalid,
        "messages": [*state["messages"], AIMessage(content=draft)],
    }


async def execute_tools_node(
    state: AgentState, writer: StreamWriter = None
) -> AgentState:
    calls = state.get("pending_tool_calls", [])
    if not calls:
        return state

    evidence = _normalized_evidence(state)
    tool_messages = list(state.get("tool_messages", []))
    tool_messages.append(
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

    count = state.get("search_count", 0)
    rounds = state.get("tool_rounds", 0) + 1
    executed_this_round = 0
    for call in calls:
        name = call.get("name") or ""
        if executed_this_round >= MAX_CALLS_PER_ROUND:
            _emit(writer, events.tool_result(name or "unknown", False, "单轮工具调用过多"))
            tool_messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call["id"],
                    "content": "单轮工具调用过多，请基于已有片段回答。",
                }
            )
            continue
        executed_this_round += 1
        evidence_text = "\n\n".join(_format_snippet(row) for row in evidence)
        if name == "read_document":
            try:
                args = json.loads(call.get("arguments") or "{}")
            except (json.JSONDecodeError, TypeError):
                args = {}
            if not isinstance(args, dict):
                args = {}
            file_name = str(args.get("file_name") or "").strip()
            if not file_name:
                tool_messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call["id"],
                        "content": "缺少文件名，无法读取试卷。",
                    }
                )
                continue
            try:
                page_start = int(args.get("page_start")) if args.get("page_start") else None
                page_end = int(args.get("page_end")) if args.get("page_end") else None
            except (TypeError, ValueError):
                page_start = page_end = None
            _emit(
                writer,
                events.tool_call(
                    "read_document",
                    {"file_name": file_name, "page_start": page_start, "page_end": page_end},
                ),
            )
            try:
                text = await _ingestion.read_document(
                    notebook_id=state["notebook_id"],
                    user_id=state["user_id"],
                    name=file_name,
                    page_start=page_start,
                    page_end=page_end,
                )
            except Exception as exc:
                logger.warning(
                    "read_document_failed",
                    notebook_id=state["notebook_id"],
                    error=str(exc),
                )
                _emit(writer, events.tool_result("read_document", False, "读取失败"))
                tool_messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call["id"],
                        "content": "读取试卷失败，请基于已有片段回答。",
                    }
                )
                continue
            if not text:
                _emit(writer, events.tool_result("read_document", False, "没有找到"))
                tool_messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call["id"],
                        "content": "没有找到这份试卷/作业，请确认文件名。",
                    }
                )
                continue
            _emit(writer, events.tool_result("read_document", True, f"{len(text)} 字"))
            tool_messages.append(
                {"role": "tool", "tool_call_id": call["id"], "content": text}
            )
            continue

        if name in _PROCESSING_NAMES:
            try:
                args = json.loads(call.get("arguments") or "{}")
            except (json.JSONDecodeError, TypeError):
                args = {}
            if not isinstance(args, dict):
                args = {}
            if name == "exam_point_analyzer":
                invoke_args = {"content": ""}
            else:
                invoke_args = {
                    key: value
                    for key, value in args.items()
                    if key in {"concept", "concepts", "depth", "output_format"}
                }
            _emit(writer, events.tool_call(name, invoke_args))
            try:
                fn = getattr(learning_tools, name)
                with learning_tools.tool_session(state["notebook_id"]):
                    with learning_tools.tool_evidence(evidence_text):
                        result = await asyncio.wait_for(
                            asyncio.to_thread(fn.invoke, invoke_args),
                            timeout=TOOL_TIMEOUT_S,
                        )
            except Exception as exc:
                logger.warning(
                    "processing_tool_failed",
                    tool=name,
                    notebook_id=state["notebook_id"],
                    error=str(exc),
                )
                _emit(writer, events.tool_result(name, False, "工具执行失败"))
                tool_messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call["id"],
                        "content": "工具执行失败，请基于已有片段直接回答。",
                    }
                )
                continue
            _emit(writer, events.tool_result(name, True, "完成"))
            tool_messages.append(
                {"role": "tool", "tool_call_id": call["id"], "content": str(result)}
            )
            continue

        if name != "search_evidence":
            logger.warning(
                "unknown_tool_requested",
                tool=name,
                notebook_id=state["notebook_id"],
            )
            _emit(writer, events.tool_result(name or "unknown", False, "未知工具"))
            tool_messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call["id"],
                    "content": "未知工具，请基于已有片段回答。",
                }
            )
            continue

        if count >= MAX_EXTRA_SEARCHES:
            tool_messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call["id"],
                    "content": "检索次数已用尽，请基于已有片段回答。",
                }
            )
            continue

        try:
            args = json.loads(call.get("arguments") or "{}")
        except (json.JSONDecodeError, TypeError):
            args = {}
        if not isinstance(args, dict):
            args = {}
        last_message = state["messages"][-1].content if state["messages"] else ""
        query = str(args.get("query") or last_message).strip() or last_message
        try:
            limit = int(args.get("limit") or 3)
        except (TypeError, ValueError):
            limit = 3
        limit = max(1, min(limit, 5))

        _emit(writer, events.tool_call("search_evidence", {"query": query}))
        try:
            results = await _ingestion.search(
                query=query,
                notebook_id=state["notebook_id"],
                user_id=state["user_id"],
                limit=limit,
                file_ids=state.get("file_ids"),
            )
        except Exception as exc:
            logger.warning(
                "extra_retrieval_failed",
                notebook_id=state["notebook_id"],
                error=str(exc),
            )
            _emit(writer, events.tool_result("search_evidence", False, "检索失败"))
            tool_messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call["id"],
                    "content": "检索失败，请基于已有片段回答。",
                }
            )
            continue

        added: list[dict] = []
        seen = {
            (row.get("doc_title"), row.get("chunk_index"), row.get("content"))
            for row in evidence
        }
        for row in results:
            key = (row.get("doc_title"), row.get("chunk_index"), row.get("content"))
            if key in seen:
                continue
            seen.add(key)
            added.append({**row, "number": (evidence[-1]["number"] + 1) if evidence else 1})
            evidence.append(added[-1])

        count += 1
        _emit(writer, events.tool_result("search_evidence", True, f"新增 {len(added)} 段"))
        if added:
            _emit(writer, events.sources(evidence))
            _emit(writer, events.stage("retrieve", f"补充检索 · {len(added)} 段"))
        tool_messages.append(
            {
                "role": "tool",
                "tool_call_id": call["id"],
                "content": "\n\n".join(_format_snippet(row) for row in added)
                or "没有检索到新的片段。",
            }
        )

    if rounds >= MAX_TOOL_ROUNDS:
        _emit(writer, events.stage("retrieve", "工具轮数已用尽 · 开始收尾"))

    return {
        **state,
        "retrieved_context": evidence,
        "tool_messages": tool_messages,
        "search_count": count,
        "tool_rounds": rounds,
        "pending_tool_calls": [],
        "force_final": count >= MAX_EXTRA_SEARCHES or rounds >= MAX_TOOL_ROUNDS,
    }
