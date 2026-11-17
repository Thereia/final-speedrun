from langgraph.graph import StateGraph, END
from agent.state import AgentState
from agent.nodes import (
    load_user_context,
    retrieve_documents,
    extract_knowledge_points,
    analyze_understanding_gaps,
    analyze_exam_points,
    select_tools,
    execute_tools,
    compose_response,
    should_retry,
)
from typing import Literal


def route_by_path(state: AgentState) -> Literal["path_A", "path_B", "path_C"]:
    """根据 learning_path 路由到不同分析节点"""
    path = state.get("learning_path", "C")
    return f"path_{path}"


def build_graph():
    """构建 LangGraph 状态机"""
    builder = StateGraph(AgentState)

    # 注册所有节点
    builder.add_node("load_context", load_user_context)
    builder.add_node("retrieve", retrieve_documents)
    builder.add_node("extract_kp", extract_knowledge_points)
    builder.add_node("analyze_gaps", analyze_understanding_gaps)   # 路径 A
    builder.add_node("analyze_exam", analyze_exam_points)          # 路径 B
    builder.add_node("select_tools", select_tools)
    builder.add_node("execute_tools", execute_tools)
    builder.add_node("compose", compose_response)

    # 入口
    builder.set_entry_point("load_context")

    # 固定边：加载偏好 → 检索 → 提取知识点
    builder.add_edge("load_context", "retrieve")
    builder.add_edge("retrieve", "extract_kp")

    # 条件边：按路径路由到不同分析节点
    builder.add_conditional_edges(
        "extract_kp",
        route_by_path,
        {
            "path_A": "analyze_gaps",
            "path_B": "analyze_exam",
            "path_C": "select_tools",   # 路径 C 跳过专项分析，直接选工具
        },
    )

    # 路径 A/B 分析完后都进入工具选择
    builder.add_edge("analyze_gaps", "select_tools")
    builder.add_edge("analyze_exam", "select_tools")

    # 工具执行
    builder.add_edge("select_tools", "execute_tools")

    # 条件边：执行后判断是否需要重试
    builder.add_conditional_edges(
        "execute_tools",
        should_retry,
        {
            "retry": "select_tools",   # 工具全失败 → 重新选工具
            "compose": "compose",      # 正常 → 整合回复
        },
    )

    # 整合回复后结束
    builder.add_edge("compose", END)

    # 刻意不传 checkpointer（ADR-001）。
    #
    # 对话上下文由 services/chat_service.py 每轮从 messages 表重建后整段喂进来。
    # 如果这里再挂 checkpointer，add_messages 会把「表里读出的旧消息」当成新消息
    # 追加到 checkpoint 里已有的历史后面——实测 2 条历史会变成 6 条（应为 4 条）。
    # 两存必错，只能二选一；我们选表。
    return builder.compile()


# 全局单例
graph = build_graph()
