
from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import text


class PreferenceRepository:


    async def document_content(self, session, user_id: str) -> str | None:
        return (
            await session.execute(
                text("SELECT content FROM preference_docs WHERE user_id = :uid"),
                {"uid": user_id},
            )
        ).scalar()

    async def review_cursor(
        self, session, *, user_id: str, notebook_id: uuid.UUID
    ) -> dict | None:
        row = (
            (
                await session.execute(
                    text(
                        "SELECT reviewed_through_message_id, "
                        "reviewed_through_created_at FROM preference_review_state "
                        "WHERE user_id = :uid AND notebook_id = :nid"
                    ),
                    {"uid": user_id, "nid": notebook_id},
                )
            )
            .mappings()
            .first()
        )
        return dict(row) if row is not None else None


    async def write_document_and_cursor(
        self,
        session,
        *,
        user_id: str,
        notebook_id: uuid.UUID,
        content: str,
        message_id: uuid.UUID,
        reviewed_at: datetime,
        updated_at: datetime,
    ) -> bool:
        version = (
            await session.execute(
                text("SELECT version FROM preference_docs WHERE user_id = :uid"),
                {"uid": user_id},
            )
        ).scalar()

        if version is None:
            await session.execute(
                text(
                    "INSERT INTO preference_docs "
                    "(user_id, content, version, updated_at) "
                    "VALUES (:uid, :content, 1, :now)"
                ),
                {"uid": user_id, "content": content, "now": updated_at},
            )
        else:
            updated = await session.execute(
                text(
                    "UPDATE preference_docs "
                    "SET content = :content, version = version + 1, "
                    "updated_at = :now "
                    "WHERE user_id = :uid AND version = :expected"
                ),
                {
                    "uid": user_id,
                    "content": content,
                    "now": updated_at,
                    "expected": version,
                },
            )
            if updated.rowcount != 1:
                return False

        await session.execute(
            text(
                "INSERT INTO preference_review_state "
                "(user_id, notebook_id, reviewed_through_message_id, "
                "reviewed_through_created_at, updated_at) "
                "VALUES (:uid, :nid, :mid, :at, :now) "
                "ON CONFLICT (user_id, notebook_id) DO UPDATE SET "
                "reviewed_through_message_id = "
                "EXCLUDED.reviewed_through_message_id, "
                "reviewed_through_created_at = "
                "EXCLUDED.reviewed_through_created_at, "
                "updated_at = EXCLUDED.updated_at"
            ),
            {
                "uid": user_id,
                "nid": notebook_id,
                "mid": message_id,
                "at": reviewed_at,
                "now": updated_at,
            },
        )
        return True
