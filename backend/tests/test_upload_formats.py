"""新后缀（.md / .markdown / .txt）的上传 → 入库 → 检索（真实 PostgreSQL）。

验收对应（施工单 §6「上传」那一行）：三种后缀都能上传、入库、被检索命中。
embedding 用内存替身（`StubEmbedding` 返回常量向量），所以检索命中是「向量索引
这条路通不通」的断言，不是「语义相关度好不好」的断言——后者要真模型，不在这里跑。
"""

import uuid

import pytest

from notebook_test_utils import (
    cleanup_user,
    db_available,
    fetch_all,
    headers_for,
    make_client,
    make_db,
    requires_db,
    unique_user,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not db_available(), reason="需要真实 PostgreSQL（入库与检索都是 SQL）"
    ),
]

MARKDOWN = """# 第3章 词法分析

本章讲词法分析的两条实现路线：工具生成与手工实现。

## 3.1 用工具生成

```bash
# 这不是标题，是 shell 注释
flex -o lex.yy.c lex.l
```

生成版只要写好正则，剩下的状态机交给 flex。

## 3.2 手工实现

手工版要自己写状态转换表，好处是能把每一步的错误恢复都按作业要求定制。
"""

TXT = "操作系统第 3 章作业。\n\n" + "请写出 FCFS 与 SJF 的平均周转时间计算过程。" * 30


async def _create_notebook(client, headers, title="新后缀上传") -> str:
    resp = await client.post("/api/notebooks", json={"title": title}, headers=headers)
    assert resp.status_code == 200, resp.text
    return resp.json()["notebook_id"]


async def _upload(client, notebook_id, headers, filename, content, mime):
    return await client.post(
        f"/api/notebooks/{notebook_id}/files",
        headers=headers,
        files={"file": (filename, content, mime)},
    )


@requires_db
@pytest.mark.asyncio
async def test_markdown_upload_is_stored_with_sections_and_searchable(
    monkeypatch, tmp_path
):
    """`.md`：入库带 section_idx / heading_path / structure_source=heading，检索能命中。"""
    user = unique_user()
    async with make_db() as db:
        try:
            async with make_client(monkeypatch, db, tmp_path / "store") as (
                client,
                _nb,
                file_service,
                _stub,
            ):
                headers = headers_for(user)
                notebook_id = await _create_notebook(client, headers)

                response = await _upload(
                    client, notebook_id, headers, "lex.md", MARKDOWN.encode(), "text/markdown"
                )
                assert response.status_code == 200, response.text
                body = response.json()
                file_id = uuid.UUID(body["file_id"])
                assert body["category"] == "material", "Markdown 归 material，不是 exam"

                rows = await fetch_all(
                    db,
                    """
                    SELECT chunk_index, section_idx, heading_path
                    FROM chunks WHERE file_id = :fid ORDER BY chunk_index
                    """,
                    {"fid": file_id},
                )
                assert rows
                assert {row["heading_path"] for row in rows} == {
                    "第3章 词法分析",
                    "第3章 词法分析 > 3.1 用工具生成",
                    "第3章 词法分析 > 3.2 手工实现",
                }
                assert all(row["section_idx"] is not None for row in rows)

                meta = await fetch_all(
                    db,
                    "SELECT chunker_version, structure_source, doc_type FROM files "
                    "WHERE id = :fid",
                    {"fid": file_id},
                )
                assert meta[0]["doc_type"] == "md"
                assert meta[0]["chunker_version"] == 2
                assert meta[0]["structure_source"] == "heading"

                hits = await file_service.ingestion_service.search(
                    query="词法分析", notebook_id=notebook_id, user_id=user
                )
                assert hits, "上传后的 Markdown 没被检索到"
                assert {str(hit["file_id"]) for hit in hits} == {body["file_id"]}
                assert any("词法分析" in hit["content"] for hit in hits)
        finally:
            await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_txt_upload_is_stored_without_structure_and_searchable(
    monkeypatch, tmp_path
):
    """`.txt`：没有结构也进得来，structure_source=none，section_idx 仍是 0（整份一节）。"""
    user = unique_user()
    async with make_db() as db:
        try:
            async with make_client(monkeypatch, db, tmp_path / "store") as (
                client,
                _nb,
                file_service,
                _stub,
            ):
                headers = headers_for(user)
                notebook_id = await _create_notebook(client, headers)

                response = await _upload(
                    client, notebook_id, headers, "hw.txt", TXT.encode(), "text/plain"
                )
                assert response.status_code == 200, response.text
                body = response.json()
                file_id = uuid.UUID(body["file_id"])
                assert body["chunk_count"] > 1

                rows = await fetch_all(
                    db,
                    "SELECT section_idx, heading_path, length(content) AS size "
                    "FROM chunks WHERE file_id = :fid",
                    {"fid": file_id},
                )
                assert all(row["section_idx"] == 0 for row in rows)
                assert all(row["heading_path"] is None for row in rows)
                assert all(row["size"] <= 400 for row in rows)

                meta = await fetch_all(
                    db,
                    "SELECT chunker_version, structure_source FROM files WHERE id = :fid",
                    {"fid": file_id},
                )
                assert meta[0]["structure_source"] == "none"
                assert meta[0]["chunker_version"] == 2

                hits = await file_service.ingestion_service.search(
                    query="平均周转时间", notebook_id=notebook_id, user_id=user
                )
                assert hits, "上传后的 TXT 没被检索到"
                assert {str(hit["file_id"]) for hit in hits} == {body["file_id"]}
        finally:
            await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_markdown_exam_category_keeps_whole_text(monkeypatch, tmp_path):
    """`.md` 走试卷路径时整份一段、不向量化——新后缀不能把试卷路径弄挂。"""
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
                notebook_id = await _create_notebook(client, headers)

                response = await client.post(
                    f"/api/notebooks/{notebook_id}/files",
                    headers=headers,
                    data={"category": "exam"},
                    files={"file": ("exam.md", MARKDOWN.encode(), "text/markdown")},
                )
                assert response.status_code == 200, response.text
                assert response.json()["chunk_count"] == 1
                assert stub.batch_calls == 0, "试卷不该向量化"
        finally:
            await cleanup_user(db, user)
