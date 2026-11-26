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


async def _insert_file(
    session,
    *,
    user_id: str,
    file_id: uuid.UUID,
    filename: str,
    created_at: datetime,
) -> None:
    await session.execute(
        text(
            "INSERT INTO files "
            "(id, user_id, sha256, original_filename, doc_type, category, "
            " file_path, size, created_at) "
            "VALUES (:id, :user_id, :sha256, :filename, 'docx', 'material', "
            "        '/tmp/contract.docx', 1, :created_at)"
        ),
        {
            "id": file_id,
            "user_id": user_id,
            "sha256": uuid.uuid4().hex + uuid.uuid4().hex,
            "filename": filename,
            "created_at": created_at,
        },
    )


async def _attach_file(
    session,
    *,
    notebook_id: uuid.UUID,
    file_id: uuid.UUID,
    added_at: datetime,
) -> None:
    await session.execute(
        text(
            "INSERT INTO notebook_files (id, notebook_id, file_id, added_at) "
            "VALUES (:id, :notebook_id, :file_id, :added_at)"
        ),
        {
            "id": uuid.uuid4(),
            "notebook_id": notebook_id,
            "file_id": file_id,
            "added_at": added_at,
        },
    )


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
                # 时间由调用方给（主机钟），与 create 用同一个 base：
                # 这条用例验排序，时间戳只要在同一把尺子上就行
                now=base,
            )
            # 最近活动只看 last_message_at；没聊过才回落 updated_at。
            # 置顶那条刻意设成活动最旧：去掉 is_pinned DESC 后它必然掉到最后，
            # 排序用例不会因为「置顶恰好也是最新」而假绿。
            await session.execute(
                text(
                    "UPDATE notebooks SET last_message_at = :t WHERE id = :id"
                ),
                {"t": base - timedelta(hours=10), "id": pinned},
            )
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


@pytest.mark.asyncio
async def test_list_files_sorts_by_added_at_not_insert_order(db):
    """倒序挂两个文件，详情里的文件列表仍按 added_at 正序返回。"""
    user = unique_user("t_nbrepo_files")
    notebook_id = uuid.uuid4()
    late_file, early_file = uuid.uuid4(), uuid.uuid4()
    repo = NotebookRepository()
    try:
        async with db() as session:
            base = _now()
            await repo.create(
                session, notebook_id=notebook_id, user_id=user, title="文件排序", now=base
            )
            await _insert_file(
                session,
                user_id=user,
                file_id=late_file,
                filename="late.docx",
                created_at=base,
            )
            await _insert_file(
                session,
                user_id=user,
                file_id=early_file,
                filename="early.docx",
                created_at=base,
            )
            # 先挂晚的、再挂早的：去掉 ORDER BY nf.added_at 会按插入顺序返回 late, early
            await _attach_file(
                session, notebook_id=notebook_id, file_id=late_file, added_at=base
            )
            await _attach_file(
                session,
                notebook_id=notebook_id,
                file_id=early_file,
                added_at=base - timedelta(hours=1),
            )

            rows = await repo.list_files(session, notebook_id)

        assert [row["title"] for row in rows] == ["early.docx", "late.docx"]
    finally:
        await cleanup_user(db, user)
