from typing import TypedDict, Annotated, Literal
from langgraph.graph.message import add_messages


class AgentState(TypedDict):
    """LangGraph Agent 全局状态"""

    # 用户信息
    user_id: str
    session_id: str

    # 学习路径：A 理解驱动 / B 应试驱动 / C 日常学习
    learning_path: Literal["A", "B", "C"]

    # 限定检索的文档 ID，None = 全量检索
    document_ids: list[str] | None

    # 对话消息列表（add_messages 自动合并追加）
    messages: Annotated[list, add_messages]

    # 检索到的文档上下文
    retrieved_context: list[dict]

    # 当前处理的知识点列表
    knowledge_points: list[str]

    # 识别出的理解障碍（路径 A）
    understanding_gaps: list[str]

    # 识别出的考点（路径 B）
    exam_points: list[dict]

    # 当前选用的工具名称
    selected_tools: list[str]

    # 工具执行结果
    tool_results: list[dict]

    # 用户偏好配置（从 PreferenceManager 加载）
    user_preference: dict

    # 最终输出
    final_response: str

    # 循环控制：已重试次数（防止无限回溯）
    retry_count: int
