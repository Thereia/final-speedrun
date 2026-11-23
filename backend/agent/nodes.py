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
from tools.learning_tools import PATH_TOOLS, ALL_TOOLS, tool_session
from config import get_chat_client
import json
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


def extract_knowledge_points(
    state: AgentState, writer: StreamWriter = None
) -> AgentState:
    """节点3：从检索内容中提取知识点"""
    _emit(
        writer,
        events.stage("extract_kp", f"基于 {len(state['retrieved_context'])} 段检索结果"),
    )
    context_text = "\n".join(r["content"] for r in state["retrieved_context"])
    last_message = state["messages"][-1].content if state["messages"] else ""

    result = _llm_json(f"""从以下课程内容中提取知识点列表。

用户问题：{last_message}
课程内容：{context_text[:2000]}

输出 JSON：{{"knowledge_points": ["知识点1", "知识点2", ...]}}（最多5个）""", session_id=state["conversation_id"])

    return {**state, "knowledge_points": result.get("knowledge_points", [])}


def analyze_understanding_gaps(
    state: AgentState, writer: StreamWriter = None
) -> AgentState:
    """节点4A（路径A）：识别理解障碍"""
    _emit(
        writer,
        events.stage("analyze_a", f"针对 {len(state['knowledge_points'])} 个知识点"),
    )
    kp_text = "、".join(state["knowledge_points"])
    last_message = state["messages"][-1].content if state["messages"] else ""

    result = _llm_json(f"""分析用户对以下知识点可能存在的理解障碍。

知识点：{kp_text}
用户问题：{last_message}

判断哪些概念：1) 过于抽象缺乏直觉 2) 容易与相似概念混淆 3) 缺少具体例子

输出 JSON：{{"gaps": ["障碍描述1", "障碍描述2", ...]}}""", session_id=state["conversation_id"])

    return {**state, "understanding_gaps": result.get("gaps", [])}


def analyze_exam_points(
    state: AgentState, writer: StreamWriter = None
) -> AgentState:
    """节点4B（路径B）：识别高频考点"""
    _emit(
        writer,
        events.stage("analyze_b", f"基于 {len(state['retrieved_context'])} 段原文"),
    )
    context_text = "\n".join(r["content"] for r in state["retrieved_context"])

    result = _llm_json(f"""从以下课程内容中识别高频考点。

内容：{context_text[:2000]}

输出 JSON：{{"exam_points": [{{"point": "考点名", "importance": 1-5, "type": "选择/简答/计算"}}]}}""", session_id=state["conversation_id"])

    return {**state, "exam_points": result.get("exam_points", [])}


def _analysis_summary(state: AgentState) -> str:
    """给 select_tools 的阶段帧一句「我拿到了什么」，按路径取不同口径。"""
    path = state.get("learning_path", "C")
    if path == "A":
        return f"{len(state.get('understanding_gaps', []))} 条理解障碍"
    if path == "B":
        return f"{len(state.get('exam_points', []))} 个考点"
    return f"{len(state.get('knowledge_points', []))} 个知识点"


def select_tools(state: AgentState, writer: StreamWriter = None) -> AgentState:
    """节点5：根据路径和分析结果选择工具"""
    _emit(
        writer,
        events.stage("select_tools", _analysis_summary(state)),
    )
    path = state["learning_path"]
    available_tools = [t.name for t in PATH_TOOLS.get(path, ALL_TOOLS)]

    gaps = state.get("understanding_gaps", [])
    exam_points = state.get("exam_points", [])
    kps = state.get("knowledge_points", [])

    context = gaps if path == "A" else (exam_points if path == "B" else kps)

    result = _llm_json(f"""根据分析结果选择最合适的工具。

路径：{'理解驱动' if path == 'A' else ('应试驱动' if path == 'B' else '日常学习')}
分析结果：{json.dumps(context, ensure_ascii=False)}
可用工具：{available_tools}

工具说明：
- analogy_generator: 生成类比，适合抽象概念
- comparison_generator: 生成对比表格，适合相似概念
- knowledge_explainer: 深入讲解知识点
- exam_point_analyzer: 分析考点清单
- quiz_generator: 生成练习题

输出 JSON：{{"selected_tools": ["工具名1", "工具名2"]}}（选1-3个）""", session_id=state["conversation_id"])

    return {**state, "selected_tools": result.get("selected_tools", ["knowledge_explainer"])}


def _tool_call(
    tool_name: str,
    *,
    main_concept: str,
    kps: list[str],
    context_text: str,
    output_format: str,
    depth: str,
) -> tuple[str, Any, dict] | None:
    """把工具名翻成 (名字, 可调用对象, 入参)。不认识的名字返回 None。

    独立成函数是因为并发执行时每个工具的入参要先一次性算好——否则
    asyncio.gather 里再分支，异常会落到 gather 外面，一个工具失败就带走整批。
    """
    from tools.learning_tools import (
        analogy_generator, comparison_generator,
        knowledge_explainer, exam_point_analyzer, quiz_generator
    )

    tool_map = {
        "analogy_generator": analogy_generator,
        "comparison_generator": comparison_generator,
        "knowledge_explainer": knowledge_explainer,
        "exam_point_analyzer": exam_point_analyzer,
        "quiz_generator": quiz_generator,
    }
    fn = tool_map.get(tool_name)
    if fn is None:
        return None

    if tool_name == "analogy_generator":
        args = {"concept": main_concept, "output_format": output_format}
    elif tool_name == "comparison_generator":
        concepts = "、".join(kps[:3]) if len(kps) > 1 else main_concept
        args = {"concepts": concepts}
    elif tool_name == "knowledge_explainer":
        args = {"concept": main_concept, "depth": depth, "output_format": output_format}
    elif tool_name == "exam_point_analyzer":
        args = {"content": context_text}
    else:  # quiz_generator
        args = {"concept": main_concept}
    return tool_name, fn, args


async def execute_tools(
    state: AgentState, writer: StreamWriter = None
) -> AgentState:
    """节点6：并发执行选中的工具。

    工具内部是同步的 LLM 调用（LangChain @tool 的 invoke 会阻塞），所以用
    asyncio.to_thread 把它们丢到线程池，再 asyncio.gather 一起等——串行跑 3 个
    工具约 18 秒，并发后约等于最慢的那个。

    ContextVar 能跟过来：asyncio.to_thread 会复制当前上下文，工具里的
    `_session_id.get()` 照样拿得到本轮会话（见 tools/learning_tools.py）。
    """
    _emit(
        writer,
        events.stage("execute_tools", f"计划执行 {len(state.get('selected_tools', []))} 个工具"),
    )

    pref = state.get("user_preference", {})
    output_format = pref.get("output_format", "一两行背景引入+公式+适用场景")
    depth = pref.get("depth", "detailed")
    kps = state.get("knowledge_points", [])
    main_concept = kps[0] if kps else "未知知识点"
    context_text = "\n".join(r["content"] for r in state.get("retrieved_context", []))

    calls = [
        call
        for call in (
            _tool_call(
                tool_name,
                main_concept=main_concept,
                kps=kps,
                context_text=context_text,
                output_format=output_format,
                depth=depth,
            )
            for tool_name in state["selected_tools"]
        )
        if call is not None
    ]

    async def _invoke(fn: Any, args: dict) -> Any:
        return await asyncio.to_thread(fn.invoke, args)

    results: list[dict] = []
    if calls:
        # 工具内部的 LLM 调用要带上本轮会话头，语义与节点直连 LLM 时一致
        with tool_session(state["conversation_id"]):
            outcomes = await asyncio.gather(
                *(_invoke(fn, args) for _name, fn, args in calls),
                return_exceptions=True,
            )
        # return_exceptions=True：单个工具失败只丢它自己，不连累其余工具的结果
        for (tool_name, _fn, _args), outcome in zip(calls, outcomes):
            if isinstance(outcome, BaseException):
                logger.error(
                    "tool_execution_failed", tool=tool_name, error=str(outcome)
                )
                continue
            results.append({"tool": tool_name, "result": outcome})

    return {
        **state,
        "tool_results": results,
        # 失败重试的计数器必须在这里推进，否则 should_retry 永远看到 0，
        # 工具全挂时会一直回到 select_tools 直到撞上递归上限。
        "retry_count": state.get("retry_count", 0) + 1,
    }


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


def should_retry(state: AgentState) -> str:
    """条件边：判断是否需要回溯重试"""
    retry_count = state.get("retry_count", 0)
    tool_results = state.get("tool_results", [])

    # 工具全部失败且未超过重试次数，回溯到工具选择
    if not tool_results and retry_count < 2:
        return "retry"
    return "compose"
