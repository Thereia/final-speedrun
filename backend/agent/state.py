from typing import TypedDict, Annotated, Literal
from langgraph.graph.message import add_messages


class AgentState(TypedDict):
    """LangGraph Agent 全局状态

    两处命名与数据模型（ADR-001）对齐：

    - `notebook_id` 取代了 `document_ids`：检索范围由「本轮勾选了哪些文档」
      变成「当前笔记本内的全部文件」，不再由前端传 ID 列表。
    - `conversation_id` 取代了 `session_id`：它同时是会话表主键、provider 侧
      按对话区分的请求头取值，以及（改造前）LangGraph 的 thread_id。现在图没有
      checkpointer，thread_id 不再存在，这里只作为「同一会话的稳定标识」使用。
    """

    # 用户信息
    user_id: str

    # 本轮对话所属的笔记本（检索范围）与会话（消息持久化的归属）
    notebook_id: str
    conversation_id: str

    # 学习路径：A 理解驱动 / B 应试驱动 / C 日常学习
    learning_path: Literal["A", "B", "C"]

    # 对话消息列表：进入图时是从 messages 表重建的历史 + 本轮提问。
    # 图的末尾（compose）再把本轮回答追加成 AIMessage 供本轮后续节点使用。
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
