
from __future__ import annotations

import uuid

from modules.exam.repository import ExamRepository

REFERENCE_LIMIT = 3

_repository = ExamRepository()


def _uuid_or_none(value: object) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value))
    except (ValueError, AttributeError, TypeError):
        return None


async def reference_questions(
    session, *, notebook_id: str, point_ids: list[str]
) -> dict[str, list[dict]]:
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
