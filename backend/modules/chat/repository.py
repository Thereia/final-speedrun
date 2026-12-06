
from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta
from typing import Sequence

from sqlalchemy import text

from storage import dialect


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False)


class MessageRepository:


    async def eligible_file_ids(
        self,
        session,
        *,
        notebook_id: uuid.UUID,
        user_id: str,
        file_ids: Sequence[uuid.UUID],
    ) -> list[str]:
        rows = (
            await session.execute(
                text(
                    f"SELECT {dialect.cast('nf.file_id', 'text')} AS file_id "
                    "FROM notebook_files nf "
                    "JOIN files f ON f.id = nf.file_id "
                    "JOIN notebooks n ON n.id = nf.notebook_id "
                    "WHERE nf.notebook_id = :nid "
                    "  AND n.user_id = :user_id "
                    "  AND f.user_id = :user_id "
                    "  AND nf.is_enabled "
                    f"  AND {dialect.any_list('nf.file_id', ':file_ids', cast='uuid')}"
                ),
                {
                    "nid": notebook_id,
                    "user_id": user_id,
                    "file_ids": dialect.any_param(file_ids),
                },
            )
        ).scalars().all()
        return [str(row) for row in rows]

    async def load_history(self, session, notebook_id: uuid.UUID) -> list[dict]:
        rows = (
            await session.execute(
                text(
                    "SELECT role, content, sources, stages, selected_tools, "
                    "file_ids, status, error_code, created_at FROM messages "
                    "WHERE notebook_id = :nid ORDER BY created_at, id"
                ),
                {"nid": notebook_id},
            )
        ).mappings().all()
        return [dict(row) for row in rows]

    async def notebook_messages_for_owner(
        self, session, *, notebook_id: uuid.UUID, user_id: str
    ) -> list[dict]:
        rows = (
            (
                await session.execute(
                    text(
                        "SELECT m.id, m.role, m.content, m.created_at "
                        "FROM messages m "
                        "JOIN notebooks n ON n.id = m.notebook_id "
                        "WHERE m.notebook_id = :nid AND n.user_id = :uid "
                        "ORDER BY m.created_at, m.id"
                    ),
                    {"nid": notebook_id, "uid": user_id},
                )
            )
            .mappings()
            .all()
        )
        return [dict(row) for row in rows]

    async def recent_turns(
        self, session, *, notebook_id: uuid.UUID, status: str, limit: int
    ) -> list[dict]:
        rows = (
            (
                await session.execute(
                    text(
                        "SELECT role, content, selected_tools "
                        "FROM messages "
                        "WHERE notebook_id = :notebook_id AND status = :status "
                        "ORDER BY created_at DESC, id DESC "
                        "LIMIT :limit"
                    ),
                    {"notebook_id": notebook_id, "status": status, "limit": int(limit)},
                )
            )
            .mappings()
            .all()
        )
        return [dict(row) for row in rows]

    async def file_index(self, session, notebook_id: uuid.UUID) -> list[dict]:
        rows = (
            await session.execute(
                text(
                    "SELECT f.original_filename AS name, nf.file_id "
                    "FROM notebook_files nf JOIN files f ON f.id = nf.file_id "
                    "WHERE nf.notebook_id = :nid ORDER BY nf.added_at"
                ),
                {"nid": notebook_id},
            )
        ).mappings().all()
        return [dict(row) for row in rows]


    async def write_turn(
        self,
        session,
        *,
        notebook_id: uuid.UUID,
        answer: str,
        user_message: str | None,
        user_file_ids: list[str] | None,
        sources: list[dict] | None,
        stages: list[str] | None,
        selected_tools: list[str] | None,
        replace_last_assistant: bool,
        status: str,
        error_code: str | None,
        now: datetime,
    ) -> datetime:
        assistant_at = now + timedelta(microseconds=1)

        if user_message is not None:
            await session.execute(
                text(
                    "INSERT INTO messages "
                    "(id, notebook_id, role, content, sources, stages, "
                    "selected_tools, file_ids, created_at) "
                    "VALUES (:id, :nid, 'user', :content, NULL, NULL, NULL, "
                    f"{dialect.cast(':file_ids', 'json')}, :now)"
                ),
                {
                    "id": uuid.uuid4(),
                    "nid": notebook_id,
                    "content": user_message,
                    "file_ids": (
                        _json(user_file_ids) if user_file_ids is not None else None
                    ),
                    "now": now,
                },
            )
        else:
            await session.execute(
                text(
                    "UPDATE messages SET file_ids = "
                    f"{dialect.cast(':file_ids', 'json')} "
                    "WHERE id = ("
                    "SELECT id FROM messages WHERE notebook_id = :nid "
                    "AND role = 'user' "
                    "ORDER BY created_at DESC, id DESC LIMIT 1)"
                ),
                {
                    "nid": notebook_id,
                    "file_ids": (
                        _json(user_file_ids) if user_file_ids is not None else None
                    ),
                },
            )

        if replace_last_assistant:
            await session.execute(
                text(
                    "DELETE FROM messages WHERE id = ("
                    "SELECT id FROM messages WHERE notebook_id = :nid "
                    "AND role = 'assistant' "
                    "ORDER BY created_at DESC, id DESC LIMIT 1)"
                ),
                {"nid": notebook_id},
            )

        await session.execute(
            text(
                "INSERT INTO messages "
                "(id, notebook_id, role, content, sources, stages, "
                "selected_tools, status, error_code, created_at) "
                "VALUES (:id, :nid, 'assistant', :content, "
                f"{dialect.cast(':sources', 'json')}, "
                f"{dialect.cast(':stages', 'json')}, "
                f"{dialect.cast(':selected_tools', 'json')}, "
                ":status, :error_code, :now)"
            ),
            {
                "id": uuid.uuid4(),
                "nid": notebook_id,
                "content": answer,
                "sources": _json(sources) if sources is not None else None,
                "stages": _json(stages) if stages is not None else None,
                "selected_tools": (
                    _json(selected_tools) if selected_tools is not None else None
                ),
                "status": status,
                "error_code": error_code,
                "now": assistant_at,
            },
        )

        return assistant_at


    async def record_run(
        self,
        session,
        *,
        notebook_id: uuid.UUID,
        status: str,
        error_code: str | None,
        attempt_no: int,
        step_count: int,
        message_id: uuid.UUID | None,
        first_token_ms: int | None,
        total_ms: int | None,
        frame_count: int | None,
        now: datetime,
    ) -> None:
        await session.execute(
            text(
                "INSERT INTO generation_runs "
                "(id, notebook_id, message_id, status, error_code, "
                "attempt_no, step_count, first_token_ms, total_ms, frame_count, "
                "created_at) "
                "VALUES (:id, :nid, :mid, :status, :error_code, :attempt_no, "
                ":step_count, :first_token_ms, :total_ms, :frame_count, :now)"
            ),
            {
                "id": uuid.uuid4(),
                "nid": notebook_id,
                "mid": message_id,
                "status": status,
                "error_code": error_code,
                "attempt_no": attempt_no,
                "step_count": step_count,
                "first_token_ms": first_token_ms,
                "total_ms": total_ms,
                "frame_count": frame_count,
                "now": now,
            },
        )
