from langgraph.graph import StateGraph, END
from agent.state import AgentState
from agent.nodes import (
    execute_tools_node,
    load_user_context,
    retrieve_documents,
    compose_response,
)
from typing import Literal


def route_after_compose(state: AgentState) -> Literal["tools", "end"]:
    """条件边：这一轮生成如果要求了工具，就去工具节点，否则收尾。

    「等工具结果」是图上的真实状态（ADR-002 §二.2），不是生成节点里的隐藏循环。
    """
    return "tools" if state.get("pending_tool_calls") else "end"


def build_graph():
    """构建 LangGraph 状态机（显式「生成 ↔ 工具」环）。

    站点：加载偏好 → 检索编号 → 生成。
    生成节点每轮只做一次模型调用：要工具就带着 pending_tool_calls 返回，条件边
    进入工具节点；工具执行完带着 tool 消息回到生成。不要工具才走到 END。
    """
    builder = StateGraph(AgentState)

    builder.add_node("load_context", load_user_context)
    builder.add_node("retrieve", retrieve_documents)
    builder.add_node("compose", compose_response)
    builder.add_node("tools", execute_tools_node)

    builder.set_entry_point("load_context")
    builder.add_edge("load_context", "retrieve")
    builder.add_edge("retrieve", "compose")
    builder.add_conditional_edges(
        "compose",
        route_after_compose,
        {"tools": "tools", "end": END},
    )
    builder.add_edge("tools", "compose")

# 刻意不传 checkpointer（ADR-001）。
    #
    # 对话上下文由 services/chat_service.py 每轮从 messages 表重建后整段喂进来。
    # 如果这里再挂 checkpointer，add_messages 会把「表里读出的旧消息」当成新消息
    # 追加到 checkpoint 里已有的历史后面——实测 2 条历史会变成 6 条（应为 4 条）。
    # 两存必错，只能二选一；我们选表。
    return builder.compile()


# 全局单例
graph = build_graph()
