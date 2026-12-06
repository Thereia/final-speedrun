
from __future__ import annotations

from sqlalchemy import text

FILE_PATHS_SQL = "SELECT id, file_path FROM files WHERE user_id = :username"

MESSAGES_SQL = (
    "DELETE FROM messages WHERE notebook_id IN ("
    "  SELECT id FROM notebooks WHERE user_id = :username"
    ")"
)
GENERATION_RUNS_SQL = (
    "DELETE FROM generation_runs WHERE notebook_id IN ("
    "  SELECT id FROM notebooks WHERE user_id = :username"
    ")"
)
NOTEBOOK_FILES_SQL = (
    "DELETE FROM notebook_files WHERE notebook_id IN ("
    "  SELECT id FROM notebooks WHERE user_id = :username"
    ")"
)

CHUNKS_SQL = (
    "DELETE FROM chunks WHERE file_id IN ("
    "  SELECT id FROM files WHERE user_id = :username"
    ")"
)

PAGE_IMAGES_SQL = (
    "DELETE FROM page_images WHERE file_id IN ("
    "  SELECT id FROM files WHERE user_id = :username"
    ")"
)

FILES_SQL = "DELETE FROM files WHERE user_id = :username"
NOTEBOOKS_SQL = "DELETE FROM notebooks WHERE user_id = :username"

PREFERENCE_REVIEW_STATE_SQL = (
    "DELETE FROM preference_review_state WHERE user_id = :username"
)
PREFERENCE_DOCS_SQL = "DELETE FROM preference_docs WHERE user_id = :username"

USERS_SQL = "DELETE FROM users WHERE username = :username"


class UserRepository:

    async def delete_account(self, session, username: str) -> list[str]:
        file_rows = (
            await session.execute(text(FILE_PATHS_SQL), {"username": username})
        ).all()
        file_paths = [row[1] for row in file_rows]

        params = {"username": username}

        await session.execute(text(MESSAGES_SQL), params)
        await session.execute(text(GENERATION_RUNS_SQL), params)
        await session.execute(text(NOTEBOOK_FILES_SQL), params)
        await session.execute(text(CHUNKS_SQL), params)
        await session.execute(text(PAGE_IMAGES_SQL), params)
        await session.execute(text(FILES_SQL), params)
        await session.execute(text(NOTEBOOKS_SQL), params)
        await session.execute(text(PREFERENCE_REVIEW_STATE_SQL), params)
        await session.execute(text(PREFERENCE_DOCS_SQL), params)
        await session.execute(text(USERS_SQL), params)

        return file_paths
