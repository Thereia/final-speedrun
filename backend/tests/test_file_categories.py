"""两类上传路径：课件（切块+向量化）与试卷（按页原文，不向量化）。"""

import pytest

from conftest import headers_for, make_db, unique_user
from notebook_test_utils import (
    cleanup_user,
    docx_bytes,
    fetch_all,
    make_client,
)


async def _create_notebook(client, headers) -> str:
    resp = await client.post("/api/notebooks", json={"title": "分类测试"}, headers=headers)
    assert resp.status_code == 200, resp.text
    return resp.json()["notebook_id"]

pytestmark = pytest.mark.integration


async def _upload(client, notebook_id, headers, category: str):
    return await client.post(
        f"/api/notebooks/{notebook_id}/files",
        headers=headers,
        data={"category": category},
        files={
            "file": (
                "试卷.docx",
                docx_bytes(),
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
    )


@pytest.mark.asyncio
async def test_exam_upload_skips_embeddings_and_material_upload_does_not(monkeypatch, tmp_path):
    user = unique_user()
    async with make_db() as db:
        try:
            async with make_client(monkeypatch, db, tmp_path / "store") as (client, nb, _fs, stub):
                headers = headers_for(user)
                notebook_id = await _create_notebook(client, headers)

                material = await _upload(client, notebook_id, headers, "material")
                assert material.status_code == 200, material.text
                assert stub.batch_calls == 1
                assert material.json()["category"] == "material"

                exam = await _upload(client, notebook_id, headers, "exam")
                assert exam.status_code == 200, exam.text
                assert exam.json()["category"] == "exam"
                # 试卷不再调 embedding
                assert stub.batch_calls == 1

                rows = await fetch_all(
                    db,
                    "SELECT f.category, c.embedding IS NULL AS no_vec "
                    "FROM files f JOIN chunks c ON c.file_id = f.id "
                    "WHERE f.user_id = :uid ORDER BY f.category",
                    {"uid": user},
                )
                by_cat = {r["category"]: r["no_vec"] for r in rows}
                assert by_cat == {"exam": True, "material": False}

                # 详情接口必须把 category 带出来：前端靠它把课件/试卷分组，
                # 出站模型漏字段时 pydantic 会静默丢弃，列表就会全落到课件组。
                detail = await client.get(f"/api/notebooks/{notebook_id}", headers=headers)
                assert detail.status_code == 200, detail.text
                items = detail.json()["files"]
                assert len(items) == 2
                assert {item["category"] for item in items} == {"material", "exam"}

                # 试卷名单与按名读取
                ingestion = _fs.ingestion_service
                exams = await ingestion.list_exam_files(notebook_id, user)
                assert [e["title"] for e in exams] == ["试卷.docx"]
                text = await ingestion.read_document(notebook_id=notebook_id, user_id=user, name="试卷")
                assert "进程调度" in text
        finally:
            await cleanup_user(db, user)


@pytest.mark.asyncio
async def test_exam_dedupe_is_per_category(monkeypatch, tmp_path):
    user = unique_user()
    async with make_db() as db:
        try:
            async with make_client(monkeypatch, db, tmp_path / "store") as (client, _nb, _fs, stub):
                headers = headers_for(user)
                notebook_id = await _create_notebook(client, headers)

                first = await _upload(client, notebook_id, headers, "exam")
                second = await _upload(client, notebook_id, headers, "exam")
                assert second.json()["deduped"] is True
                assert stub.batch_calls == 0
        finally:
            await cleanup_user(db, user)
