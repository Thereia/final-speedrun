from langgraph.graph import StateGraph, END
from agent.state import AgentState
from agent.nodes import load_user_context, retrieve_documents, compose_response


def build_graph():
    """构建 LangGraph 状态机（证据直达的最小形态）。

    只保留三步：加载偏好 → 检索并编号 → 读原文生成。旧的「提炼知识点 / 选工具 /
    跑工具 / 回溯重试」已删除——检索结果直接进生成，模型不再隔着两层转述看原文。
    工具循环（检索补搜 + 加工工具）在下一个切片接进 compose 的循环里。
    """
    builder = StateGraph(AgentState)

    builder.add_node("load_context", load_user_context)
    builder.add_node("retrieve", retrieve_documents)
    builder.add_node("compose", compose_response)

    builder.set_entry_point("load_context")
    builder.add_edge("load_context", "retrieve")
    builder.add_edge("retrieve", "compose")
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
