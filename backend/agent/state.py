from typing import TypedDict, Annotated, Literal, NotRequired
from langgraph.graph.message import add_messages


class AgentState(TypedDict):

    user_id: str

    notebook_id: str

    file_ids: NotRequired[list[str] | None]

    turn_deadline_at: NotRequired[float]

    learning_path: Literal["A", "B", "C"]

    messages: Annotated[list, add_messages]

    retrieved_context: list[dict]

    knowledge_points: list[str]

    understanding_gaps: list[str]

    exam_points: list[dict]

    selected_tools: list[str]

    tool_results: list[dict]

    preference_snapshot: str

    final_response: str

    retry_count: int

    pending_tool_calls: list[dict]
    tool_messages: list[dict]
    search_count: int

    exam_files: list[dict]

    tool_rounds: int
    force_final: bool
    draft_text: str

    invalid_citations: list[int]
