from langgraph.graph import StateGraph, END
from modules.chat.agent.state import AgentState
from modules.chat.agent.nodes import (
    execute_tools_node,
    retrieve_documents,
    compose_response,
)
from typing import Literal


def route_after_compose(state: AgentState) -> Literal["tools", "end"]:
    return "tools" if state.get("pending_tool_calls") else "end"


def build_graph():
    builder = StateGraph(AgentState)

    builder.add_node("retrieve", retrieve_documents)
    builder.add_node("compose", compose_response)
    builder.add_node("tools", execute_tools_node)

    builder.set_entry_point("retrieve")
    builder.add_edge("retrieve", "compose")
    builder.add_conditional_edges(
        "compose",
        route_after_compose,
        {"tools": "tools", "end": END},
    )
    builder.add_edge("tools", "compose")

    return builder.compile()


graph = build_graph()
