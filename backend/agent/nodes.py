from agent.state import AgentState
from parsers.ingestion import DocumentIngestionService
from preferences.manager import PreferenceManager
from tools.learning_tools import PATH_TOOLS, ALL_TOOLS, tool_session
from config import get_chat_client
import json
import structlog

logger = structlog.get_logger()

_llm = get_chat_client()
_ingestion = DocumentIngestionService()
_pref_manager = PreferenceManager()

# LangChain 消息类型 → OpenAI 兼容协议的 role
_OPENAI_ROLE = {
    "human": "user",
    "ai": "assistant",
    "system": "system",
    "tool": "tool",
}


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

async def load_user_context(state: AgentState) -> AgentState:
    """节点1：加载用户偏好"""
    pref = await _pref_manager.get_effective_config(state["user_id"])
    return {**state, "user_preference": pref}


async def retrieve_documents(state: AgentState) -> AgentState:
    """节点2：从 PostgreSQL+pgvector 检索相关文档"""
    last_message = state["messages"][-1].content if state["messages"] else ""
    results = await _ingestion.search(
        query=last_message,
        user_id=state["user_id"],
        limit=5,
        document_ids=state.get("document_ids"),  # 透传文档过滤条件
    )
    return {**state, "retrieved_context": results}


def extract_knowledge_points(state: AgentState) -> AgentState:
    """节点3：从检索内容中提取知识点"""
    context_text = "\n".join(r["content"] for r in state["retrieved_context"])
    last_message = state["messages"][-1].content if state["messages"] else ""

    result = _llm_json(f"""从以下课程内容中提取知识点列表。

用户问题：{last_message}
课程内容：{context_text[:2000]}

输出 JSON：{{"knowledge_points": ["知识点1", "知识点2", ...]}}（最多5个）""", session_id=state["session_id"])

    return {**state, "knowledge_points": result.get("knowledge_points", [])}


def analyze_understanding_gaps(state: AgentState) -> AgentState:
    """节点4A（路径A）：识别理解障碍"""
    kp_text = "、".join(state["knowledge_points"])
    last_message = state["messages"][-1].content if state["messages"] else ""

    result = _llm_json(f"""分析用户对以下知识点可能存在的理解障碍。

知识点：{kp_text}
用户问题：{last_message}

判断哪些概念：1) 过于抽象缺乏直觉 2) 容易与相似概念混淆 3) 缺少具体例子

输出 JSON：{{"gaps": ["障碍描述1", "障碍描述2", ...]}}""", session_id=state["session_id"])

    return {**state, "understanding_gaps": result.get("gaps", [])}


def analyze_exam_points(state: AgentState) -> AgentState:
    """节点4B（路径B）：识别高频考点"""
    context_text = "\n".join(r["content"] for r in state["retrieved_context"])

    result = _llm_json(f"""从以下课程内容中识别高频考点。

内容：{context_text[:2000]}

输出 JSON：{{"exam_points": [{{"point": "考点名", "importance": 1-5, "type": "选择/简答/计算"}}]}}""", session_id=state["session_id"])

    return {**state, "exam_points": result.get("exam_points", [])}


def select_tools(state: AgentState) -> AgentState:
    """节点5：根据路径和分析结果选择工具"""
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

输出 JSON：{{"selected_tools": ["工具名1", "工具名2"]}}（选1-3个）""", session_id=state["session_id"])

    return {**state, "selected_tools": result.get("selected_tools", ["knowledge_explainer"])}


def execute_tools(state: AgentState) -> AgentState:
    """节点6：执行选中的工具"""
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

    pref = state.get("user_preference", {})
    output_format = pref.get("output_format", "一两行背景引入+公式+适用场景")
    depth = pref.get("depth", "detailed")
    kps = state.get("knowledge_points", [])
    main_concept = kps[0] if kps else "未知知识点"
    context_text = "\n".join(r["content"] for r in state.get("retrieved_context", []))

    results = []
    # 工具内部的 LLM 调用要带上本轮会话头，语义与节点直连 LLM 时一致
    with tool_session(state["session_id"]):
        for tool_name in state["selected_tools"]:
            fn = tool_map.get(tool_name)
            if fn is None:
                continue
            try:
                if tool_name == "analogy_generator":
                    result = fn.invoke({"concept": main_concept, "output_format": output_format})
                elif tool_name == "comparison_generator":
                    concepts = "、".join(kps[:3]) if len(kps) > 1 else main_concept
                    result = fn.invoke({"concepts": concepts})
                elif tool_name == "knowledge_explainer":
                    result = fn.invoke({"concept": main_concept, "depth": depth, "output_format": output_format})
                elif tool_name == "exam_point_analyzer":
                    result = fn.invoke({"content": context_text})
                elif tool_name == "quiz_generator":
                    result = fn.invoke({"concept": main_concept})
                else:
                    continue
                results.append({"tool": tool_name, "result": result})
            except Exception as e:
                logger.error("tool_execution_failed", tool=tool_name, error=str(e))

    return {**state, "tool_results": results}


def compose_response(state: AgentState) -> AgentState:
    """节点7：整合工具结果，生成最终回复"""
    tool_outputs = "\n\n".join(
        f"### {r['tool']}\n{r['result']}" for r in state["tool_results"]
    )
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
            "content": f"""请整合以下工具输出，给用户一个连贯的回答。

用户问题：{last_message}
工具输出：
{tool_outputs}

要求：
- 按用户偏好格式输出：{state.get('user_preference', {}).get('output_format', '')}
- 自然连贯，不要逐工具分段
- 结尾可以提示用户是否需要进一步深入某个点""",
        }
    ]

    final = _llm_text(messages, session_id=state["session_id"])
    return {**state, "final_response": final}


def should_retry(state: AgentState) -> str:
    """条件边：判断是否需要回溯重试"""
    retry_count = state.get("retry_count", 0)
    tool_results = state.get("tool_results", [])

    # 工具全部失败且未超过重试次数，回溯到工具选择
    if not tool_results and retry_count < 2:
        return "retry"
    return "compose"
