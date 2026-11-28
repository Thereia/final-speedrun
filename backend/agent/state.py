from typing import TypedDict, Annotated, Literal, NotRequired
from langgraph.graph.message import add_messages


class AgentState(TypedDict):
    """LangGraph Agent 全局状态

    两处命名与数据模型（ADR-001）对齐：

    - `notebook_id` 取代了 `document_ids`：检索范围由「本轮勾选了哪些文档」
      变成「当前笔记本内的全部文件」，不再由前端传 ID 列表。
    - `conversation_id` 已删除（会话层合并进笔记本）：notebook_id 同时是对话的
      稳定标识、provider 侧按对话区分的请求头取值，以及消息持久化的归属。
      图没有 checkpointer，thread_id 不存在。
    """

    # 用户信息
    user_id: str

    # 本轮对话所属的笔记本（检索范围 + 消息持久化的归属，两者现在是同一个 id）
    notebook_id: str

    # 本轮的检索范围收窄（「只在这些资料里检索」）：None = 不限定（全部已启用
    # 资料），非空 = 只在这些 file_id 里检索。**已经过归属校验**（见
    # services/chat_service.py 的 _resolve_file_scope），节点不再重判。
    # NotRequired：手搭状态的单测没有这一项，语义与 None 相同。
    file_ids: NotRequired[list[str] | None]

    # 本轮的总闸：`time.monotonic()` 域的绝对时刻，由 TurnRunner 在开跑时写入。
    # 节点用它和「本次调用的预算」取小，得到模型调用的 deadline_at。
    # NotRequired：状态还有手工搭出来的调用方（单测、重放脚本），没有这一项时
    # 节点按「就按本次预算算」处理，不该逼所有构造点都填。
    turn_deadline_at: NotRequired[float]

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

    # 本轮冻结的长期偏好快照（Markdown 原文，由 chat_service.prepare 每轮读一次；
    # 空串 = 不注入）。节点只读不写。
    preference_snapshot: str

    # 最终输出
    final_response: str

    # 循环控制：已重试次数（防止无限回溯）
    retry_count: int

    # ---- 生成循环（生成 ↔ 执行工具）----
    # 模型这一轮要求的工具调用；非空时条件边进入工具节点
    pending_tool_calls: list[dict]
    # 累积的 tool 消息（assistant tool_calls + tool 结果），下一轮生成要带上
    tool_messages: list[dict]
    # 已执行的补搜次数（不含预检索），上限见 nodes.MAX_EXTRA_SEARCHES
    search_count: int

    # 本笔记本里可读取的试卷/作业（read_document 用）
    exam_files: list[dict]

    # 工具往返轮数（补搜 + 加工工具），上限见 nodes.MAX_TOOL_ROUNDS
    tool_rounds: int
    # 额度用尽后置真：下一轮生成不再给工具，强制收尾
    force_final: bool
    # 已经流出的正文（跨轮累积；用户看到的与最终入库的必须一致）
    draft_text: str

    # 正文里出现、但不在本轮证据登记簿里的编号（生成后校验，只标记不改写）
    invalid_citations: list[int]
