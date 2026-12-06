"""笔记本 / 文件 API 与 001 迁移的集成测试（真实 PostgreSQL）。

为什么用真实库：内容寻址去重靠 UNIQUE(user_id, sha256)，引用计数靠
SQL 计数与 ON DELETE CASCADE，假 session 顶替会把被测语义一起顶掉。
数据库不可达时整个模块 skip，不拖累其他测试。

运行：
    cd backend
    .venv\\Scripts\\python.exe -m pytest tests/test_notebooks_api.py -v
"""

import importlib.util
import json
import uuid
from pathlib import Path

import pytest

from notebook_test_utils import (
    BACKEND_ROOT,
    cleanup_user,
    db_available,
    docx_bytes,
    execute,
    fetch_all,
    fetch_scalar,
    headers_for,
    make_client,
    make_db,
    unique_user,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
    not db_available(), reason="需要真实 PostgreSQL（本测试验证唯一约束/级联/迁移 SQL）"
)]

MIGRATION_PATH = BACKEND_ROOT / "migrations" / "001_notebooks.py"


def _load_migration():
    import sys

    module_name = "migration_001_notebooks"
    spec = importlib.util.spec_from_file_location(module_name, MIGRATION_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    # dataclass 需要能从 sys.modules 找到模块本身，先注册再执行
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


async def _create_notebook(client, headers, title="操作系统复习") -> str:
    resp = await client.post("/api/notebooks", json={"title": title}, headers=headers)
    assert resp.status_code == 200, resp.text
    return resp.json()["notebook_id"]


async def _upload(client, notebook_id, headers, filename="os-ch3.docx"):
    return await client.post(
        f"/api/notebooks/{notebook_id}/files",
        headers=headers,
        files={
            "file": (
                filename,
                docx_bytes(),
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
    )


# --------------------------------------------------------------------------
# 建表
# --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_create_all_is_idempotent_and_creates_six_tables():
    """验收 1：六张表建好，重跑建表逻辑幂等不报错。

    ADR-001 的六张表之外，migration 008 的 generation_runs 也要能从
    create_all 这条路建出来（新库不走迁移，两条路必须给出同一套表）。
    """
    from storage.database import Base
    from storage.models import (
        Chunk,
        DocumentFile,
        GenerationRun,
        Message,
        Notebook,
        NotebookFile,
    )

    async with make_db() as db:
        async with db() as session:
            connection = await session.connection()
            await connection.run_sync(Base.metadata.create_all)
        async with db() as session:
            connection = await session.connection()
            await connection.run_sync(Base.metadata.create_all)  # 第二次不报错

        tables = {
            row["tablename"]
            for row in await fetch_all(
                db, "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"
            )
        }
        assert {
            Notebook.__tablename__,
            DocumentFile.__tablename__,
            Chunk.__tablename__,
            NotebookFile.__tablename__,
            Message.__tablename__,
            GenerationRun.__tablename__,
        } <= tables
        # 会话层已合并：conversations 表不许再出现（兼容期也不行）
        assert "conversations" not in tables


# --------------------------------------------------------------------------
# 笔记本 CRUD
# --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_notebook_crud(monkeypatch, tmp_path):
    user = unique_user()
    async with make_db() as db:
        try:
            async with make_client(monkeypatch, db, tmp_path / "store") as (
                client,
                _nb,
                _fs,
                _stub,
            ):
                headers = headers_for(user)

                created = await client.post(
                    "/api/notebooks", json={"title": "操作系统复习"}, headers=headers
                )
                assert created.status_code == 200, created.text
                body = created.json()
                notebook_id = body["notebook_id"]
                assert body["title"] == "操作系统复习"
                assert body["file_count"] == 0
                assert body["created_at"]

                listed = await client.get("/api/notebooks", headers=headers)
                assert listed.status_code == 200
                assert [n["notebook_id"] for n in listed.json()["notebooks"]] == [
                    notebook_id
                ]

                detail = await client.get(
                    f"/api/notebooks/{notebook_id}", headers=headers
                )
                assert detail.status_code == 200
                assert detail.json()["files"] == []

                renamed = await client.patch(
                    f"/api/notebooks/{notebook_id}",
                    json={"title": "内存管理"},
                    headers=headers,
                )
                assert renamed.status_code == 200, renamed.text
                assert renamed.json()["title"] == "内存管理"

                deleted = await client.delete(
                    f"/api/notebooks/{notebook_id}", headers=headers
                )
                assert deleted.status_code == 204

                missing = await client.get(
                    f"/api/notebooks/{notebook_id}", headers=headers
                )
                assert missing.status_code == 404
                assert missing.json()["code"] == 404
                assert missing.json()["trace_id"] == missing.headers["X-Trace-Id"]
        finally:
            await cleanup_user(db, user)


@pytest.mark.asyncio
async def test_notebook_ownership_and_missing_are_both_404(monkeypatch, tmp_path):
    """归属只有一个口径：不是我的 = 不存在。越权与缺失都走 404 的同一 envelope。

    不区分 403/404 是刻意的：一旦两者不同形，任意 notebook_id 就成了一条
    「这个 id 存不存在」的探测信道。
    """
    owner, intruder = unique_user("t_nb_owner"), unique_user("t_nb_intruder")
    async with make_db() as db:
        try:
            async with make_client(monkeypatch, db, tmp_path / "store") as (
                client,
                _nb,
                _fs,
                _stub,
            ):
                owner_headers = headers_for(owner)
                intruder_headers = headers_for(intruder)
                notebook_id = await _create_notebook(client, owner_headers)

                for method, path, kwargs in [
                    ("get", f"/api/notebooks/{notebook_id}", {}),
                    ("patch", f"/api/notebooks/{notebook_id}", {"json": {"title": "x"}}),
                    ("delete", f"/api/notebooks/{notebook_id}", {}),
                ]:
                    resp = await getattr(client, method)(
                        path, headers=intruder_headers, **kwargs
                    )
                    assert resp.status_code == 404, (method, resp.text)
                    envelope = resp.json()
                    assert envelope["code"] == 404
                    assert envelope["message"]
                    assert envelope["trace_id"] == resp.headers["X-Trace-Id"]

                # 文件接口同样口径：别人的笔记本一律 404
                blocked_upload = await _upload(
                    client, notebook_id, intruder_headers
                )
                assert blocked_upload.status_code == 404

                random_id = str(uuid.uuid4())
                missing = await client.get(
                    f"/api/notebooks/{random_id}", headers=owner_headers
                )
                assert missing.status_code == 404
                assert missing.json()["code"] == 404

                malformed = await client.get(
                    "/api/notebooks/not-a-uuid", headers=owner_headers
                )
                assert malformed.status_code == 404
                assert malformed.json()["code"] == 404
        finally:
            await cleanup_user(db, owner)
            await cleanup_user(db, intruder)


@pytest.mark.asyncio
async def test_notebook_title_validation(monkeypatch, tmp_path):
    user = unique_user()
    async with make_db() as db:
        try:
            async with make_client(monkeypatch, db, tmp_path / "store") as (
                client,
                _nb,
                _fs,
                _stub,
            ):
                headers = headers_for(user)
                empty = await client.post(
                    "/api/notebooks", json={"title": "   "}, headers=headers
                )
                assert empty.status_code == 422
                assert empty.json()["code"] == 422

                too_long = await client.post(
                    "/api/notebooks", json={"title": "x" * 201}, headers=headers
                )
                assert too_long.status_code == 422
        finally:
            await cleanup_user(db, user)


@pytest.mark.asyncio
async def test_notebooks_are_scoped_to_user(monkeypatch, tmp_path):
    alice, bob = unique_user("t_nb_a"), unique_user("t_nb_b")
    async with make_db() as db:
        try:
            async with make_client(monkeypatch, db, tmp_path / "store") as (
                client,
                _nb,
                _fs,
                _stub,
            ):
                alice_notebook = await _create_notebook(
                    client, headers_for(alice), title="alice 的笔记本"
                )
                bob_list = await client.get(
                    "/api/notebooks", headers=headers_for(bob)
                )
                assert bob_list.status_code == 200
                assert bob_list.json()["notebooks"] == []

                alice_list = await client.get(
                    "/api/notebooks", headers=headers_for(alice)
                )
                assert [n["notebook_id"] for n in alice_list.json()["notebooks"]] == [
                    alice_notebook
                ]
        finally:
            await cleanup_user(db, alice)
            await cleanup_user(db, bob)


@pytest.mark.asyncio
async def test_single_id_cross_user_matrix_is_all_404(monkeypatch, tmp_path):
    """越权矩阵：B 拿 A 的 notebook id 打每一个入口，全部 404（不是 403）。

    会话层合并之后只剩一个 id，所以「双 id 组合越权」这类用例整片消失；剩下的
    唯一问题就是这一条：同一个 id 在别人手里能不能问出点什么。答案必须一致——
    chat / PATCH / DELETE / 上传 / 原文 五条路都是 404，措辞也一样。
    """
    alice, bob = unique_user("t_nb_own"), unique_user("t_nb_other")
    async with make_db() as db:
        try:
            async with make_client(monkeypatch, db, tmp_path / "store") as (
                client,
                _nb,
                _fs,
                _stub,
            ):
                alice_headers = headers_for(alice)
                bob_headers = headers_for(bob)
                notebook_id = await _create_notebook(client, alice_headers)
                file_id = (await _upload(client, notebook_id, alice_headers)).json()[
                    "file_id"
                ]

                cases = [
                    (
                        "chat",
                        await client.post(
                            f"/api/notebooks/{notebook_id}/chat",
                            json={"message": "hi"},
                            headers=bob_headers,
                        ),
                    ),
                    (
                        "chat/stream",
                        await client.post(
                            f"/api/notebooks/{notebook_id}/chat/stream",
                            json={"message": "hi"},
                            headers=bob_headers,
                        ),
                    ),
                    (
                        "messages",
                        await client.get(
                            f"/api/notebooks/{notebook_id}/messages",
                            headers=bob_headers,
                        ),
                    ),
                    (
                        "detail",
                        await client.get(
                            f"/api/notebooks/{notebook_id}", headers=bob_headers
                        ),
                    ),
                    (
                        "patch",
                        await client.patch(
                            f"/api/notebooks/{notebook_id}",
                            json={"title": "hijack"},
                            headers=bob_headers,
                        ),
                    ),
                    (
                        "delete",
                        await client.delete(
                            f"/api/notebooks/{notebook_id}", headers=bob_headers
                        ),
                    ),
                    (
                        "upload",
                        await _upload(client, notebook_id, bob_headers),
                    ),
                    (
                        "raw",
                        await client.get(
                            f"/api/notebooks/{notebook_id}/files/{file_id}/raw",
                            headers=bob_headers,
                        ),
                    ),
                    (
                        "file_patch",
                        await client.patch(
                            f"/api/notebooks/{notebook_id}/files/{file_id}",
                            json={"enabled": False},
                            headers=bob_headers,
                        ),
                    ),
                    (
                        "file_delete",
                        await client.delete(
                            f"/api/notebooks/{notebook_id}/files/{file_id}",
                            headers=bob_headers,
                        ),
                    ),
                ]

                for name, resp in cases:
                    assert resp.status_code == 404, (name, resp.status_code, resp.text)
                    assert resp.json()["code"] == 404, name

                # A 的笔记本与文件都没被 B 动过
                detail = await client.get(
                    f"/api/notebooks/{notebook_id}", headers=alice_headers
                )
                assert detail.status_code == 200
                assert detail.json()["title"] == "操作系统复习"
                assert [f["file_id"] for f in detail.json()["files"]] == [file_id]
        finally:
            await cleanup_user(db, alice)
            await cleanup_user(db, bob)


# --------------------------------------------------------------------------
# 文件上传 / 详情 / 删除
# --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_upload_file_appears_in_notebook_detail(monkeypatch, tmp_path):
    user = unique_user()
    async with make_db() as db:
        try:
            async with make_client(monkeypatch, db, tmp_path / "store") as (
                client,
                _nb,
                _fs,
                _stub,
            ):
                headers = headers_for(user)
                notebook_id = await _create_notebook(client, headers)

                uploaded = await _upload(client, notebook_id, headers)
                assert uploaded.status_code == 200, uploaded.text
                body = uploaded.json()
                assert body["deduped"] is False
                assert body["title"] == "os-ch3.docx"
                assert body["chunk_count"] >= 1

                detail = await client.get(
                    f"/api/notebooks/{notebook_id}", headers=headers
                )
                files = detail.json()["files"]
                assert len(files) == 1
                assert files[0]["file_id"] == body["file_id"]
                assert files[0]["title"] == "os-ch3.docx"
                assert files[0]["doc_type"] == "docx"
                assert files[0]["chunk_count"] == body["chunk_count"]

                listed = await client.get("/api/notebooks", headers=headers)
                assert listed.json()["notebooks"][0]["file_count"] == 1
        finally:
            await cleanup_user(db, user)


@pytest.mark.asyncio
async def test_upload_rejects_unsupported_and_empty(monkeypatch, tmp_path):
    user = unique_user()
    async with make_db() as db:
        try:
            async with make_client(monkeypatch, db, tmp_path / "store") as (
                client,
                _nb,
                _fs,
                _stub,
            ):
                headers = headers_for(user)
                notebook_id = await _create_notebook(client, headers)

                # .txt / .md 现在是被接受的了（无结构也要能进知识库），
                # 所以这里换一个真的不在白名单里的后缀
                unsupported = await client.post(
                    f"/api/notebooks/{notebook_id}/files",
                    headers=headers,
                    files={
                        "file": (
                            "slides.pptx",
                            b"PK\x03\x04",
                            "application/vnd.openxmlformats-officedocument"
                            ".presentationml.presentation",
                        )
                    },
                )
                assert unsupported.status_code == 422, unsupported.text
                assert unsupported.json()["code"] == 422

                empty = await client.post(
                    f"/api/notebooks/{notebook_id}/files",
                    headers=headers,
                    files={"file": ("empty.pdf", b"", "application/pdf")},
                )
                assert empty.status_code == 422
        finally:
            await cleanup_user(db, user)


@pytest.mark.asyncio
async def test_delete_file_endpoint_removes_last_reference(monkeypatch, tmp_path):
    user = unique_user()
    async with make_db() as db:
        try:
            async with make_client(monkeypatch, db, tmp_path / "store") as (
                client,
                _nb,
                _fs,
                _stub,
            ):
                headers = headers_for(user)
                notebook_id = await _create_notebook(client, headers)
                uploaded = (await _upload(client, notebook_id, headers)).json()

                stored = await fetch_all(
                    db,
                    "SELECT file_path FROM files WHERE id = :fid",
                    {"fid": uuid.UUID(uploaded["file_id"])},
                )
                stored_path = Path(stored[0]["file_path"])
                assert stored_path.is_file()

                deleted = await client.delete(
                    f"/api/notebooks/{notebook_id}/files/{uploaded['file_id']}",
                    headers=headers,
                )
                assert deleted.status_code == 204, deleted.text

                assert (
                    await fetch_scalar(
                        db,
                        "SELECT COUNT(*) FROM files WHERE id = :fid",
                        {"fid": uuid.UUID(uploaded["file_id"])},
                    )
                    == 0
                )
                assert (
                    await fetch_scalar(
                        db,
                        "SELECT COUNT(*) FROM chunks WHERE file_id = :fid",
                        {"fid": uuid.UUID(uploaded["file_id"])},
                    )
                    == 0
                )
                assert not stored_path.exists()

                again = await client.delete(
                    f"/api/notebooks/{notebook_id}/files/{uploaded['file_id']}",
                    headers=headers,
                )
                assert again.status_code == 404
                assert again.json()["code"] == 404
        finally:
            await cleanup_user(db, user)


@pytest.mark.asyncio
async def test_delete_file_not_in_notebook_returns_404(monkeypatch, tmp_path):
    user = unique_user()
    async with make_db() as db:
        try:
            async with make_client(monkeypatch, db, tmp_path / "store") as (
                client,
                _nb,
                _fs,
                _stub,
            ):
                headers = headers_for(user)
                first = await _create_notebook(client, headers, title="笔记本一")
                second = await _create_notebook(client, headers, title="笔记本二")
                uploaded = (await _upload(client, first, headers)).json()

                resp = await client.delete(
                    f"/api/notebooks/{second}/files/{uploaded['file_id']}",
                    headers=headers,
                )
                assert resp.status_code == 404
                assert resp.json()["code"] == 404
                # 关系与文件都还在
                assert (
                    await fetch_scalar(
                        db,
                        "SELECT COUNT(*) FROM files WHERE id = :fid",
                        {"fid": uuid.UUID(uploaded["file_id"])},
                    )
                    == 1
                )
        finally:
            await cleanup_user(db, user)


@pytest.mark.asyncio
async def test_delete_notebook_cascades_relations_and_orphan_files(
    monkeypatch, tmp_path
):
    user = unique_user()
    async with make_db() as db:
        try:
            async with make_client(monkeypatch, db, tmp_path / "store") as (
                client,
                _nb,
                _fs,
                _stub,
            ):
                headers = headers_for(user)
                first = await _create_notebook(client, headers, title="笔记本一")
                second = await _create_notebook(client, headers, title="笔记本二")
                file_id = (await _upload(client, first, headers)).json()["file_id"]

                # 同一个文件再挂到第二个笔记本：删除第一个时不能真删文件
                reuploaded = await _upload(client, second, headers)
                assert reuploaded.json()["deduped"] is True

                # 消息与运行记录挂在第一个笔记本下：删笔记本必须由外键级联带走
                await execute(
                    db,
                    "INSERT INTO messages "
                    "(id, notebook_id, role, content, sources, created_at) "
                    "VALUES (:id, :nid, 'user', '你好', NULL, now())",
                    {"id": uuid.uuid4(), "nid": uuid.UUID(first)},
                )
                await execute(
                    db,
                    "INSERT INTO generation_runs "
                    "(id, notebook_id, status, created_at) "
                    "VALUES (:id, :nid, 'completed', now())",
                    {"id": uuid.uuid4(), "nid": uuid.UUID(first)},
                )

                deleted = await client.delete(
                    f"/api/notebooks/{first}", headers=headers
                )
                assert deleted.status_code == 204
                assert (
                    await fetch_scalar(
                        db,
                        "SELECT COUNT(*) FROM messages WHERE notebook_id = :nid",
                        {"nid": uuid.UUID(first)},
                    )
                    == 0
                )
                # generation_runs 以前没有外键，删完还留着孤儿行（已知 bug）；
                # migrations/011 补上外键之后必须归零
                assert (
                    await fetch_scalar(
                        db,
                        "SELECT COUNT(*) FROM generation_runs WHERE notebook_id = :nid",
                        {"nid": uuid.UUID(first)},
                    )
                    == 0
                )
                assert (
                    await fetch_scalar(
                        db,
                        "SELECT COUNT(*) FROM files WHERE id = :fid",
                        {"fid": uuid.UUID(file_id)},
                    )
                    == 1
                )
                detail = await client.get(f"/api/notebooks/{second}", headers=headers)
                assert [f["file_id"] for f in detail.json()["files"]] == [file_id]

                # 最后一个引用没了，才删 files / chunks
                await client.delete(f"/api/notebooks/{second}", headers=headers)
                assert (
                    await fetch_scalar(
                        db,
                        "SELECT COUNT(*) FROM files WHERE id = :fid",
                        {"fid": uuid.UUID(file_id)},
                    )
                    == 0
                )
                assert (
                    await fetch_scalar(
                        db,
                        "SELECT COUNT(*) FROM chunks WHERE file_id = :fid",
                        {"fid": uuid.UUID(file_id)},
                    )
                    == 0
                )
        finally:
            await cleanup_user(db, user)


# --------------------------------------------------------------------------
# category 概念已删除
# --------------------------------------------------------------------------


def test_upload_api_accepts_category_and_model_has_column():
    """上传接口接 category（material/exam）；files 表有对应列。"""
    from fastapi import FastAPI

    from modules.files.api import router as files_router
    from storage.models import DocumentFile

    probe = FastAPI()
    probe.include_router(files_router, prefix="/api")
    spec = probe.openapi()
    body = spec["paths"]["/api/notebooks/{notebook_id}/files"]["post"]["requestBody"]
    schema = body["content"]["multipart/form-data"]["schema"]
    if "$ref" in schema:
        name = schema["$ref"].rsplit("/", 1)[-1]
        schema = spec["components"]["schemas"][name]
    assert "category" in schema["properties"]

    assert "category" in DocumentFile.__table__.columns


# --------------------------------------------------------------------------
# 迁移 001
# --------------------------------------------------------------------------


# 旧模型（documents / document_chunks）已随 T3 删除，旧表也由
# migrations/002_drop_legacy_tables.py 删掉。迁移测试要验证「从旧库搬数据」，
# 所以这里用 DDL 临时把旧表建回来造数——不依赖任何 Python 模型，反而更接近
# 真实场景（迁移脚本面对的是一张历史遗留的表，不是本仓库当前的 ORM 类）。
LEGACY_DDL = (
    """
    CREATE TABLE IF NOT EXISTS documents (
        id UUID PRIMARY KEY,
        user_id VARCHAR(255) NOT NULL,
        title VARCHAR(500) NOT NULL,
        doc_type VARCHAR(50) NOT NULL,
        file_path VARCHAR(1000) NOT NULL,
        category VARCHAR(100),
        created_at TIMESTAMP,
        updated_at TIMESTAMP,
        extra JSONB
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS document_chunks (
        id UUID PRIMARY KEY,
        document_id UUID NOT NULL,
        user_id VARCHAR(255) NOT NULL,
        content TEXT NOT NULL,
        embedding VECTOR(2048),
        chunk_index INTEGER NOT NULL,
        page_number INTEGER,
        extra JSONB,
        created_at TIMESTAMP
    )
    """,
)


async def _drop_legacy_tables(db) -> None:
    """删掉本用例临时建回来的旧表（幂等）。"""
    from sqlalchemy import text

    async with db() as session:
        for table in ("document_chunks", "documents"):
            await session.execute(text(f"DROP TABLE IF EXISTS {table}"))


async def _seed_old_document(db, user_id, path: Path, title: str, chunks: int) -> uuid.UUID:
    from sqlalchemy import text

    document_id = uuid.uuid4()
    async with db() as session:
        for ddl in LEGACY_DDL:
            await session.execute(text(ddl))
        await session.execute(
            text(
                "INSERT INTO documents "
                "(id, user_id, title, doc_type, file_path, category, created_at, extra) "
                "VALUES (:id, :user_id, :title, 'pdf', :file_path, '课件', now(), "
                "CAST(:extra AS jsonb))"
            ),
            {
                "id": document_id,
                "user_id": user_id,
                "title": title,
                "file_path": str(path),
                "extra": json.dumps({"original_filename": f"{title}.pdf"}, ensure_ascii=False),
            },
        )
        for index in range(chunks):
            await session.execute(
                text(
                    "INSERT INTO document_chunks "
                    "(id, document_id, user_id, content, embedding, chunk_index, "
                    " page_number, created_at) "
                    "VALUES (:id, :document_id, :user_id, :content, "
                    "CAST(:embedding AS vector), :chunk_index, :page_number, now())"
                ),
                {
                    "id": uuid.uuid4(),
                    "document_id": document_id,
                    "user_id": user_id,
                    "content": f"{title} 第 {index + 1} 段",
                    "embedding": str([0.5 + index] * 2048),
                    "chunk_index": index,
                    "page_number": index + 1,
                },
            )
    return document_id


@pytest.mark.asyncio
async def test_migration_001_is_idempotent_and_preserves_embeddings(tmp_path):
    """验收 2：迁移可重复执行；标题/切片/embedding 原样搬，不调 embedding API。"""
    user = unique_user("t_nb_mig")
    migration = _load_migration()
    store = tmp_path / "migration_store"
    payload = b"%PDF-1.4 migration fixture"
    first_source = tmp_path / "old-a.pdf"
    second_source = tmp_path / "old-b.pdf"
    first_source.write_bytes(payload)
    second_source.write_bytes(payload)  # 同用户同内容 → 迁移侧也应按 sha256 去重

    async with make_db() as db:
        try:
            first_doc = await _seed_old_document(
                db, user, first_source, "旧讲义", chunks=2
            )
            second_doc = await _seed_old_document(
                db, user, second_source, "旧讲义副本", chunks=0
            )

            report_first = await migration.migrate(
                session_factory=db, file_store_dir=store
            )
            # 库里可能已有历史数据（本机开发库就迁移过），所以只断言「本测试
            # 用户至少贡献了 1 个新文件 / 2 个切片 / 命中去重 1 次」。
            assert report_first.files_created >= 1
            assert report_first.chunks_copied >= 2
            assert report_first.files_reused >= 1
            assert report_first.notebook_files_created >= 1

            report_second = await migration.migrate(
                session_factory=db, file_store_dir=store
            )
            # 第一次已把全库旧文档迁完，第二次必须是 0 增量（幂等）
            assert report_second.notebooks_created == 0
            assert report_second.files_created == 0
            assert report_second.notebook_files_created == 0
            assert report_second.chunks_copied == 0

            notebooks = await fetch_all(
                db,
                "SELECT id, title FROM notebooks WHERE user_id = :uid",
                {"uid": user},
            )
            assert len(notebooks) == 1
            assert notebooks[0]["title"] == "默认笔记本"
            notebook_id = notebooks[0]["id"]

            files = await fetch_all(
                db,
                "SELECT id, sha256, original_filename, file_path, size "
                "FROM files WHERE user_id = :uid",
                {"uid": user},
            )
            assert len(files) == 1
            import hashlib

            assert files[0]["sha256"] == hashlib.sha256(payload).hexdigest()
            assert files[0]["original_filename"] == "旧讲义.pdf"
            assert Path(files[0]["file_path"]).read_bytes() == payload
            assert files[0]["size"] == len(payload)

            relations = await fetch_all(
                db,
                "SELECT display_name FROM notebook_files WHERE notebook_id = :nid "
                "ORDER BY display_name",
                {"nid": notebook_id},
            )
            # 两条旧文档内容相同（sha256 命中），落在同一个默认笔记本里，
            # 关系按 UNIQUE(notebook_id, file_id) 收敛成 1 条，保留先到的展示名
            assert [row["display_name"] for row in relations] == ["旧讲义.pdf"]

            # embedding 原样保留（不重新调 embedding API）
            old_embedding = await fetch_scalar(
                db,
                "SELECT string_agg(embedding::text, '|' ORDER BY chunk_index) "
                "FROM document_chunks WHERE document_id = :did",
                {"did": first_doc},
            )
            new_embedding = await fetch_scalar(
                db,
                "SELECT string_agg(embedding::text, '|' ORDER BY chunk_index) "
                "FROM chunks WHERE file_id = :fid",
                {"fid": files[0]["id"]},
            )
            assert new_embedding == old_embedding

            # 同一份旧内容的两条 documents 都归到同一个 file 与同一条关系
            assert (
                await fetch_scalar(
                    db,
                    "SELECT COUNT(*) FROM notebook_files WHERE file_id = :fid",
                    {"fid": files[0]["id"]},
                )
                == 1
            )
            assert second_doc != first_doc
        finally:
            await cleanup_user(db, user)
            # 旧表是本用例临时建回来造数的（真实环境里它们已被迁移 002 删除），
            # 用完必须删掉，否则会污染后续用例与本机开发库。
            await _drop_legacy_tables(db)
