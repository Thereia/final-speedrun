
from typing import Any, Iterable

STAGE_LABELS: dict[str, str] = {
    "retrieve": "检索文档",
    "extract_kp": "提取知识点",
    "analyze_a": "分析（路径 A）",
    "analyze_b": "分析（路径 B）",
    "select_tools": "选择工具",
    "execute_tools": "执行工具",
    "compose": "组织回答",
}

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
    frame: dict[str, Any] = {
        "type": "stage",
        "stage": stage_id,
        "label": STAGE_LABELS[stage_id],
    }
    if detail:
        frame["detail"] = detail
    return frame


def sources(retrieved_context: Iterable[dict]) -> dict[str, Any]:
    return {
        "type": "sources",
        "sources": [
            {
                "number": int(row["number"]) if row.get("number") else None,
                "doc_title": str(row.get("doc_title") or ""),
                "chunk_index": int(row.get("chunk_index") or 0),
                "score": round(float(row.get("score") or 0.0), 4),
                "content": str(row.get("content") or ""),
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
    return {"type": "tool_call", "name": name, "arguments": arguments}


def tool_result(name: str, ok: bool, detail: str) -> dict[str, Any]:
    return {"type": "tool_result", "name": name, "ok": ok, "detail": detail}


def token(text: str) -> dict[str, Any]:
    return {"type": "token", "text": text}


def done(
    *,
    notebook_id: str,
    knowledge_points: Iterable[str] = (),
    selected_tools: Iterable[str] = (),
    invalid_citations: Iterable[int] = (),
) -> dict[str, Any]:
    frame: dict[str, Any] = {
        "type": "done",
        "notebook_id": notebook_id,
        "knowledge_points": list(knowledge_points),
        "selected_tools": list(selected_tools),
    }
    invalid = list(invalid_citations)
    if invalid:
        frame["invalid_citations"] = invalid
    return frame


def error(message: str, code: str | None = None) -> dict[str, Any]:
    frame: dict[str, Any] = {"type": "error", "message": message}
    if code:
        frame["code"] = code
    return frame
