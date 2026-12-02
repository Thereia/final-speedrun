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
import time
from typing import Any

from langchain_core.messages import AIMessage

from langgraph.types import StreamWriter

from agent import events
from agent.state import AgentState
from parsers.ingestion import FileIngestionService
from preferences.snapshot import build_snapshot
from tools import learning_tools
from config import get_chat_client, get_settings
import structlog

logger = structlog.get_logger()


class _LazyClient:
    """模块级占位：真正取客户端推迟到调用时。

    不能写成 `_llm = get_chat_client()`：那是**导入时**装配，而「用户还没填 key」
    正是第一次启动的正常状态——`ChatClient` 构造时 OpenAI SDK 会因为缺凭据直接抛，
    整个应用连启动都做不到。改成懒取之后，没填 key 也能起服务、能进界面填。

    保留模块级名字 `_llm` 是为了既有测试仍能把它替换成假客户端（它们 patch 这个名字）。
    """

    def __getattr__(self, name: str):
        return getattr(get_chat_client(), name)


_llm = _LazyClient()
_ingestion = FileIngestionService()

# 单次流式调用的预算（秒）。整轮总闸仍是 chat_total_timeout_s（240s）。
# 210 要覆盖的是「正文 + 最多 MAX_TOOL_ROUNDS 轮工具往返 + 每轮工具内部的子调用」：
# 单个流内最多 3 轮工具（MAX_TOOL_ROUNDS），每次加工工具本身是一次完整模型调用、
# 上限 TOOL_TIMEOUT_S=60s，留给工具轮与收尾 30s——保守取值。真实 P99 靠
# llm.policy 的观测记录回填（docs/archive/spec-r15-unified-model-calls.md §4 末段）。
CHAT_STREAM_BUDGET_S = 210.0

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


def _deadline_at(state: AgentState, budget_s: float) -> float:
    """这一层能等到的最晚时刻：本次调用的预算与本轮总闸取小。

    `turn_deadline_at` 由 TurnRunner 在开跑时写进状态（`time.monotonic()` 域）。
    手搭状态的单测没有这个字段，退回「就按本次预算算」——预算的表达者仍然是
    调用方，客户端只负责不越过它。
    """
    now = time.monotonic()
    turn_deadline = state.get("turn_deadline_at") or now + budget_s
    return min(turn_deadline, now + budget_s)


# ──────────────────────────────────────────────
# 节点函数
# ──────────────────────────────────────────────

async def retrieve_documents(
    state: AgentState, writer: StreamWriter = None
) -> AgentState:
    """节点2：在**当前笔记本**内做向量检索（chunks JOIN notebook_files）。

    检索范围是「这个笔记本里的全部文件」，并且**在 SQL 里同时限定 user_id**：
    范围即归属，不能只靠调用前的人工校验。

    再窄一层是用户勾的 `file_ids`（「只在这些资料里检索」）：None 不限定，非空
    只查那几份。这个值在 services/chat_service.py 已过归属校验，这里只往下传。
    """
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
    # 编号在进入状态前就分配好：写回答、引用校验、前端角标用的是同一套编号，
    # 不靠「列表下标」这种各算各的口径。
    results = [{**row, "number": index} for index, row in enumerate(results, 1)]
    _emit(writer, events.sources(results))
    # 试卷/作业不参与向量检索，只把名单带进状态，供模型按需 read_document。
    # 名单同样受 file_ids 限定：用户说「只在这些资料里问」，就不该把别的卷子
    # 塞进 prompt 让模型读。
    try:
        exam_files = await _ingestion.list_exam_files(
            state["notebook_id"], state["user_id"], file_ids=file_ids
        )
    except Exception as exc:
        logger.warning("list_exam_files_failed", error=str(exc))
        exam_files = []
    return {**state, "retrieved_context": results, "exam_files": exam_files}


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

# 聊天里允许的「即时加工」工具：只是把已有证据换一种讲法，不产出持久产物。
# 出题/闪卡/视频走独立产物管线，不在这里。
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

# 加工工具名 → 参数构造函数（证据由服务端注入，不由模型填）
_PROCESSING_NAMES = {
    spec["function"]["name"] for spec in PROCESSING_TOOL_SPECS
}

# 生成循环最多几轮（含补搜与加工工具），防止模型无限要工具
MAX_TOOL_ROUNDS = 3

# 单个加工工具的上限（秒）：它内部是一次完整模型调用
TOOL_TIMEOUT_S = 60

# 单轮里最多执行几个工具调用：模型一次给太多时，多出来的直接拒绝。
# 只限轮数不限单轮调用数的话，「3 轮」实际可以执行任意多个工具。
MAX_CALLS_PER_ROUND = 2

# 每轮最多再补搜的次数（预检索不占这个额度）
MAX_EXTRA_SEARCHES = 2


def _format_snippet(row: dict) -> str:
    """一段证据给模型看的样子：编号 + 文档 · 页码 + 原文。"""
    page = (
        f"第 {row['page_number']} 页"
        if row.get("page_number") is not None
        else "页码未知"
    )
    return f"[E{row.get('number')}] {row.get('doc_title') or '资料'} · {page}\n{row.get('content') or ''}"


def _normalized_evidence(state: AgentState) -> list[dict]:
    """编号是写回答与引用校验的共同口径；旧状态没有 number 时按位置补。"""
    return [
        row if row.get("number") else {**row, "number": index}
        for index, row in enumerate(state.get("retrieved_context", []), 1)
    ]


def _build_messages(state: AgentState, evidence: list[dict]) -> list[dict]:
    """历史 + 本轮指令 + 之前的工具往返。"""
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
    # 长期偏好作为系统消息放在最前面：它是资料（Markdown），不是本轮指令；
    # 空偏好不追加，prompt 形状与没有偏好功能时完全一致。
    snapshot = build_snapshot(state.get("preference_snapshot") or "")
    if snapshot:
        messages.insert(0, {"role": "system", "content": snapshot})
    return messages



class _CitationFilter:
    """流式出口：只放行本轮登记过的 `[E编号]`。

    模型仍可能写出不存在的编号；与其让它流到界面上再标红，不如在这里整段丢掉。
    遇到 `[` 先看是不是 `[E…]` 的开头：不是就立刻放行，是就缓冲到 `]` 再判定。
    缓冲最多几个字符，不影响首字延迟。
    """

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
                # 可能是被 token 切开的引用，先留着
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
    """生成节点：流式出一次字；模型要工具就带着 pending 调用交给条件边。

    一次调用只做一轮：要工具 → 返回 pending_tool_calls，条件边进入工具节点；
    不要工具 → 收尾（落 final_response + AIMessage）。跨轮流出的正文累积在
    draft_text 里，保证用户看到的与最终入库的一致。
    """
    evidence = _normalized_evidence(state)
    _emit(writer, events.stage("compose", f"基于 {len(evidence)} 段原文"))

    messages = _build_messages(state, evidence)
    tools = [] if state.get("force_final") else CHAT_TOOL_SPECS
    stream = _llm.stream_with_tools(
        messages,
        tools,
        session_id=state["notebook_id"],
        # 两个都是「最晚到什么时候」：整段预算 210s，首字 90s（与 runner 的首字闸
        # 同一个配置值，两边取的都是绝对时刻，不会互相等）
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
        # 让条件边进入工具节点；这一轮流出的字已经记进 draft_text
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

    # 越界编号已经在流式出口丢弃；这里只把「丢了哪些」累积进状态，供 done 帧展示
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
    """工具节点：执行模型这一轮要求的检索，结果作为 tool 消息回到生成。

    范围由服务端固定（当前笔记本）；次数上限之外的调用只回「用尽」。
    检索失败、参数非法都降级成 tool 消息，不把整轮打成失败。
    """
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
        # 每次都重算：同一轮里先补搜、后加工时，后者的依据必须包含刚加进来的片段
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
            # 即时加工：证据由服务端注入（ContextVar），模型只提供概念参数
            try:
                args = json.loads(call.get("arguments") or "{}")
            except (json.JSONDecodeError, TypeError):
                args = {}
            if not isinstance(args, dict):
                args = {}
            if name == "exam_point_analyzer":
                # 证据由 _call_llm 统一前置；这里不再把整段塞进 content，
                # 否则既重复又会被工具自己的 2000 字截断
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
                        # 加工工具内部是一次完整模型调用：单独限时，超时按失败降级，
                        # 不拖到整轮超时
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
                # 补搜与预检索同一个范围：勾了「只在这几份里」就一路窄到底，
                # 否则模型只要多搜一次就能绕过用户设的边界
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
