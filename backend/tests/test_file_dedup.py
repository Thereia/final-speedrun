"""内容寻址去重与引用计数删除的集成测试（真实 PostgreSQL）。

验收对应：
- 同一 PDF 同一用户二次上传：deduped=true、files 行数不变、不重新 embedding；
- 删除是引用计数：第一个笔记本删只删关系，最后一个引用删完才删 files 与 chunks；
- notebook_files.display_name 各自保存上传名，空则回落到 files.original_filename。

数据库不可达时整个模块 skip。
"""

import uuid
from pathlib import Path

import pytest

from parsers.docx_parser import DocxParser
from notebook_test_utils import (
    cleanup_user,
    db_available,
    docx_bytes,
    execute,
    fetch_all,
    fetch_scalar,
    headers_for,
    make_db,
    make_client,
    unique_user,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
    not db_available(), reason="需要真实 PostgreSQL（本测试验证唯一约束/引用计数 SQL）"
)]

DOCX_MIME = (
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
)

# 断言条数时不要写死数字：切块参数一改（800→400）这个数就变，而那时
# 「引用计数删对了没有」这个被测行为根本没变。用解析器算一遍，断言的是
# 「库里的块数 = 解析器产出的块数」——这才是这条用例真正关心的事。
EXPECTED_CHUNKS = len(
    DocxParser().parse(str(Path(__file__).parent / "fixtures" / "os-ch3-scheduling.docx")).chunks
)


async def _upload(client, notebook_id, headers, filename="os-ch3.docx"):
    return await client.post(
        f"/api/notebooks/{notebook_id}/files",
        headers=headers,
        files={"file": (filename, docx_bytes(), DOCX_MIME)},
    )


async def _create_notebook(client, headers, title="测试笔记本") -> str:
    resp = await client.post("/api/notebooks", json={"title": title}, headers=headers)
    assert resp.status_code == 200, resp.text
    return resp.json()["notebook_id"]


@pytest.mark.asyncio
async def test_second_upload_is_deduped_without_embedding(monkeypatch, tmp_path):
    """验收 3：二次上传 deduped=true，files 行数不变，且没有新增 embedding 调用。"""
    user = unique_user()
    store = tmp_path / "store"
    async with make_db() as db:
        try:
            async with make_client(monkeypatch, db, store) as (
                client,
                _nb,
                _fs,
                stub,
            ):
                headers = headers_for(user)
                notebook_id = await _create_notebook(client, headers)

                first = await _upload(client, notebook_id, headers)
                assert first.status_code == 200, first.text
                first_body = first.json()
                assert first_body["deduped"] is False
                assert stub.batch_calls == 1

                chunks_after_first = await fetch_scalar(
                    db,
                    "SELECT COUNT(*) FROM chunks WHERE file_id = :fid",
                    {"fid": uuid.UUID(first_body["file_id"])},
                )
                assert chunks_after_first == first_body["chunk_count"]

                second = await _upload(client, notebook_id, headers)
                assert second.status_code == 200, second.text
                second_body = second.json()
                assert second_body["deduped"] is True
                assert second_body["file_id"] == first_body["file_id"]
                assert second_body["chunk_count"] == first_body["chunk_count"]

                # 关键断言：没有第二次 embedding、没有第二行 files、切片没变
                assert stub.batch_calls == 1
                assert (
                    await fetch_scalar(
                        db,
                        "SELECT COUNT(*) FROM files WHERE user_id = :uid",
                        {"uid": user},
                    )
                    == 1
                )
                assert (
                    await fetch_scalar(
                        db,
                        "SELECT COUNT(*) FROM chunks WHERE file_id = :fid",
                        {"fid": uuid.UUID(first_body["file_id"])},
                    )
                    == chunks_after_first
                )
                assert len(list(store.iterdir())) == 1
        finally:
            await cleanup_user(db, user)


@pytest.mark.asyncio
async def test_same_content_in_two_notebooks_keeps_each_display_name(
    monkeypatch, tmp_path
):
    """一个文件可被多个笔记本引用，各自显示自己上传时的名字。"""
    user = unique_user()
    async with make_db() as db:
        try:
            async with make_client(monkeypatch, db, tmp_path / "store") as (
                client,
                _nb,
                _fs,
                stub,
            ):
                headers = headers_for(user)
                first = await _create_notebook(client, headers, title="笔记本一")
                second = await _create_notebook(client, headers, title="笔记本二")

                uploaded = (
                    await _upload(client, first, headers, filename="操作系统讲义.docx")
                ).json()
                deduped = (
                    await _upload(client, second, headers, filename="os-ch3.docx")
                ).json()
                assert uploaded["deduped"] is False
                assert deduped["deduped"] is True
                assert deduped["file_id"] == uploaded["file_id"]
                assert stub.batch_calls == 1

                first_detail = await client.get(
                    f"/api/notebooks/{first}", headers=headers
                )
                second_detail = await client.get(
                    f"/api/notebooks/{second}", headers=headers
                )
                assert first_detail.json()["files"][0]["title"] == "操作系统讲义.docx"
                assert second_detail.json()["files"][0]["title"] == "os-ch3.docx"

                assert (
                    await fetch_scalar(
                        db,
                        "SELECT COUNT(*) FROM files WHERE user_id = :uid",
                        {"uid": user},
                    )
                    == 1
                )
                assert (
                    await fetch_scalar(
                        db,
                        "SELECT COUNT(*) FROM notebook_files WHERE notebook_id IN "
                        "(SELECT id FROM notebooks WHERE user_id = :uid)",
                        {"uid": user},
                    )
                    == 2
                )
        finally:
            await cleanup_user(db, user)


@pytest.mark.asyncio
async def test_display_name_falls_back_to_original_filename(monkeypatch, tmp_path):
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
                file_id = (await _upload(client, notebook_id, headers)).json()[
                    "file_id"
                ]

                # display_name 为空时回落到 files.original_filename
                await execute(
                    db,
                    "UPDATE notebook_files SET display_name = NULL "
                    "WHERE file_id = :fid AND notebook_id = :nid",
                    {"fid": uuid.UUID(file_id), "nid": uuid.UUID(notebook_id)},
                )
                await execute(
                    db,
                    "UPDATE files SET original_filename = :name WHERE id = :fid",
                    {"name": "原始文件名.docx", "fid": uuid.UUID(file_id)},
                )

                detail = await client.get(
                    f"/api/notebooks/{notebook_id}", headers=headers
                )
                assert detail.json()["files"][0]["title"] == "原始文件名.docx"
        finally:
            await cleanup_user(db, user)


@pytest.mark.asyncio
async def test_remove_keeps_file_until_last_reference(monkeypatch, tmp_path):
    """验收 4：第一个笔记本删只删关系；最后一个引用删完才删 files 与 chunks。"""
    user = unique_user()
    store = tmp_path / "store"
    async with make_db() as db:
        try:
            async with make_client(monkeypatch, db, store) as (
                client,
                _nb,
                _fs,
                _stub,
            ):
                headers = headers_for(user)
                first = await _create_notebook(client, headers, title="笔记本一")
                second = await _create_notebook(client, headers, title="笔记本二")
                file_id = (await _upload(client, first, headers)).json()["file_id"]
                await _upload(client, second, headers)

                stored_path = Path(
                    (
                        await fetch_all(
                            db,
                            "SELECT file_path FROM files WHERE id = :fid",
                            {"fid": uuid.UUID(file_id)},
                        )
                    )[0]["file_path"]
                )
                assert stored_path.is_file()

                first_delete = await client.delete(
                    f"/api/notebooks/{first}/files/{file_id}", headers=headers
                )
                assert first_delete.status_code == 204

                # 只删关系：files / chunks / 落盘文件都还在
                assert (
                    await fetch_scalar(
                        db,
                        "SELECT COUNT(*) FROM notebook_files WHERE notebook_id = :nid",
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
                assert (
                    await fetch_scalar(
                        db,
                        "SELECT COUNT(*) FROM chunks WHERE file_id = :fid",
                        {"fid": uuid.UUID(file_id)},
                    )
                    == EXPECTED_CHUNKS
                )
                assert stored_path.is_file()
                second_detail = await client.get(
                    f"/api/notebooks/{second}", headers=headers
                )
                assert [f["file_id"] for f in second_detail.json()["files"]] == [
                    file_id
                ]

                # 最后一个引用删掉：files / chunks / 文件才消失
                last_delete = await client.delete(
                    f"/api/notebooks/{second}/files/{file_id}", headers=headers
                )
                assert last_delete.status_code == 204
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
                assert not stored_path.exists()
        finally:
            await cleanup_user(db, user)


@pytest.mark.asyncio
async def test_dedup_is_scoped_per_user(monkeypatch, tmp_path):
    """去重范围按用户：另一个用户上传同样内容必须重新入库。"""
    alice, bob = unique_user("t_nb_dedup_a"), unique_user("t_nb_dedup_b")
    async with make_db() as db:
        try:
            async with make_client(monkeypatch, db, tmp_path / "store") as (
                client,
                _nb,
                _fs,
                stub,
            ):
                for user, label in ((alice, "alice"), (bob, "bob")):
                    headers = headers_for(user)
                    notebook_id = await _create_notebook(client, headers, title=label)
                    uploaded = await _upload(client, notebook_id, headers)
                    assert uploaded.status_code == 200, uploaded.text
                    # 每个用户第一次上传都是新文件
                    assert uploaded.json()["deduped"] is False

                assert stub.batch_calls == 2
                for user in (alice, bob):
                    assert (
                        await fetch_scalar(
                            db,
                            "SELECT COUNT(*) FROM files WHERE user_id = :uid",
                            {"uid": user},
                        )
                        == 1
                    )
        finally:
            await cleanup_user(db, alice)
            await cleanup_user(db, bob)


@pytest.mark.asyncio
async def test_disabled_file_drops_out_of_retrieval(monkeypatch, tmp_path):
    """停用后检索不再命中该文件，但文件仍在列表里、chunks 与关系都没被删。

    这是「先放着不用」的正确实现：删除会连带影响引用同一份内容的其它笔记本，
    停用只作用于本笔记本。
    """
    from parsers.ingestion import FileIngestionService

    user = unique_user("t_toggle")
    async with make_db() as db:
        try:
            async with make_client(monkeypatch, db, tmp_path / "store") as (
                client,
                _nb,
                fs,
                stub,
            ):
                headers = headers_for(user)
                notebook_id = await _create_notebook(client, headers)
                uploaded = await _upload(client, notebook_id, headers)
                assert uploaded.status_code == 200, uploaded.text
                file_id = uploaded.json()["file_id"]

                async def detail():
                    got = await client.get(
                        f"/api/notebooks/{notebook_id}", headers=headers
                    )
                    return got.json()

                # 默认启用
                assert (await detail())["files"][0]["is_enabled"] is True

                # 停用
                resp = await client.patch(
                    f"/api/notebooks/{notebook_id}/files/{file_id}",
                    json={"enabled": False},
                    headers=headers,
                )
                assert resp.status_code == 204, resp.text
                assert (await detail())["files"][0]["is_enabled"] is False
                # 文件没被删
                assert len((await detail())["files"]) == 1

                # 检索确实不再命中（走真实的 search 实现，不是断言 SQL 文本）
                ingestion = FileIngestionService(embedding_service=stub)
                disabled_hits = await ingestion.search(
                    query="测试", notebook_id=notebook_id, user_id=user
                )
                assert disabled_hits == [], f"停用后仍检索到内容：{disabled_hits}"

                # 重新启用 → 恢复命中
                resp = await client.patch(
                    f"/api/notebooks/{notebook_id}/files/{file_id}",
                    json={"enabled": True},
                    headers=headers,
                )
                assert resp.status_code == 204
                enabled_hits = await ingestion.search(
                    query="测试", notebook_id=notebook_id, user_id=user
                )
                assert enabled_hits, "重新启用后应当能检索到内容"
                # 检索结果要能定位回原文：file_id 指向这条命中的文件；
                # DOCX 没有页概念，page_number 必须是 NULL（不是 0/1）
                assert str(enabled_hits[0]["file_id"]) == file_id
                assert enabled_hits[0]["page_number"] is None
        finally:
            await cleanup_user(db, user)


@pytest.mark.asyncio
async def test_toggle_others_file_is_rejected(monkeypatch, tmp_path):
    """对别人的笔记本开关文件必须被拒（归属校验先于操作）。"""
    alice, bob = unique_user("t_toggle_a"), unique_user("t_toggle_b")
    async with make_db() as db:
        try:
            async with make_client(monkeypatch, db, tmp_path / "store") as (
                client,
                _nb,
                fs,
                stub,
            ):
                alice_headers = headers_for(alice)
                notebook_id = await _create_notebook(client, alice_headers)
                uploaded = await _upload(client, notebook_id, alice_headers)
                file_id = uploaded.json()["file_id"]

                resp = await client.patch(
                    f"/api/notebooks/{notebook_id}/files/{file_id}",
                    json={"enabled": False},
                    headers=headers_for(bob),
                )
                assert resp.status_code == 404, resp.text
        finally:
            await cleanup_user(db, alice)
            await cleanup_user(db, bob)
