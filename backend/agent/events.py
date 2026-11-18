"""对话事件契约。

这是"一次对话产生了什么"的唯一形状定义处：

    节点（agent/）用 StreamWriter 写出来
        ↓
    服务层（services/chat_service.py）原样转发
        ↓
    api/chat.py 把每帧编码成一行 `data: <json>`

三方看的是同一份契约，不在任何一处临时拼字段——否则前端要么解析不了，
要么得为两个端点各写一套解析。

帧形状（每帧必有 type）：

    {"type": "stage",   "stage": "retrieve", "label": "检索文档"}
    {"type": "sources", "sources": [{"doc_title", "chunk_index", "score", "content"}]}
    {"type": "token",   "text": "时间片"}
    {"type": "done",    "conversation_id": "...", "knowledge_points": [...], "selected_tools": [...]}
    {"type": "error",   "message": "..."}
"""

from typing import Any, Iterable

# 阶段 id → 中文 label。
#
# id 是给程序判断用的稳定标识（前端要按 id 决定进度条走到哪一格），
# label 是给人看的一句话。改文案只动这里，不用翻节点。
STAGE_LABELS: dict[str, str] = {
    "load_context": "加载偏好",
    "retrieve": "检索文档",
    "extract_kp": "提取知识点",
    "analyze_a": "分析（路径 A）",
    "analyze_b": "分析（路径 B）",
    "select_tools": "选择工具",
    "execute_tools": "执行工具",
    "compose": "组织回答",
}

# 检索结果 → sources 帧的字段映射。
#
# 只挑这四个字段：前端展示"这条回答引用了哪一段"，需要标题、片序号、相似度和
# 片段正文；page_number 之类的元数据留在图状态里，不占线宽。
SOURCE_FIELDS = ("doc_title", "chunk_index", "score", "content")


def stage(stage_id: str, detail: str | None = None) -> dict[str, Any]:
    """阶段推进帧。stage_id 必须在 STAGE_LABELS 里，拼错会在这里立刻炸掉。

    detail 是可选的**真实数据**摘要（「基于 3 段检索结果」「选用 3 个工具」）。
    只给 label 的话，界面上的「本轮流程」永远只有六个固定词，用户看不出
    agent 到底拿到了什么、做了什么决策。
    """
    frame: dict[str, Any] = {
        "type": "stage",
        "stage": stage_id,
        "label": STAGE_LABELS[stage_id],
    }
    if detail:
        frame["detail"] = detail
    return frame


def sources(retrieved_context: Iterable[dict]) -> dict[str, Any]:
    """引用来源帧：把检索结果映射成前端认的四个字段。"""
    return {
        "type": "sources",
        "sources": [
            {
                "doc_title": str(row.get("doc_title") or ""),
                "chunk_index": int(row.get("chunk_index") or 0),
                "score": round(float(row.get("score") or 0.0), 4),
                "content": str(row.get("content") or ""),
            }
            for row in retrieved_context
        ],
    }


def token(text: str) -> dict[str, Any]:
    """增量文本帧：拼接顺序即最终答案顺序。"""
    return {"type": "token", "text": text}


def done(
    *,
    conversation_id: str,
    knowledge_points: Iterable[str] = (),
    selected_tools: Iterable[str] = (),
) -> dict[str, Any]:
    """收尾帧：告诉前端这轮用哪个会话续聊、抽到了哪些知识点、跑了哪些工具。

    字段名是 conversation_id（不是早期的 session_id）：会话现在有实体、有主键，
    前端拿它去拉历史消息。
    """
    return {
        "type": "done",
        "conversation_id": conversation_id,
        "knowledge_points": list(knowledge_points),
        "selected_tools": list(selected_tools),
    }


def error(message: str) -> dict[str, Any]:
    """错误帧：流已经打开之后出错只能走这里，不能靠断开连接表达失败。"""
    return {"type": "error", "message": message}
