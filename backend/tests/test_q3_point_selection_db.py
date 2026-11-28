"""Q3 集成验收（施工单 §6.2）：证据只从 `knowledge_point_evidence` 取。

一条用例钉一条验收项，编号照抄施工单：

============  ==========================================================
编号          钉住什么
============  ==========================================================
19            出了题的点，`source_chunk_ids` 就是它的证据块（不是猜的）
20            证据被删（点表行还在）的点不出现在候选里
21            证据只在不勾选的文件里的点不出现在候选里
============  ==========================================================

这一批的共同前提：**点的文件归属与证据都按 `knowledge_point_evidence` 判**。老的
`_support_evidence` 是拿抽样池按 (文件, 节) 现猜的，猜错就是「题面讲这节、证据是
别的节」——#20 / #21 两条正是猜不出来的东西（猜法看不见「这条证据被删了」）。

造数刻意不经过模型：`_seed_points` 直接写点在证据表里的一行，并把提炼状态写成
`ok`（带当前分块指纹），于是 `_seed_file_points` 只做复制、不发提炼请求。#19 需要
一次真的出题，那时才用到出题替身。
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text

from notebook_test_utils import (
    cleanup_user,
    fetch_all,
    make_db,
    requires_db,
    unique_user,
)
from services import file_points_service as file_points_module
from services import point_selection
from test_quiz_q1_acceptance import (
    _Chat,
    _create_set,
    _notebook,
    _run_worker,
    _section_chunks,
    _seed_file,
)

DIM = 2048


def _one_hot(index: int) -> str:
    vector = [0.0] * DIM
    vector[index % DIM] = 1.0
    return "[" + ",".join(repr(value) for value in vector) + "]"


@pytest.fixture
def chat(monkeypatch):
    """出题替身（只在 #19 那条真出题时用到，一条网络请求都不发）。"""
    from services import quiz_generation_service as module

    stub = _Chat()
    monkeypatch.setattr(module, "get_chat_client", lambda: stub)
    return stub


# ==========================================================================
# 造数：直接写「点 + 证据 + 提炼状态」，不经过模型
# ==========================================================================


async def _seed_points(
    db, *, notebook_id: str, file_id: str, points: list[tuple[str, int]]
) -> dict[str, str]:
    """给一份文件造 `(点名, 第几块)` 的点与证据行，返回 `{点名: 点 id}`。

    「第几块」是该文件 `chunk_index` 的序号：证据行指到那一块上，与真实提炼写进去的
    形状一致（一行一个 `(点, 块)`）。
    """
    chunks = await fetch_all(
        db,
        "SELECT id, chunk_index FROM chunks WHERE file_id = :id ORDER BY chunk_index",
        {"id": uuid.UUID(file_id)},
    )
    ids: dict[str, str] = {}
    async with db() as session:
        for name, index in points:
            point_id = uuid.uuid4()
            ids[name] = str(point_id)
            await session.execute(
                text(
                    """
                    INSERT INTO notebook_knowledge_points
                        (id, notebook_id, point_key, name, aliases, created_at)
                    VALUES (:id, :notebook_id, :key, :name, '[]'::jsonb,
                            now() AT TIME ZONE 'UTC')
                    """
                ),
                {
                    "id": point_id,
                    "notebook_id": uuid.UUID(str(notebook_id)),
                    "key": file_points_module._point_key(name),
                    "name": name,
                },
            )
            await session.execute(
                text(
                    """
                    INSERT INTO knowledge_point_evidence
                        (id, point_id, chunk_id, created_at)
                    VALUES (:id, :point_id, :chunk_id, now() AT TIME ZONE 'UTC')
                    """
                ),
                {
                    "id": uuid.uuid4(),
                    "point_id": point_id,
                    "chunk_id": chunks[index]["id"],
                },
            )
        await session.commit()
    return ids


async def _mark_extracted(db, *, notebook_id: str, file_id: str, batches: int = 1) -> None:
    """把这份文件的提炼状态写成 `ok`（指纹与文件现状一致）→ 复制时不再提炼。"""
    async with db() as session:
        fingerprint = await file_points_module._chunk_fingerprint(
            session, uuid.UUID(str(file_id))
        )
        await session.execute(
            text(
                """
                INSERT INTO notebook_knowledge_extractions
                    (notebook_id, file_id, status, extracted_at, batch_total,
                     batch_done, truncated, retry_count, chunks_fingerprint,
                     error_message)
                VALUES (:notebook_id, :file_id, 'ok', now() AT TIME ZONE 'UTC',
                        :batches, :batches, false, 0, :fingerprint, NULL)
                ON CONFLICT (notebook_id, file_id) DO UPDATE
                   SET status = 'ok', batch_total = :batches, batch_done = :batches,
                       chunks_fingerprint = :fingerprint, error_message = NULL
                """
            ),
            {
                "notebook_id": uuid.UUID(str(notebook_id)),
                "file_id": uuid.UUID(str(file_id)),
                "batches": batches,
                "fingerprint": fingerprint,
            },
        )
        await session.commit()


async def _candidates(db, *, set_id: str, notebook_id: str, user: str, file_ids: list[str]):
    from services.quiz_generation_service import QuizGenerationService

    return await QuizGenerationService(session_factory=db)._point_candidates(
        set_id=set_id,
        notebook_id=notebook_id,
        user_id=user,
        file_ids=file_ids,
    )


# ==========================================================================
# 19. 证据从表取
# ==========================================================================


@requires_db
@pytest.mark.asyncio
async def test_19_evidence_comes_from_the_evidence_table(chat):
    """#19 出了题的点，`source_chunk_ids` 就是它在证据表里的那几块。

    判据是**块的 id**：渲染 prompt 用的 evidence 与落库的 `source_chunk_ids` 是同一
    份数据（`_save_quiz` 按下标对齐写），所以这一条同时证明「模型看到的就是这块」。
    老实现（`_support_evidence`）按 (文件, 节) 从抽样池里挑，挑到的块与本点没有登记
    关系，也就无法通过这条断言。
    """
    user = unique_user("t_q3_19")
    async with make_db() as db:
        try:
            notebook_id = await _notebook(db, user, "Q3 证据来源")
            file_id = await _seed_file(
                db,
                user_id=user,
                notebook_id=notebook_id,
                filename="四节讲义.docx",
                chunks=_section_chunks(4),
            )
            seeded = await _seed_points(
                db,
                notebook_id=notebook_id,
                file_id=file_id,
                points=[("死锁的四个必要条件", 0), ("银行家算法", 2), ("信号量", 4), ("管程", 6)],
            )
            await _mark_extracted(db, notebook_id=notebook_id, file_id=file_id)

            created = await _create_set(
                db, notebook_id=notebook_id, user=user, file_ids=[file_id], count=2
            )
            await _run_worker(db, created["id"])

            rows = await fetch_all(
                db,
                """
                SELECT q.source_chunk_ids,
                       kp.point_id::text AS point_id
                  FROM quizzes q
                  JOIN quiz_set_knowledge_points kp ON kp.id = q.knowledge_point_id
                 WHERE q.set_id = :id
                """,
                {"id": uuid.UUID(created["id"])},
            )
            assert len(rows) == 2, rows
            for row in rows:
                assert row["point_id"] in seeded.values(), "题该挂在这四点之一"
                evidence = await fetch_all(
                    db,
                    """
                    SELECT c.id::text AS chunk_id
                      FROM knowledge_point_evidence e
                      JOIN chunks c ON c.id = e.chunk_id
                     WHERE e.point_id = :point_id
                       AND c.file_id = :file_id
                     ORDER BY c.chunk_index, c.id
                    """,
                    {
                        "point_id": uuid.UUID(row["point_id"]),
                        "file_id": uuid.UUID(file_id),
                    },
                )
                expected = [item["chunk_id"] for item in evidence]
                assert row["source_chunk_ids"] == expected, (
                    f"出处不是证据表里那几块：{row['source_chunk_ids']} != {expected}"
                )
        finally:
            await cleanup_user(db, user)


# ==========================================================================
# 20 / 21. 两类点被排除：没有证据、证据不在勾选范围
# ==========================================================================


@requires_db
@pytest.mark.asyncio
async def test_20_points_without_evidence_are_excluded(db):
    """#20 证据被删、点表行还在 → 不进候选（内连接 `JOIN LATERAL … ON true` 的效果）。"""
    user = unique_user("t_q3_20")
    async with make_db() as db:
        try:
            notebook_id = await _notebook(db, user, "Q3 无证据")
            file_id = await _seed_file(
                db, user_id=user, notebook_id=notebook_id, chunks=_section_chunks(3)
            )
            seeded = await _seed_points(
                db,
                notebook_id=notebook_id,
                file_id=file_id,
                points=[("留着证据的点", 0), ("证据被删的点", 2)],
            )
            await _mark_extracted(db, notebook_id=notebook_id, file_id=file_id)

            async with db() as session:
                # 只删证据行：点表那一行还在（GC 是另一条路，这里故意不走）
                await session.execute(
                    text(
                        "DELETE FROM knowledge_point_evidence WHERE point_id = :id"
                    ),
                    {"id": uuid.UUID(seeded["证据被删的点"])},
                )
                await session.commit()
            assert await fetch_all(
                db,
                "SELECT id FROM notebook_knowledge_points WHERE id = :id",
                {"id": uuid.UUID(seeded["证据被删的点"])},
            ), "点表行该还在，否则这条用例验的是级联删除"

            created = await _create_set(
                db, notebook_id=notebook_id, user=user, file_ids=[file_id], count=1
            )
            rows = await _candidates(
                db,
                set_id=created["id"],
                notebook_id=notebook_id,
                user=user,
                file_ids=[file_id],
            )
            names = {row["name"] for row in rows}
            assert names == {"留着证据的点"}, names
        finally:
            await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_21_points_are_filtered_by_the_selected_files(db):
    """#21 点的证据只落在**没勾选**的文件里 → 不进候选（勾了 A 不该出 B 的题）。"""
    user = unique_user("t_q3_21")
    async with make_db() as db:
        try:
            notebook_id = await _notebook(db, user, "Q3 勾选过滤")
            chosen = await _seed_file(
                db, user_id=user, notebook_id=notebook_id, filename="勾选的.docx",
                chunks=_section_chunks(2, prefix="勾-第"),
            )
            other = await _seed_file(
                db, user_id=user, notebook_id=notebook_id, filename="没勾的.docx",
                chunks=_section_chunks(2, prefix="没-第"),
            )
            await _mark_extracted(db, notebook_id=notebook_id, file_id=chosen)
            await _mark_extracted(db, notebook_id=notebook_id, file_id=other)
            await _seed_points(
                db, notebook_id=notebook_id, file_id=chosen,
                points=[("勾选文件里的点", 0)],
            )
            await _seed_points(
                db, notebook_id=notebook_id, file_id=other,
                points=[("没勾文件里的点", 0)],
            )

            created = await _create_set(
                db, notebook_id=notebook_id, user=user, file_ids=[chosen], count=1
            )
            rows = await _candidates(
                db,
                set_id=created["id"],
                notebook_id=notebook_id,
                user=user,
                file_ids=[chosen],
            )
            names = {row["name"] for row in rows}
            assert names == {"勾选文件里的点"}, names
            # 反过来勾另一份，候选也跟着换（证明不是「只出第一份」的巧合）
            rows = await _candidates(
                db,
                set_id=created["id"],
                notebook_id=notebook_id,
                user=user,
                file_ids=[other],
            )
            assert {row["name"] for row in rows} == {"没勾文件里的点"}
        finally:
            await cleanup_user(db, user)
