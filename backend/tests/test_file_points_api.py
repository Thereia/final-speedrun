"""`GET /api/notebooks/{id}/files/{file_id}/knowledge-points`（施工单 §5）。

这一层只做三件事：归属校验、把状态原样交出去、**不触发提炼**。所以这里的用例钉的是
「谁能看」和「看到什么状态」，不是清单怎么来的（那在 `test_file_points_service.py`
与 `test_quiz_q2_file_points.py`）。

归属三条与 `GET …/raw` 同口径，一律 404「文件不存在」：笔记本不存在、不是自己的、
文件不在这个笔记本里——不给跨笔记本留存在性探测的信道。
"""

from __future__ import annotations

import uuid
from contextlib import asynccontextmanager

import pytest
from sqlalchemy import text

from notebook_test_utils import (
    cleanup_user,
    headers_for,
    make_client,
    make_db,
    requires_db,
    unique_user,
)
from services import file_points_service as file_points_module

DIM = 2048


def _one_hot(index: int) -> str:
    vector = [0.0] * DIM
    vector[index % DIM] = 1.0
    return "[" + ",".join(repr(value) for value in vector) + "]"


@asynccontextmanager
async def _client(monkeypatch, db, tmp_path):
    """`make_client` 的薄包装：用例只关心 client，不关心另外三个返回值。"""
    async with make_client(monkeypatch, db, tmp_path) as (client, _nb, _files, _stub):
        yield client


async def _seed_notebook(db, user: str, title: str = "Q2 清单") -> str:
    from services.notebook_service import NotebookService

    return (
        await NotebookService(session_factory=db).create(user_id=user, title=title)
    )["notebook_id"]


async def _seed_file(db, *, user_id: str, notebook_id: str, filename: str = "讲义.docx",
                     chunks=()) -> str:
    """建 files + notebook_files + chunks，返回 file_id（与 Q1 验收同一造数）。"""
    file_id = uuid.uuid4()
    async with db() as session:
        await session.execute(
            text(
                """
                INSERT INTO files
                    (id, user_id, sha256, original_filename, doc_type, category,
                     file_path, size, created_at)
                VALUES (:id, :user_id, :sha256, :filename, 'docx', 'material',
                        '/tmp/q2-api.docx', 1, now() AT TIME ZONE 'UTC')
                """
            ),
            {
                "id": file_id,
                "user_id": user_id,
                "sha256": uuid.uuid4().hex + uuid.uuid4().hex,
                "filename": filename,
            },
        )
        await session.execute(
            text(
                """
                INSERT INTO notebook_files
                    (id, notebook_id, file_id, display_name, is_enabled, added_at)
                VALUES (:id, :notebook_id, :file_id, NULL, true,
                        now() AT TIME ZONE 'UTC')
                """
            ),
            {
                "id": uuid.uuid4(),
                "notebook_id": uuid.UUID(str(notebook_id)),
                "file_id": file_id,
            },
        )
        for index, chunk in enumerate(chunks):
            await session.execute(
                text(
                    """
                    INSERT INTO chunks
                        (id, file_id, chunk_index, content, embedding, page_number,
                         section_idx, heading_path, created_at)
                    VALUES (:id, :file_id, :chunk_index, :content,
                            CAST(:embedding AS vector), :page, :section, :heading,
                            now() AT TIME ZONE 'UTC')
                    """
                ),
                {
                    "id": uuid.uuid4(),
                    "file_id": file_id,
                    "chunk_index": index,
                    "content": chunk["content"],
                    "embedding": _one_hot(index),
                    "page": chunk.get("page"),
                    "section": chunk.get("section"),
                    "heading": chunk.get("heading"),
                },
            )
        await session.commit()
    return str(file_id)


async def _seed_points(db, *, file_id: str, notebook_id: str, status: str,
                       truncated: bool = False,
                       batch_total: int = 1, batch_done: int = 1,
                       points=()) -> None:
    """直接写缓存：这条接口是只读的，所以清单本身用手写造数，不经提炼。

    P1 起「清单」= 点表 + 证据表，而 `chapter` / `page` 是从**证据块**推导的
    （`contributions` 取该文件内 `MIN(chunk_index)` 那一块的 `heading_path` /
    `page_number`）。所以每个点都要配一块对应形状的 chunk，不能只写点行——
    只写点行的点在接口里根本不会出现（读侧按证据 join）。
    """
    async with db() as session:
        await session.execute(
            text(
                """
                INSERT INTO notebook_knowledge_extractions
                    (notebook_id, file_id, status, extracted_at, batch_total,
                     batch_done, truncated, retry_count, chunks_fingerprint,
                     error_message)
                VALUES (:notebook_id, :file_id, :status, now(), :total, :done,
                        :truncated, 0, NULL, NULL)
                ON CONFLICT (notebook_id, file_id) DO UPDATE SET
                    status = EXCLUDED.status,
                    batch_total = EXCLUDED.batch_total,
                    batch_done = EXCLUDED.batch_done,
                    truncated = EXCLUDED.truncated
                """
            ),
            {
                "notebook_id": uuid.UUID(str(notebook_id)),
                "file_id": uuid.UUID(file_id),
                "status": status,
                "total": batch_total,
                "done": batch_done,
                "truncated": truncated,
            },
        )
        for order, point in enumerate(points):
            chunk_id = uuid.uuid4()
            await session.execute(
                text(
                    """
                    INSERT INTO chunks
                        (id, file_id, chunk_index, content, embedding, page_number,
                         section_idx, heading_path, created_at)
                    VALUES (:id, :file_id, :chunk_index, :content,
                            CAST(:embedding AS vector), :page, :section, :heading,
                            now() AT TIME ZONE 'UTC')
                    """
                ),
                {
                    "id": chunk_id,
                    "file_id": uuid.UUID(file_id),
                    "chunk_index": 100 + order,
                    "content": f"证据块 {point['point']}",
                    "embedding": _one_hot(order),
                    "page": point.get("page"),
                    "section": point.get("section_idx"),
                    "heading": point.get("chapter"),
                },
            )
            point_id = uuid.uuid4()
            await session.execute(
                text(
                    """
                    INSERT INTO notebook_knowledge_points
                        (id, notebook_id, point_key, name, aliases, created_at)
                    VALUES (:id, :notebook_id, :key, :name, '[]'::jsonb, now())
                    """
                ),
                {
                    "id": point_id,
                    "notebook_id": uuid.UUID(str(notebook_id)),
                    "key": file_points_module._point_key(point["point"]),
                    "name": point["point"],
                },
            )
            await session.execute(
                text(
                    """
                    INSERT INTO knowledge_point_evidence
                        (id, point_id, chunk_id, created_at)
                    VALUES (:id, :point_id, :chunk_id, now())
                    """
                ),
                {"id": uuid.uuid4(), "point_id": point_id, "chunk_id": chunk_id},
            )
        await session.commit()


# ==========================================================================
# 1. 有清单：按文档序返回 point / chapter / page
# ==========================================================================


@requires_db
@pytest.mark.asyncio
async def test_returns_points_with_chapter_and_page(monkeypatch, tmp_path):
    user = unique_user("t_q2_api")
    async with make_db() as db:
        try:
            notebook_id = await _seed_notebook(db, user)
            file_id = await _seed_file(
                db, user_id=user, notebook_id=notebook_id,
                chunks=[{"content": "第3页：正则", "page": 3}],
            )
            await _seed_points(
                db,
                file_id=file_id,
                notebook_id=notebook_id,
                status="ok",
                points=[
                    {"point": "正则表达式", "chapter": "第1章 词法分析", "page": 3},
                    {"point": "DFA 最小化", "chapter": "第1章 词法分析", "page": 9},
                ],
            )

            async with _client(monkeypatch, db, tmp_path) as client:
                response = await client.get(
                    f"/api/notebooks/{notebook_id}/files/{file_id}/knowledge-points",
                    headers=headers_for(user),
                )

            assert response.status_code == 200
            body = response.json()
            assert body["status"] == "ok"
            assert body["truncated"] is False
            # 清单这一层的位置：`point_id` 是笔记本级那一行（参考题按它查），
            # `reference_questions` 只读参考（这套数据里一份试卷都没切过 → 空）
            points = body["points"]
            assert [
                {
                    key: point[key]
                    for key in ("point", "chapter", "page", "shared")
                }
                for point in points
            ] == [
                {
                    "point": "正则表达式",
                    "chapter": "第1章 词法分析",
                    "page": 3,
                    "shared": False,
                },
                {
                    "point": "DFA 最小化",
                    "chapter": "第1章 词法分析",
                    "page": 9,
                    "shared": False,
                },
            ]
            assert all(point["point_id"] for point in points), points
            assert all(point["reference_questions"] == [] for point in points), points
            assert body["batch_total"] == 1
            assert body["batch_done"] == 1
        finally:
            await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_truncated_and_progress_are_passed_through(monkeypatch, tmp_path):
    """`truncated=true`（仅前 10 批）与批次进度原样交出去，前端才有话可说。"""
    user = unique_user("t_q2_api")
    async with make_db() as db:
        try:
            notebook_id = await _seed_notebook(db, user)
            file_id = await _seed_file(
                db, user_id=user, notebook_id=notebook_id,
                chunks=[{"content": "第1页：考点", "page": 1}],
            )
            await _seed_points(
                db,
                file_id=file_id,
                notebook_id=notebook_id,
                status="failed",  # 在途：前端据此显示「正在整理（1/3）」
                truncated=True,
                batch_total=3,
                batch_done=1,
                points=[{"point": "已提炼到的第一条", "page": 1}],
            )

            async with _client(monkeypatch, db, tmp_path) as client:
                body = (await client.get(
                    f"/api/notebooks/{notebook_id}/files/{file_id}/knowledge-points",
                    headers=headers_for(user),
                )).json()

            assert body["truncated"] is True
            assert (body["batch_total"], body["batch_done"]) == (3, 1)
            # 在途时清单是空的：提炼还没跑完，不能拿半份当结果
            assert body["points"] == []
            assert body["status"] == "failed"
        finally:
            await cleanup_user(db, user)


# ==========================================================================
# 2. 状态原样：missing / no_text_layer / empty
# ==========================================================================


@requires_db
@pytest.mark.asyncio
async def test_missing_status_when_never_extracted(monkeypatch, tmp_path):
    """还没提炼过 → `missing` + 空清单，且**不触发**提炼。"""
    user = unique_user("t_q2_api")
    async with make_db() as db:
        try:
            notebook_id = await _seed_notebook(db, user)
            file_id = await _seed_file(
                db, user_id=user, notebook_id=notebook_id,
                chunks=[{"content": "第1页：考点", "page": 1}],
            )

            async with _client(monkeypatch, db, tmp_path) as client:
                body = (await client.get(
                    f"/api/notebooks/{notebook_id}/files/{file_id}/knowledge-points",
                    headers=headers_for(user),
                )).json()

            assert body == {
                "status": "missing",
                "truncated": False,
                "points": [],
                "batch_total": 0,
                "batch_done": 0,
            }
            # 只读：没写任何缓存行
            async with db() as session:
                rows = (
                    await session.execute(
                        text(
                            "SELECT count(*) FROM notebook_knowledge_extractions"
                            " WHERE file_id = :id"
                        ),
                        {"id": uuid.UUID(file_id)},
                    )
                ).scalar()
            assert rows == 0
        finally:
            await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_scanned_file_reports_no_text_layer(monkeypatch, tmp_path):
    """扫描件：`no_text_layer` + 空清单（前端显示「这份资料没有可提取的文字」）。"""
    user = unique_user("t_q2_api")
    async with make_db() as db:
        try:
            notebook_id = await _seed_notebook(db, user)
            file_id = await _seed_file(
                db, user_id=user, notebook_id=notebook_id, filename="扫描件.pdf",
                chunks=[],
            )
            await _seed_points(
                db,
                file_id=file_id,
                notebook_id=notebook_id,
                status="no_text_layer",
                batch_total=0,
                batch_done=0,
            )

            async with _client(monkeypatch, db, tmp_path) as client:
                body = (await client.get(
                    f"/api/notebooks/{notebook_id}/files/{file_id}/knowledge-points",
                    headers=headers_for(user),
                )).json()

            assert body["status"] == "no_text_layer"
            assert body["points"] == []
        finally:
            await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_ok_status_with_zero_rows_is_not_reported_as_ok(monkeypatch, tmp_path):
    """7c 的读侧：`status='ok'` 但 0 行 → 报 `empty`，不把残留演成成功。"""
    user = unique_user("t_q2_api")
    async with make_db() as db:
        try:
            notebook_id = await _seed_notebook(db, user)
            file_id = await _seed_file(
                db, user_id=user, notebook_id=notebook_id,
                chunks=[{"content": "第1页：考点", "page": 1}],
            )
            await _seed_points(
                db, file_id=file_id, notebook_id=notebook_id, status="ok", points=[]
            )

            async with _client(monkeypatch, db, tmp_path) as client:
                body = (await client.get(
                    f"/api/notebooks/{notebook_id}/files/{file_id}/knowledge-points",
                    headers=headers_for(user),
                )).json()

            assert body["status"] == "empty"
            assert body["points"] == []
        finally:
            await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_shared_point_is_marked_on_both_files(monkeypatch, tmp_path):
    """同一个概念被两份文件证据支撑 → 两条都标 `shared=true`（施工单 §4）。

    `shared` 回答的是「答这道题需要另一份资料吗」，所以**两边都标**：
    从 A 的视角看它也被 B 讲，从 B 的视角看它也被 A 讲。只有一边标等于在说
    「这个概念属于 A」——恰恰是 P1 要取消的那种归属。
    """
    user = unique_user("t_p1_shared")
    async with make_db() as db:
        try:
            notebook_id = await _seed_notebook(db, user)
            first = await _seed_file(
                db, user_id=user, notebook_id=notebook_id, filename="课件A.docx",
                chunks=[{"content": "A 讲死锁", "page": 1}],
            )
            second = await _seed_file(
                db, user_id=user, notebook_id=notebook_id, filename="课件B.docx",
                chunks=[{"content": "B 也讲死锁", "page": 2}],
            )
            point_id = uuid.uuid4()
            async with db() as session:
                await session.execute(
                    text(
                        """
                        INSERT INTO notebook_knowledge_points
                            (id, notebook_id, point_key, name, aliases, created_at)
                        VALUES (:id, :notebook_id, '死锁', '死锁', '[]'::jsonb, now())
                        """
                    ),
                    {"id": point_id, "notebook_id": uuid.UUID(notebook_id)},
                )
                # 两份文件各给一条证据，各自带自己的页与章节
                for file_id, page, heading in ((first, 1, "第1章"), (second, 2, "第2章")):
                    chunk_id = uuid.uuid4()
                    await session.execute(
                        text(
                            """
                            INSERT INTO chunks
                                (id, file_id, chunk_index, content, embedding,
                                 page_number, section_idx, heading_path, created_at)
                            VALUES (:id, :file_id, 0, '死锁', CAST(:embedding AS vector),
                                    :page, NULL, :heading, now() AT TIME ZONE 'UTC')
                            """
                        ),
                        {
                            "id": chunk_id,
                            "file_id": uuid.UUID(file_id),
                            "embedding": _one_hot(page),
                            "page": page,
                            "heading": heading,
                        },
                    )
                    await session.execute(
                        text(
                            """
                            INSERT INTO knowledge_point_evidence
                                (id, point_id, chunk_id, created_at)
                            VALUES (:id, :point_id, :chunk_id, now())
                            """
                        ),
                        {"id": uuid.uuid4(), "point_id": point_id, "chunk_id": chunk_id},
                    )
                    await session.execute(
                        text(
                            """
                            INSERT INTO notebook_knowledge_extractions
                                (notebook_id, file_id, status, extracted_at, batch_total,
                                 batch_done, truncated, retry_count,
                                 chunks_fingerprint, error_message)
                            VALUES (:notebook_id, :file_id, 'ok', now(), 1, 1, false, 0,
                                    NULL, NULL)
                            """
                        ),
                        {
                            "notebook_id": uuid.UUID(notebook_id),
                            "file_id": uuid.UUID(file_id),
                        },
                    )
                await session.commit()

            async with _client(monkeypatch, db, tmp_path) as client:
                bodies = []
                for file_id in (first, second):
                    bodies.append(
                        (
                            await client.get(
                                f"/api/notebooks/{notebook_id}/files/{file_id}"
                                "/knowledge-points",
                                headers=headers_for(user),
                            )
                        ).json()
                    )

            # 两边各看到一条「死锁」，都标 shared=true，但各自的页码/章节是自己的
            assert [
                [
                    {
                        key: point[key]
                        for key in ("point", "chapter", "page", "shared")
                    }
                    for point in body["points"]
                ]
                for body in bodies
            ] == [
                [{"point": "死锁", "chapter": "第1章", "page": 1, "shared": True}],
                [{"point": "死锁", "chapter": "第2章", "page": 2, "shared": True}],
            ]
        finally:
            await cleanup_user(db, user)


# ==========================================================================
# 3. 归属：三条一律 404（与 GET …/raw 同口径）
# ==========================================================================


@requires_db
@pytest.mark.asyncio
async def test_other_users_notebook_is_404(monkeypatch, tmp_path):
    owner = unique_user("t_q2_own")
    intruder = unique_user("t_q2_int")
    async with make_db() as db:
        try:
            notebook_id = await _seed_notebook(db, owner)
            file_id = await _seed_file(
                db, user_id=owner, notebook_id=notebook_id,
                chunks=[{"content": "第1页：考点", "page": 1}],
            )
            await _seed_points(
                db,
                file_id=file_id,
                notebook_id=notebook_id,
                status="ok",
                points=[{"point": "秘密考点", "page": 1}],
            )

            async with _client(monkeypatch, db, tmp_path) as client:
                response = await client.get(
                    f"/api/notebooks/{notebook_id}/files/{file_id}/knowledge-points",
                    headers=headers_for(intruder),
                )

            assert response.status_code == 404
            assert "秘密考点" not in response.text
        finally:
            await cleanup_user(db, owner)
            await cleanup_user(db, intruder)


@requires_db
@pytest.mark.asyncio
async def test_file_from_another_notebook_is_404(monkeypatch, tmp_path):
    """文件在库里、也在自己的另一个笔记本里，但不在这一个 → 404（不给探测信道）。"""
    user = unique_user("t_q2_cross")
    async with make_db() as db:
        try:
            mine = await _seed_notebook(db, user, "有它的笔记本")
            other = await _seed_notebook(db, user, "别的笔记本")
            file_id = await _seed_file(
                db, user_id=user, notebook_id=mine,
                chunks=[{"content": "第1页：考点", "page": 1}],
            )
            await _seed_points(
                db,
                file_id=file_id,
                notebook_id=mine,
                status="ok",
                points=[{"point": "考点", "page": 1}],
            )

            async with _client(monkeypatch, db, tmp_path) as client:
                response = await client.get(
                    f"/api/notebooks/{other}/files/{file_id}/knowledge-points",
                    headers=headers_for(user),
                )

            assert response.status_code == 404
        finally:
            await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_unknown_notebook_and_bad_uuid_are_404(monkeypatch, tmp_path):
    user = unique_user("t_q2_404")
    async with make_db() as db:
        try:
            async with _client(monkeypatch, db, tmp_path) as client:
                headers = headers_for(user)

                assert (await client.get(
                    f"/api/notebooks/{uuid.uuid4()}/files/{uuid.uuid4()}/knowledge-points",
                    headers=headers,
                )).status_code == 404
                # 不是 UUID 的 id 与「不存在」同义，不能 500 泄露内部格式
                assert (await client.get(
                    "/api/notebooks/not-a-uuid/files/not-a-uuid/knowledge-points",
                    headers=headers,
                )).status_code == 404
        finally:
            await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_requires_authentication(monkeypatch, tmp_path):
    user = unique_user("t_q2_anon")
    async with make_db() as db:
        try:
            notebook_id = await _seed_notebook(db, user)
            file_id = await _seed_file(
                db, user_id=user, notebook_id=notebook_id,
                chunks=[{"content": "第1页：考点", "page": 1}],
            )

            async with _client(monkeypatch, db, tmp_path) as client:
                response = await client.get(
                    f"/api/notebooks/{notebook_id}/files/{file_id}/knowledge-points",
                    headers={"Authorization": ""},
                )

            assert response.status_code == 401
        finally:
            await cleanup_user(db, user)
