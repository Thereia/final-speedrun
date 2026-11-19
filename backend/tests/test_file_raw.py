"""GET /api/notebooks/{nid}/files/{fid}/raw：按 id 取回原文件（真实 PostgreSQL）。

这是「原文定位」的地基：前端拿 sources 里的 file_id 请求这个接口、按
page_number 翻页。这一组钉住五件事：

1. 未登录 401；
2. 别人的笔记本 403（与其它文件接口同口径，来自 require_notebook）；
3. 文件不在这个笔记本里 404——不能因为 file 存在就 403，否则这个接口
   就成了跨笔记本的存在性探测信道；
4. 正常下载 200，字节与上传一致，PDF 的 media_type 是 application/pdf；
5. 停用（is_enabled=false）后仍能下载：停用只影响检索，不删数据。

另有一条钉路径安全：files.file_path 被写成存储目录之外的路径时按 404 处理，
不能让脏数据把这个接口变成任意文件读取器。

风格照 tests/test_conversation_archive.py：真实库 + 真实路由 + 函数级装配，
收尾 cleanup_user()。真实库不可达时整组 skip。
"""

from __future__ import annotations

import uuid

import pytest

from notebook_test_utils import (
    BACKEND_ROOT,
    cleanup_user,
    db_available,
    execute,
    headers_for,
    make_client,
    make_db,
    unique_user,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not db_available(), reason="需要真实 PostgreSQL（本测试验证 JOIN 归属与文件路径）"
    ),
]

PDF = BACKEND_ROOT / "tests" / "fixtures" / "os-ch4-deadlock.pdf"
PDF_MIME = "application/pdf"


async def _create_notebook(client, headers, title: str = "原文定位") -> str:
    resp = await client.post("/api/notebooks", json={"title": title}, headers=headers)
    assert resp.status_code == 200, resp.text
    return resp.json()["notebook_id"]


async def _upload_pdf(client, notebook_id: str, headers, name: str = "os-ch4-deadlock.pdf"):
    return await client.post(
        f"/api/notebooks/{notebook_id}/files",
        headers=headers,
        files={"file": (name, PDF.read_bytes(), PDF_MIME)},
    )


async def _raw(client, notebook_id: str, file_id: str, headers=None):
    return await client.get(
        f"/api/notebooks/{notebook_id}/files/{file_id}/raw", headers=headers
    )


# --------------------------------------------------------------------------
# 1. 未登录：401（先于任何归属/文件查询）
# --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_raw_download_requires_login(monkeypatch, tmp_path):
    user = unique_user("t_raw")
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
                file_id = (await _upload_pdf(client, notebook_id, headers)).json()[
                    "file_id"
                ]

                resp = await _raw(client, notebook_id, file_id)  # 不带 Authorization

                assert resp.status_code == 401, resp.text
                assert resp.json()["code"] == 401
        finally:
            await cleanup_user(db, user)


# --------------------------------------------------------------------------
# 2. 别人的笔记本：403（与其它文件接口同口径）
# --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_raw_download_of_foreign_notebook_is_403(monkeypatch, tmp_path):
    alice, bob = unique_user("t_raw_a"), unique_user("t_raw_b")
    async with make_db() as db:
        try:
            async with make_client(monkeypatch, db, tmp_path / "store") as (
                client,
                _nb,
                _fs,
                _stub,
            ):
                bob_headers = headers_for(bob)
                bob_notebook = await _create_notebook(client, bob_headers, "bob 的笔记本")
                uploaded = await _upload_pdf(client, bob_notebook, bob_headers)
                assert uploaded.status_code == 200, uploaded.text

                resp = await _raw(
                    client,
                    bob_notebook,
                    uploaded.json()["file_id"],
                    headers=headers_for(alice),
                )

                assert resp.status_code == 403, resp.text
                assert resp.json()["code"] == 403
        finally:
            await cleanup_user(db, alice)
            await cleanup_user(db, bob)


# --------------------------------------------------------------------------
# 3. 文件不在这个笔记本里：404（不是 403，避免跨笔记本探测）
# --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_raw_download_of_file_outside_notebook_is_404(monkeypatch, tmp_path):
    """file 确实存在、确实属于我，但不在这本笔记本里——按 404 处理。

    两种口径都在这里钉住：
    - 别的笔记本里的真实 file_id → 404（不是 403，也不是 200）；
    - 根本不存在的 file_id → 同样的 404 与文案，两者不可区分。
    """
    user = unique_user("t_raw_probe")
    async with make_db() as db:
        try:
            async with make_client(monkeypatch, db, tmp_path / "store") as (
                client,
                _nb,
                _fs,
                _stub,
            ):
                headers = headers_for(user)
                mine = await _create_notebook(client, headers, "我的笔记本")
                other = await _create_notebook(client, headers, "另一个笔记本")
                file_id = (await _upload_pdf(client, mine, headers)).json()["file_id"]

                cross = await _raw(client, other, file_id, headers=headers)
                assert cross.status_code == 404, cross.text
                assert cross.json()["code"] == 404
                assert cross.json()["message"] == "文件不存在"

                unknown = await _raw(client, mine, str(uuid.uuid4()), headers=headers)
                assert unknown.status_code == 404, unknown.text
                assert unknown.json()["code"] == 404
                assert unknown.json()["message"] == "文件不存在"
        finally:
            await cleanup_user(db, user)


# --------------------------------------------------------------------------
# 4. 正常下载：200、字节一致、PDF 用 application/pdf、inline
# --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_raw_download_returns_original_bytes(monkeypatch, tmp_path):
    original = PDF.read_bytes()
    user = unique_user("t_raw_ok")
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
                uploaded = await _upload_pdf(client, notebook_id, headers)
                assert uploaded.status_code == 200, uploaded.text

                resp = await _raw(
                    client, notebook_id, uploaded.json()["file_id"], headers=headers
                )

                assert resp.status_code == 200, resp.text
                # 原件逐字节一致：不是重新解析出来的文本
                assert resp.content == original
                assert resp.headers["content-type"] == "application/pdf"
                # inline：浏览器直接预览，而不是弹「另存为」
                disposition = resp.headers["content-disposition"]
                assert disposition.startswith("inline;")
                assert "os-ch4-deadlock.pdf" in disposition
        finally:
            await cleanup_user(db, user)


# --------------------------------------------------------------------------
# 5. 停用的文件仍可下载：停用只影响检索
# --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_raw_download_works_after_file_is_disabled(monkeypatch, tmp_path):
    original = PDF.read_bytes()
    user = unique_user("t_raw_disabled")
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
                file_id = (await _upload_pdf(client, notebook_id, headers)).json()[
                    "file_id"
                ]

                disabled = await client.patch(
                    f"/api/notebooks/{notebook_id}/files/{file_id}",
                    json={"enabled": False},
                    headers=headers,
                )
                assert disabled.status_code == 204, disabled.text

                resp = await _raw(client, notebook_id, file_id, headers=headers)

                # 停用只是不参与检索：数据留着，原文照旧能取
                assert resp.status_code == 200, resp.text
                assert resp.content == original
        finally:
            await cleanup_user(db, user)


# --------------------------------------------------------------------------
# 6. 路径安全：file_path 指向存储目录之外 → 404，不读盘
# --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_raw_download_rejects_path_outside_file_store(monkeypatch, tmp_path):
    """把 files.file_path 改成存储目录外的路径，接口必须按 404 处理。

    file_path 来自数据库；一旦被写成 ../../ 之类，没有这层校验的接口就等于
    任意文件读取器。这里用一个真实存在的「机密文件」当靶子：接口返回 404，
    且响应体里不含它的内容。
    """
    user = unique_user("t_raw_escape")
    secret = tmp_path / "secret.txt"
    secret.write_bytes(b"TOP-SECRET-CONTENT")
    store = tmp_path / "store"

    async with make_db() as db:
        try:
            async with make_client(monkeypatch, db, store) as (client, _nb, _fs, _stub):
                headers = headers_for(user)
                notebook_id = await _create_notebook(client, headers)
                file_id = (await _upload_pdf(client, notebook_id, headers)).json()[
                    "file_id"
                ]

                await execute(
                    db,
                    "UPDATE files SET file_path = :path WHERE id = :fid",
                    {"path": str(secret), "fid": uuid.UUID(file_id)},
                )

                resp = await _raw(client, notebook_id, file_id, headers=headers)

                assert resp.status_code == 404, resp.text
                assert resp.json()["code"] == 404
                assert b"TOP-SECRET-CONTENT" not in resp.content
        finally:
            await cleanup_user(db, user)
