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
    {"type": "sources", "sources": [{"doc_title", "chunk_index", "score", "content", "file_id", "page_number"}]}
    {"type": "tool_call",   "name": "search_evidence", "arguments": {"query": "..."}}
    {"type": "tool_result", "name": "search_evidence", "ok": true, "detail": "新增 2 段"}
    {"type": "token",   "text": "时间片"}
    {"type": "done",    "notebook_id": "...", "knowledge_points": [...], "selected_tools": [...]}
    {"type": "error",   "message": "...", "code": "upstream_error"}   # code 可选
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
# 前四个字段让前端说清"这条回答引用了哪一段"（标题、片序号、相似度、正文）；
# 后两个是「原文定位」的地基：file_id 配 GET /notebooks/{nid}/files/{fid}/raw
# 取回原文件，page_number 决定翻到第几页。DOCX 没有页概念，page_number 如实给
# null（不要填 0/1，前端据此判断"这个来源只能整篇打开"）。
SOURCE_FIELDS = (
    "number",
    "doc_title",
    "chunk_index",
    "score",
    "content",
    "file_id",
    "page_number",
)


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
    """引用来源帧：把检索结果映射成前端认的六个字段。

    file_id / page_number 缺失时一律给 None：空串会被调用方当真值拼出
    `/files//raw`，而 0 会被当成第一页——把"不知道"伪装成一个有效值都是错的。
    """
    return {
        "type": "sources",
        "sources": [
            {
                # 证据编号：写回答时用它标 [n]，前端用它把角标连到片段
                "number": int(row["number"]) if row.get("number") else None,
                "doc_title": str(row.get("doc_title") or ""),
                "chunk_index": int(row.get("chunk_index") or 0),
                "score": round(float(row.get("score") or 0.0), 4),
                "content": str(row.get("content") or ""),
                # 空串同样折成 None：它不可能是合法 file_id，留着只会被拼成 /files//raw
                "file_id": str(row["file_id"]) if row.get("file_id") else None,
                "page_number": (
                    int(row["page_number"])
                    if row.get("page_number") is not None
                    else None
                ),
            }
            for row in retrieved_context
        ],
    }


def tool_call(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """工具调用帧：模型决定调用某个工具（参数只放可展示的部分）。"""
    return {"type": "tool_call", "name": name, "arguments": arguments}


def tool_result(name: str, ok: bool, detail: str) -> dict[str, Any]:
    """工具结果帧：前端据此显示「检索完成 / 检索失败，用了 N 段」。"""
    return {"type": "tool_result", "name": name, "ok": ok, "detail": detail}


def token(text: str) -> dict[str, Any]:
    """增量文本帧：拼接顺序即最终答案顺序。"""
    return {"type": "token", "text": text}


def done(
    *,
    notebook_id: str,
    knowledge_points: Iterable[str] = (),
    selected_tools: Iterable[str] = (),
    invalid_citations: Iterable[int] = (),
) -> dict[str, Any]:
    """收尾帧：告诉前端这轮更新了哪个笔记本、抽到了哪些知识点、跑了哪些工具。

    字段名是 notebook_id（不是早期的 session_id / conversation_id）：会话层已合并
    进笔记本，前端拿它去拉本笔记本的历史消息。
    """
    frame: dict[str, Any] = {
        "type": "done",
        "notebook_id": notebook_id,
        "knowledge_points": list(knowledge_points),
        "selected_tools": list(selected_tools),
    }
    # 越界引用只标记、不改写正文；没有就不带这个键，保持旧契约干净
    invalid = list(invalid_citations)
    if invalid:
        frame["invalid_citations"] = invalid
    return frame


def error(message: str, code: str | None = None) -> dict[str, Any]:
    """错误帧：流已经打开之后出错只能走这里，不能靠断开连接表达失败。

    code 是可选的失败分类（upstream_error / upstream_timeout / internal，见
    agent/failures.py）：前端据此选提示与重试策略。旧前端忽略新字段即可照常
    显示 message，所以缺省时不写这个键，而不是写 null。
    """
    frame: dict[str, Any] = {"type": "error", "message": message}
    if code:
        frame["code"] = code
    return frame
