"""NotebookRepository 契约测试：真实 PostgreSQL。

只守两件对外承诺：列表排序口径、按归属取不到时返回 None（而不是抛错）。
"""

import uuid
from datetime import datetime, timedelta

import pytest
from sqlalchemy import text

from notebook_test_utils import cleanup_user, unique_user
from storage.notebook_repository import NotebookRepository

pytestmark = pytest.mark.integration


def _now() -> datetime:
    return datetime.utcnow()


@pytest.mark.asyncio
async def test_list_for_user_sorts_pinned_then_recent_activity(db):
    user = unique_user("t_nbrepo_sort")
    repo = NotebookRepository()
    pinned = uuid.uuid4()
    recent = uuid.uuid4()
    older = uuid.uuid4()
    try:
        async with db() as session:
            base = _now()
            await repo.create(session, notebook_id=pinned, user_id=user, title="置顶的", now=base)
            await repo.create(session, notebook_id=recent, user_id=user, title="刚聊过的", now=base)
            await repo.create(session, notebook_id=older, user_id=user, title="很久没聊", now=base)
            await repo.update(
                session,
                notebook_id=pinned,
                user_id=user,
                title=None,
                is_pinned=True,
                is_archived=None,
            )
            # 最近活动只看 last_message_at；没聊过才回落 updated_at
            await session.execute(
                text(
                    "UPDATE notebooks SET last_message_at = :t WHERE id = :id"
                ),
                {"t": base - timedelta(hours=1), "id": recent},
            )
            await session.execute(
                text(
                    "UPDATE notebooks SET last_message_at = :t WHERE id = :id"
                ),
                {"t": base - timedelta(hours=5), "id": older},
            )

            rows = await repo.list_for_user(session, user)

        assert [row["title"] for row in rows] == ["置顶的", "刚聊过的", "很久没聊"]
        assert [row["file_count"] for row in rows] == [0, 0, 0]
        assert [row["message_count"] for row in rows] == [0, 0, 0]
    finally:
        await cleanup_user(db, user)


@pytest.mark.asyncio
async def test_get_returns_none_for_missing_or_foreign_notebook(db):
    owner, other = unique_user("t_nbrepo_owner"), unique_user("t_nbrepo_other")
    notebook_id = uuid.uuid4()
    repo = NotebookRepository()
    try:
        async with db() as session:
            await repo.create(
                session,
                notebook_id=notebook_id,
                user_id=owner,
                title="存在的",
                now=_now(),
            )

        async with db() as session:
            assert await repo.get(session, uuid.uuid4(), owner) is None
            assert await repo.get(session, notebook_id, other) is None
            found = await repo.get(session, notebook_id, owner)

        assert found is not None
        assert found["title"] == "存在的"
    finally:
        await cleanup_user(db, owner)
        await cleanup_user(db, other)
