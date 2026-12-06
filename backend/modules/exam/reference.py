"""知识点的「参考题」：这个点以前考过什么（S5）。

## 一句话

试卷不再是出题来源，它切成题之后只做一件事：**挂到知识点上，标明这个点以前考过
哪几道真题**。只读，不参与生成。

## 这一层的两个坑

1. **id 不是同一个东西**。调用方手里的「知识点」是 `notebook_knowledge_points.id`，
   而题目证据行 `knowledge_point_evidence.point_id` 指的正是它；
   `quiz_set_knowledge_points.id`（套卡里的那一行）是**另一个 id**。传错恒 0 行、
   不报错、静默空——S5 的施工单第一版就是这么错的（`WHERE e.point_id = :set_row_id`）。
   所以这里只接 `notebook_knowledge_points.id`。
2. **列表不带 `stem` / `answer`**。40 个点 × 3 道 = 120 条，题干与答案都是 text（答案
   还会是跨页拼接的整段），带上就是几十 KB。列表只要「第几题、第几问、哪一页、哪份
   卷」——原型里那句「真题 2024 第 3 题(2)」正好只要这些。要看题干时再单独取。

## 一条 SQL

`ROW_NUMBER() OVER (PARTITION BY point_id ...)` + `rn <= 3`：一个点的上限在库里裁，
不是把该卷所有题都捞回 Python 再切。N 个点仍然只有一条查询。

SQL 在 `storage/exam_repository.py`（`reference_questions`）；这里只做 id 的边界校验、
按点分组与对外形状。
"""

from __future__ import annotations

import uuid

from modules.exam.repository import ExamRepository

# 每个知识点最多给几道参考题：3 道够说明「这个点考过什么」，再多就把详情页撑长
REFERENCE_LIMIT = 3

# 无状态（每条语句都收调用方的 session），一个实例够用
_repository = ExamRepository()


def _uuid_or_none(value: object) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value))
    except (ValueError, AttributeError, TypeError):
        return None


async def reference_questions(
    session, *, notebook_id: str, point_ids: list[str]
) -> dict[str, list[dict]]:
    """`{point_id: [{number, sub_number, page_from, file_name}, ...]}`（每个点最多 3 条）。

    Args:
        session: 调用方的事务。本函数只读，不提交。
        notebook_id: 用来取「这份卷在本笔记本里叫什么」（`notebook_files.display_name`
            优先，没有才用原始文件名）；同一份文件在两本笔记本里可以是两个名字。
        point_ids: `notebook_knowledge_points.id` 列表。空列表直接返回 `{}`（不发 SQL）。

    Returns:
        只有**有参考题**的点出现在结果里；调用方用 `.get(point_id, [])`。
    """
    nid = _uuid_or_none(notebook_id)
    ids = [str(point_id) for point_id in point_ids if _uuid_or_none(point_id)]
    if nid is None or not ids:
        return {}

    rows = await _repository.reference_questions(
        session, notebook_id=nid, point_ids=ids, limit=REFERENCE_LIMIT
    )

    grouped: dict[str, list[dict]] = {}
    for row in rows:
        grouped.setdefault(row["point_id"], []).append(
            {
                "number": int(row["number"]),
                "sub_number": int(row["sub_number"]),
                "page_from": int(row["page_from"]) if row["page_from"] is not None else None,
                "file_name": row["file_name"],
            }
        )
    return grouped
