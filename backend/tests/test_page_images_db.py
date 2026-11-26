"""S2 页图入库、落盘、删除、清扫与接口（真实 PostgreSQL）。

这一组钉住施工单 §9（顺序与降级）、§12.3（落盘路径 / 删除 / 清扫 / 接口）与
§12.4（dedup、幂等、并发）里必须连真库才能验证的部分：

* 落盘在写库之前，且文件名与库里的 `(page_number, image_index, ext)` 一一对应；
* 直存的 PNG 扩展名是 `.png` 而不是 `.jpg`；
* 删最后一个引用时，行、图目录、原文件三者都没了；还有别的引用时三者都在；
* 台账清空（账户注销）时行与目录都清；
* 启动清扫能扫到 `pages/{file_id}/` 这一层（孤儿与老代码的漏网都在这里）；
* 接口：非本笔记本 404、没抽过的老文件 `scanned=false`。

风格照 `tests/test_file_raw.py`：真实库 + 真实路由 + 函数级装配，收尾 `cleanup_user()`。
"""

from __future__ import annotations

import asyncio
import importlib.util
import sys
import time
import uuid
from pathlib import Path

import pytest

from notebook_test_utils import (
    StubEmbedding,
    cleanup_user,
    db_available,
    execute,
    fetch_all,
    fetch_scalar,
    headers_for,
    make_client,
    make_db,
    unique_user,
)
from pdf_image_fixtures import (
    bitmap_pdf,
    inline_image_pdf,
    solid_png,
    vector_figure_pdf,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not db_available(), reason="需要真实 PostgreSQL（本测试验证入库、删除与清扫）"
    ),
]

PDF_MIME = "application/pdf"


async def _create_notebook(client, headers, title: str = "页图") -> str:
    resp = await client.post("/api/notebooks", json={"title": title}, headers=headers)
    assert resp.status_code == 200, resp.text
    return resp.json()["notebook_id"]


async def _upload(client, notebook_id: str, headers, path: Path, name: str | None = None):
    return await client.post(
        f"/api/notebooks/{notebook_id}/files",
        headers=headers,
        files={"file": (name or path.name, path.read_bytes(), PDF_MIME)},
    )


async def _page_images(session_factory, file_id: str):
    return await fetch_all(
        session_factory,
        "SELECT page_number, image_index, width, height, source_width, "
        "source_height, bytes, ext, source FROM page_images "
        "WHERE file_id = :file_id ORDER BY page_number, image_index",
        {"file_id": file_id},
    )


async def _version(session_factory, file_id: str):
    return await fetch_scalar(
        session_factory,
        "SELECT image_extraction_version FROM files WHERE id = :file_id",
        {"file_id": file_id},
    )


# --------------------------------------------------------------------------
# 1. 落盘与写库：名字、张数、扩展名
# --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_upload_writes_rows_and_files_that_match(monkeypatch, tmp_path):
    """抽完一份 PDF：`pages/{file_id}/` 下的文件名与库里的三列一一对应，数量相等。"""
    user = unique_user("t_pi")
    store = tmp_path / "store"
    pdf = vector_figure_pdf(tmp_path / "vector.pdf")
    async with make_db() as db:
        try:
            async with make_client(monkeypatch, db, store) as (client, *_rest):
                headers = headers_for(user)
                notebook_id = await _create_notebook(client, headers)
                resp = await _upload(client, notebook_id, headers, pdf)
                assert resp.status_code == 200, resp.text
                file_id = resp.json()["file_id"]

                rows = await _page_images(db, file_id)
                directory = store / "pages" / file_id

                assert len(rows) == 1
                assert directory.is_dir()
                assert sorted(path.name for path in directory.iterdir()) == [
                    f"{row['page_number']}-{row['image_index']}.{row['ext']}"
                    for row in rows
                ]
                assert await _version(db, file_id) == 1
        finally:
            await cleanup_user(db, user)


@pytest.mark.asyncio
async def test_direct_stored_png_keeps_png_extension(monkeypatch, tmp_path):
    """源像素 ≤512 的位图按原字节直存：扩展名跟着源走（.png 不是 .jpg）。"""
    user = unique_user("t_pi")
    store = tmp_path / "store"
    pdf = bitmap_pdf(tmp_path / "small.pdf", source=(200, 133))
    async with make_db() as db:
        try:
            async with make_client(monkeypatch, db, store) as (client, *_rest):
                headers = headers_for(user)
                notebook_id = await _create_notebook(client, headers)
                file_id = (await _upload(client, notebook_id, headers, pdf)).json()[
                    "file_id"
                ]

                rows = await _page_images(db, file_id)

                assert [row["ext"] for row in rows] == ["png"]
                assert (store / "pages" / file_id / "1-0.png").is_file()
                # 落盘尺寸 = 源尺寸（没缩、没放大）
                assert (rows[0]["width"], rows[0]["height"]) == (200, 133)
        finally:
            await cleanup_user(db, user)


@pytest.mark.asyncio
async def test_inline_images_land_in_the_database(monkeypatch, tmp_path):
    """内嵌图（xref=0）走 digest 路径也能入库：字节是渲染出来的 jpg。"""
    user = unique_user("t_pi")
    store = tmp_path / "store"
    pdf = inline_image_pdf(tmp_path / "inline.pdf", pages=1)
    async with make_db() as db:
        try:
            async with make_client(monkeypatch, db, store) as (client, *_rest):
                headers = headers_for(user)
                notebook_id = await _create_notebook(client, headers)
                file_id = (await _upload(client, notebook_id, headers, pdf)).json()[
                    "file_id"
                ]

                rows = await _page_images(db, file_id)

                assert len(rows) == 1
                assert rows[0]["ext"] == "jpg"
                assert rows[0]["source"] == "bitmap-region"
                assert (store / "pages" / file_id / "1-0.jpg").is_file()
        finally:
            await cleanup_user(db, user)


@pytest.mark.asyncio
async def test_reingest_same_file_id_is_idempotent(monkeypatch, tmp_path):
    """同一个 `file_id` 连抽两次：先删图目录与行再写，张数与字节数一致。

    S4 重切会照这个钩子复用（先丢 files 行、再整份重来），所以「第二次不会翻倍」
    必须是断言而不是注释。
    """
    user = unique_user("t_pi")
    store = tmp_path / "store"
    pdf = bitmap_pdf(tmp_path / "two-pages.pdf", pages=2, same_image=False)
    async with make_db() as db:
        try:
            ingestion = _ingestion(db)
            file_id = uuid.uuid4()
            kwargs = dict(
                file_id=file_id,
                file_path=str(pdf),
                user_id=user,
                original_filename=pdf.name,
                sha256="0" * 64,
                size=pdf.stat().st_size,
                file_store_dir=store,
            )
            await ingestion.ingest(**kwargs)
            first = [dict(row) for row in await _page_images(db, file_id)]
            first_bytes = sum(row["bytes"] for row in first)
            first_files = sorted(path.name for path in (store / "pages" / str(file_id)).iterdir())

            # S4 的复用姿势：同一个 file_id 整份重来（先把 files 行丢掉）
            await execute(db, "DELETE FROM files WHERE id = :fid", {"fid": file_id})
            await ingestion.ingest(**kwargs)

            second = [dict(row) for row in await _page_images(db, file_id)]
            second_files = sorted(path.name for path in (store / "pages" / str(file_id)).iterdir())

            assert len(second) == len(first) == 2
            assert sum(row["bytes"] for row in second) == first_bytes
            assert second_files == first_files
        finally:
            await cleanup_user(db, user)


def test_write_page_images_clears_stale_files(tmp_path):
    """先写 2 张、再写 1 张：目录里只剩 1 个文件（S4 重抽后张数变少也不能留旧图）。"""
    from parsers.pdf_images import PageImage
    from services.file_store import page_image_dir, write_page_images

    store = tmp_path / "store"
    file_id = uuid.uuid4()

    def image(index: int) -> PageImage:
        return PageImage(
            page_number=1,
            image_index=index,
            data=b"jpeg-bytes",
            ext="jpg",
            width=64,
            height=32,
            source_width=64,
            source_height=32,
            source="vector-region",
        )

    write_page_images(store, file_id, [image(0), image(1)])
    assert len(list(page_image_dir(store, file_id).iterdir())) == 2

    write_page_images(store, file_id, [image(0)])

    assert sorted(path.name for path in page_image_dir(store, file_id).iterdir()) == [
        "1-0.jpg"
    ]


def _ingestion(session_factory):
    from parsers.ingestion import FileIngestionService

    return FileIngestionService(
        embedding_service=StubEmbedding(), session_factory=session_factory
    )


# --------------------------------------------------------------------------
# 2. dedup 与删除
# --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_dedup_second_upload_keeps_images(monkeypatch, tmp_path):
    """同内容第二次上传走 dedup 短路（不跑 ingest）：图仍在、张数不变。"""
    user = unique_user("t_pi")
    store = tmp_path / "store"
    pdf = vector_figure_pdf(tmp_path / "dedup.pdf")
    async with make_db() as db:
        try:
            async with make_client(monkeypatch, db, store) as (client, *_rest):
                headers = headers_for(user)
                notebook_id = await _create_notebook(client, headers)
                first = (await _upload(client, notebook_id, headers, pdf)).json()
                rows_before = [dict(row) for row in await _page_images(db, first["file_id"])]

                second = (await _upload(client, notebook_id, headers, pdf)).json()

                assert second["deduped"] is True
                assert second["file_id"] == first["file_id"]
                assert [dict(row) for row in await _page_images(db, first["file_id"])] == rows_before
                assert (store / "pages" / first["file_id"]).is_dir()
        finally:
            await cleanup_user(db, user)


@pytest.mark.asyncio
async def test_removing_last_reference_deletes_rows_dir_and_file(monkeypatch, tmp_path):
    """删掉唯一引用：page_images 行、图目录、原文件三者都没了。"""
    user = unique_user("t_pi")
    store = tmp_path / "store"
    pdf = vector_figure_pdf(tmp_path / "delete.pdf")
    async with make_db() as db:
        try:
            async with make_client(monkeypatch, db, store) as (client, *_rest):
                headers = headers_for(user)
                notebook_id = await _create_notebook(client, headers)
                file_id = (await _upload(client, notebook_id, headers, pdf)).json()[
                    "file_id"
                ]
                directory = store / "pages" / file_id
                assert directory.is_dir()

                resp = await client.delete(
                    f"/api/notebooks/{notebook_id}/files/{file_id}", headers=headers
                )

                assert resp.status_code == 204, resp.text
                assert await _page_images(db, file_id) == []
                assert not directory.exists()
                assert not (store / f"{file_id}.pdf").exists()
        finally:
            await cleanup_user(db, user)


@pytest.mark.asyncio
async def test_removing_one_of_two_references_keeps_everything(monkeypatch, tmp_path):
    """还有别的笔记本引用时：行、图目录、原文件三者都留着。"""
    user = unique_user("t_pi")
    store = tmp_path / "store"
    pdf = vector_figure_pdf(tmp_path / "shared.pdf")
    async with make_db() as db:
        try:
            async with make_client(monkeypatch, db, store) as (client, *_rest):
                headers = headers_for(user)
                first = await _create_notebook(client, headers, "第一个")
                second = await _create_notebook(client, headers, "第二个")
                uploaded = (await _upload(client, first, headers, pdf)).json()
                file_id = uploaded["file_id"]
                await _upload(client, second, headers, pdf)  # 第二次是 dedup

                resp = await client.delete(
                    f"/api/notebooks/{first}/files/{file_id}", headers=headers
                )

                assert resp.status_code == 204, resp.text
                assert len(await _page_images(db, file_id)) == 1
                assert (store / "pages" / str(file_id)).is_dir()
                assert (store / f"{file_id}.pdf").is_file()
        finally:
            await cleanup_user(db, user)


@pytest.mark.asyncio
async def test_notebook_delete_reclaims_page_images(monkeypatch, tmp_path):
    """删整个笔记本：引用归零的文件连同图目录一起回收。"""
    user = unique_user("t_pi")
    store = tmp_path / "store"
    pdf = vector_figure_pdf(tmp_path / "notebook.pdf")
    async with make_db() as db:
        try:
            async with make_client(monkeypatch, db, store) as (client, *_rest):
                headers = headers_for(user)
                notebook_id = await _create_notebook(client, headers)
                file_id = (await _upload(client, notebook_id, headers, pdf)).json()[
                    "file_id"
                ]

                resp = await client.delete(f"/api/notebooks/{notebook_id}", headers=headers)

                assert resp.status_code == 204, resp.text
                assert await _page_images(db, file_id) == []
                assert not (store / "pages" / str(file_id)).exists()
        finally:
            await cleanup_user(db, user)


@pytest.mark.asyncio
async def test_account_deletion_clears_page_image_rows_and_dirs(monkeypatch, tmp_path):
    """账户注销：行被显式删掉，路径交给 API 层删（那里走 remove_file_artifacts）。"""
    user = unique_user("t_pi")
    store = tmp_path / "store"
    pdf = vector_figure_pdf(tmp_path / "account.pdf")
    async with make_db() as db:
        try:
            async with make_client(monkeypatch, db, store) as (client, _nb, file_service, _stub):
                headers = headers_for(user)
                notebook_id = await _create_notebook(client, headers)
                file_id = (await _upload(client, notebook_id, headers, pdf)).json()[
                    "file_id"
                ]

                from services.account_service import AccountService

                paths = await AccountService(session_factory=db).delete_account(
                    username=user
                )
                for path in paths:
                    file_service._remove_stored_file(path)

                assert await _page_images(db, file_id) == []
                assert not (store / "pages" / str(file_id)).exists()
                assert not (store / f"{file_id}.pdf").exists()
        finally:
            await cleanup_user(db, user)


# --------------------------------------------------------------------------
# 3. 启动清扫：pages/ 这一层也要扫到
# --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_sweep_removes_orphan_page_image_dirs(monkeypatch, tmp_path):
    """手工造一个 `pages/{随机uuid}/`：启动清扫后整目录删；非 UUID 目录不动。"""
    user = unique_user("t_pi")
    store = tmp_path / "store"
    pdf = vector_figure_pdf(tmp_path / "sweep.pdf")
    async with make_db() as db:
        try:
            async with make_client(monkeypatch, db, store) as (client, *_rest):
                headers = headers_for(user)
                notebook_id = await _create_notebook(client, headers)
                file_id = (await _upload(client, notebook_id, headers, pdf)).json()[
                    "file_id"
                ]
                orphan = store / "pages" / str(uuid.uuid4())
                orphan.mkdir(parents=True)
                (orphan / "1-0.jpg").write_bytes(b"leftover")
                manual = store / "pages" / "手工放的"
                manual.mkdir(parents=True)

                from services import file_service as service_module

                monkeypatch.setattr(service_module, "get_session", db)
                removed = await service_module.sweep_orphan_files(
                    min_age_seconds=0, file_store_dir=store
                )

                assert removed >= 1
                assert not orphan.exists()
                assert manual.is_dir()
                # 有 files 行的目录不能动
                assert (store / "pages" / str(file_id)).is_dir()
        finally:
            await cleanup_user(db, user)


@pytest.mark.asyncio
async def test_sweep_removes_orphan_pdf_next_to_page_dirs(monkeypatch, tmp_path):
    """老的顶层清扫不能因为多了 pages/ 就不干活：孤儿 PDF 照样删。"""
    user = unique_user("t_pi")
    store = tmp_path / "store"
    store.mkdir(parents=True)
    orphan_pdf = store / f"{uuid.uuid4()}.pdf"
    orphan_pdf.write_bytes(b"%PDF-1.4")
    async with make_db() as db:
        try:
            from services import file_service as service_module

            monkeypatch.setattr(service_module, "get_session", db)
            removed = await service_module.sweep_orphan_files(
                min_age_seconds=0, file_store_dir=store
            )

            assert removed >= 1
            assert not orphan_pdf.exists()
        finally:
            await cleanup_user(db, user)


# --------------------------------------------------------------------------
# 4. 接口：这一页几张
# --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_page_images_endpoint_returns_counts(monkeypatch, tmp_path):
    user = unique_user("t_pi")
    store = tmp_path / "store"
    pdf = bitmap_pdf(tmp_path / "counts.pdf", pages=2, same_image=False)
    async with make_db() as db:
        try:
            async with make_client(monkeypatch, db, store) as (client, *_rest):
                headers = headers_for(user)
                notebook_id = await _create_notebook(client, headers)
                file_id = (await _upload(client, notebook_id, headers, pdf)).json()[
                    "file_id"
                ]

                resp = await client.get(
                    f"/api/notebooks/{notebook_id}/files/{file_id}/page-images",
                    headers=headers,
                )

                assert resp.status_code == 200, resp.text
                assert resp.json() == {
                    "scanned": True,
                    "pages": [
                        {"page_number": 1, "count": 1},
                        {"page_number": 2, "count": 1},
                    ],
                }
        finally:
            await cleanup_user(db, user)


@pytest.mark.asyncio
async def test_page_images_endpoint_404_for_foreign_notebook(monkeypatch, tmp_path):
    """跨笔记本不区分「不存在」与「别人的」：一律 404，不留探测信道。"""
    alice, bob = unique_user("t_pi_a"), unique_user("t_pi_b")
    store = tmp_path / "store"
    pdf = vector_figure_pdf(tmp_path / "foreign.pdf")
    async with make_db() as db:
        try:
            async with make_client(monkeypatch, db, store) as (client, *_rest):
                alice_headers = headers_for(alice)
                notebook_id = await _create_notebook(client, alice_headers)
                file_id = (
                    await _upload(client, notebook_id, alice_headers, pdf)
                ).json()["file_id"]

                resp = await client.get(
                    f"/api/notebooks/{notebook_id}/files/{file_id}/page-images",
                    headers=headers_for(bob),
                )

                assert resp.status_code == 404, resp.text
        finally:
            await cleanup_user(db, alice)
            await cleanup_user(db, bob)


@pytest.mark.asyncio
async def test_page_images_endpoint_reports_unscanned_old_file(monkeypatch, tmp_path):
    """S2 之前入库的老文件：`scanned=false` + 空列表（不许拿 0 张冒充「这页没图」）。"""
    user = unique_user("t_pi")
    store = tmp_path / "store"
    pdf = vector_figure_pdf(tmp_path / "old.pdf")
    async with make_db() as db:
        try:
            async with make_client(monkeypatch, db, store) as (client, *_rest):
                headers = headers_for(user)
                notebook_id = await _create_notebook(client, headers)
                file_id = (await _upload(client, notebook_id, headers, pdf)).json()[
                    "file_id"
                ]
                # 老数据的形状：版本列 NULL、page_images 一行都没有
                await execute(
                    db,
                    "UPDATE files SET image_extraction_version = NULL WHERE id = :fid",
                    {"fid": file_id},
                )
                await execute(
                    db,
                    "DELETE FROM page_images WHERE file_id = :fid",
                    {"fid": file_id},
                )

                resp = await client.get(
                    f"/api/notebooks/{notebook_id}/files/{file_id}/page-images",
                    headers=headers,
                )

                assert resp.status_code == 200, resp.text
                assert resp.json() == {"scanned": False, "pages": []}
        finally:
            await cleanup_user(db, user)


# --------------------------------------------------------------------------
# 5. 并发三份大文件：不报错、事件循环还活着、图都落盘
# --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_three_concurrent_large_uploads(monkeypatch, tmp_path):
    """3 份 400 页同时上传：都不报错、事件循环有响应、三份的图都落盘且行数正确。

    `to_thread` 用的是**默认线程池**，和 embedding 共用；三个大文件会争线程 + GIL。
    """
    user = unique_user("t_pi")
    store = tmp_path / "store"
    pages = 400
    uploads = []
    for index in range(3):
        # 每页一行正文 + 一张 40×16px 的小图（300×120pt = 15% 页面积）
        uploads.append(_large_pdf(tmp_path / f"big-{index}.pdf", pages=pages, seed=index))

    async with make_db() as db:
        try:
            async with make_client(monkeypatch, db, store) as (client, *_rest):
                headers = headers_for(user)
                notebook_id = await _create_notebook(client, headers)

                ticks = {"count": 0}

                async def heartbeat():
                    while True:
                        await asyncio.sleep(0.005)
                        ticks["count"] += 1

                beat = asyncio.create_task(heartbeat())
                started = time.perf_counter()
                try:
                    responses = await asyncio.gather(
                        *(
                            _upload(client, notebook_id, headers, path, path.name)
                            for path in uploads
                        )
                    )
                finally:
                    beat.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await beat
                elapsed = time.perf_counter() - started

                assert all(resp.status_code == 200 for resp in responses), [
                    resp.text for resp in responses
                ]
                # 事件循环在整段上传期间还在跑（被按住的话心跳一次都涨不上去）
                assert ticks["count"] > 0
                assert elapsed < 120

                for resp in responses:
                    file_id = resp.json()["file_id"]
                    count = await fetch_scalar(
                        db,
                        "SELECT count(*) FROM page_images WHERE file_id = :fid",
                        {"fid": file_id},
                    )
                    directory = store / "pages" / file_id
                    assert count == pages
                    assert len(list(directory.iterdir())) == pages
        finally:
            await cleanup_user(db, user)


def _large_pdf(path: Path, *, pages: int, seed: int) -> Path:
    """一份 400 页的 PDF：每页一张 300×120pt 的位图 + 一行正文。

    每页的图大小差一个像素，digest 就不同——否则 400/400 页同键会被规则一当背景丢掉。
    """
    import pymupdf as fitz

    doc = fitz.open()
    try:
        for index in range(pages):
            page = doc.new_page(width=600, height=400)
            png = solid_png(40 + (index % 7), 16, color=(20, 60, 120 + seed))
            page.insert_image(fitz.Rect(20, 20, 320, 140), stream=png)
            page.insert_text((20, 360), f"page {index + 1} of {pages}", fontsize=8)
        doc.save(str(path))
    finally:
        doc.close()
    return path


# --------------------------------------------------------------------------
# 6. 迁移 023：幂等与列形状
# --------------------------------------------------------------------------


def _load_migration(name: str = "migration_023_page_images"):
    backend_root = Path(__file__).resolve().parents[1]
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(
            name, backend_root / "migrations" / "023_page_images.py"
        )
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    return sys.modules[name]


@pytest.mark.asyncio
async def test_migration_023_is_idempotent(db):
    """连跑两次：第二次 `tables`/`indexes`/`columns` 报告全为空。

    `session_factory` 必须显式传：`apply` 的默认值是模块 import 时绑定的全局引擎，
    `monkeypatch.setattr(migration, "get_session", db)` **改不动默认参数**，全量跑
    integration 时会去用那个绑在别的 event loop 上的连接（"Event loop is closed"）。
    """
    migration = _load_migration()

    first = await migration.apply(session_factory=db)
    assert first.executed is True
    second = await migration.apply(session_factory=db)

    assert second.tables == []
    assert second.indexes == []
    assert second.columns == []

    columns = {
        row["column_name"]: row
        for row in await fetch_all(
            db,
            "SELECT column_name, data_type, is_nullable FROM information_schema.columns "
            "WHERE table_name = 'page_images'",
        )
    }
    assert set(columns) == {
        "file_id",
        "page_number",
        "image_index",
        "width",
        "height",
        "source_width",
        "source_height",
        "bytes",
        "ext",
        "source",
    }
    assert columns["file_id"]["is_nullable"] == "NO"
    assert columns["image_index"]["data_type"] == "smallint"

    indexes = await fetch_all(
        db,
        "SELECT indexname FROM pg_indexes WHERE tablename = 'page_images'",
    )
    assert "ix_page_images_file" in {row["indexname"] for row in indexes}


def test_model_columns_match_migration():
    """`models.PageImage` 与迁移 023 逐列对齐（新库走 create_all、老库走迁移）。"""
    from storage.models import DocumentFile, PageImage

    table = PageImage.__table__
    assert table.name == "page_images"
    assert set(table.columns.keys()) == {
        "file_id",
        "page_number",
        "image_index",
        "width",
        "height",
        "source_width",
        "source_height",
        "bytes",
        "ext",
        "source",
    }
    assert [column.name for column in table.primary_key.columns] == [
        "file_id",
        "page_number",
        "image_index",
    ]
    assert {index.name for index in table.indexes} == {"ix_page_images_file"}
    # files 那一列必须可空：NULL = 没抽过
    assert "image_extraction_version" in DocumentFile.__table__.columns
    assert DocumentFile.__table__.columns["image_extraction_version"].nullable is True


