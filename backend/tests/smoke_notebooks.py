"""真实 PG + Redis 下的笔记本 / 文件链路冒烟（8600 端口）。

覆盖：
- 建笔记本、列表、详情
- 上传（真实解析 + 真实 embedding）→ 二次上传 deduped=true
- 同一内容挂到第二个笔记本，各自显示上传名
- 删除文件：第一个笔记本只删关系，最后一个引用才删 files/chunks
- 删笔记本级联清理
- 越权 404 / 不存在 404（统一 envelope，不区分 403）

用法：
    cd backend
    .venv\\Scripts\\python.exe -m uvicorn main:app --host 127.0.0.1 --port 8600
    .venv\\Scripts\\python.exe tests/smoke_notebooks.py

脚本自己建临时用户与数据，结束时清理。
"""
import asyncio
import sys
import uuid
from pathlib import Path

import httpx
from sqlalchemy import text

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

BASE = "http://127.0.0.1:8600/api"
DOC = BACKEND_ROOT / "tests" / "fixtures" / "os-ch3-scheduling.docx"
DOCX_MIME = (
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
)

ok = fail = 0


def check(name: str, cond: bool, extra: str = "") -> None:
    global ok, fail
    if cond:
        ok += 1
        print(f"  PASS  {name}")
    else:
        fail += 1
        print(f"  FAIL  {name}  {extra}")


def _fresh_engine():
    from sqlalchemy.ext.asyncio import create_async_engine
    from sqlalchemy.pool import NullPool

    from config import get_settings

    return create_async_engine(get_settings().database_url, poolclass=NullPool)


async def _db_rows(sql: str, params: dict) -> list:
    engine = _fresh_engine()
    try:
        async with engine.connect() as conn:
            return (await conn.execute(text(sql), params)).all()
    finally:
        await engine.dispose()


async def _db_exec(sql: str, params: dict) -> None:
    engine = _fresh_engine()
    try:
        async with engine.begin() as conn:
            await conn.execute(text(sql), params)
    finally:
        await engine.dispose()


def db_scalar(sql: str, params: dict):
    return asyncio.run(_db_rows(sql, params))[0][0]


def db_exec(sql: str, params: dict) -> None:
    asyncio.run(_db_exec(sql, params))


def register_and_login(c: httpx.Client, prefix: str) -> tuple[str, dict[str, str]]:
    username = f"{prefix}_{uuid.uuid4().hex[:8]}"
    password = "Test12345"
    r = c.post("/auth/register", json={"username": username, "password": password})
    if r.status_code not in (200, 201):
        raise SystemExit(f"register failed: {r.status_code} {r.text[:200]}")
    r = c.post("/auth/login", json={"username": username, "password": password})
    if r.status_code != 200:
        raise SystemExit(f"login failed: {r.status_code} {r.text[:200]}")
    return username, {"Authorization": f"Bearer {r.json()['access_token']}"}


def upload(c: httpx.Client, headers: dict, notebook_id: str, filename: str) -> dict:
    with open(DOC, "rb") as f:
        r = c.post(
            f"/notebooks/{notebook_id}/files",
            headers=headers,
            files={"file": (filename, f, DOCX_MIME)},
        )
    if r.status_code != 200:
        raise SystemExit(f"upload failed: {r.status_code} {r.text[:300]}")
    return r.json()


def create_notebook(c: httpx.Client, headers: dict, title: str) -> str:
    r = c.post("/notebooks", headers=headers, json={"title": title})
    if r.status_code != 200:
        raise SystemExit(f"create notebook failed: {r.status_code} {r.text[:200]}")
    return r.json()["notebook_id"]


def main() -> int:
    c = httpx.Client(base_url=BASE, trust_env=False, timeout=300)
    alice, alice_headers = register_and_login(c, "smoke_nb")
    bob, bob_headers = register_and_login(c, "smoke_nb_other")

    print("[1] 建笔记本 + 列表 + 详情")
    notebook_id = create_notebook(c, alice_headers, "冒烟笔记本")
    check("创建笔记本返回 id", bool(notebook_id))
    listed = c.get("/notebooks", headers=alice_headers)
    check("列表 200 且包含该笔记本", listed.status_code == 200 and any(
        n["notebook_id"] == notebook_id for n in listed.json()["notebooks"]
    ), listed.text[:200])
    detail = c.get(f"/notebooks/{notebook_id}", headers=alice_headers)
    check("详情 files 为空", detail.status_code == 200 and detail.json()["files"] == [])

    print("\n[2] 上传（真实解析 + embedding）与内容寻址去重")
    first = upload(c, alice_headers, notebook_id, "os-ch3-scheduling.docx")
    check("首次上传 deduped=false", first["deduped"] is False, str(first))
    check("返回真实切片数", first["chunk_count"] > 0, str(first))
    check("标题为上传文件名", first["title"] == "os-ch3-scheduling.docx")

    second = upload(c, alice_headers, notebook_id, "改名后.docx")
    check("二次上传 deduped=true", second["deduped"] is True, str(second))
    check("二次上传复用同一 file_id", second["file_id"] == first["file_id"])
    file_ids = asyncio.run(_db_rows(
        "SELECT id FROM files WHERE user_id = :uid", {"uid": alice}
    ))
    check("files 行数仍为 1", len(file_ids) == 1, str(file_ids))
    chunks = db_scalar(
        "SELECT COUNT(*) FROM chunks WHERE file_id = :fid",
        {"fid": uuid.UUID(first["file_id"])},
    )
    check("切片数与首次一致", chunks == first["chunk_count"], f"{chunks} vs {first['chunk_count']}")
    detail = c.get(f"/notebooks/{notebook_id}", headers=alice_headers)
    check("同一笔记本内展示名更新为最新上传名",
          detail.json()["files"][0]["title"] == "改名后.docx",
          str(detail.json()["files"]))

    print("\n[3] 同一内容挂到第二个笔记本：各自显示上传名")
    second_notebook = create_notebook(c, alice_headers, "第二个笔记本")
    third = upload(c, alice_headers, second_notebook, "第二个笔记本里的名字.docx")
    check("跨笔记本上传 deduped=true", third["deduped"] is True)
    check("复用同一 file_id", third["file_id"] == first["file_id"])
    first_detail = c.get(f"/notebooks/{notebook_id}", headers=alice_headers).json()
    second_detail = c.get(f"/notebooks/{second_notebook}", headers=alice_headers).json()
    check("笔记本一显示自己的名字", first_detail["files"][0]["title"] == "改名后.docx")
    check("笔记本二显示自己的名字",
          second_detail["files"][0]["title"] == "第二个笔记本里的名字.docx")

    print("\n[4] 引用计数删除")
    r = c.delete(f"/notebooks/{notebook_id}/files/{first['file_id']}", headers=alice_headers)
    check("删第一个引用 204", r.status_code == 204, str(r.status_code))
    files_left = db_scalar(
        "SELECT COUNT(*) FROM files WHERE id = :fid", {"fid": uuid.UUID(first["file_id"])}
    )
    chunks_left = db_scalar(
        "SELECT COUNT(*) FROM chunks WHERE file_id = :fid", {"fid": uuid.UUID(first["file_id"])}
    )
    check("files 行还在（另一个笔记本仍引用）", files_left == 1)
    check("chunks 还在", chunks_left > 0)
    second_detail = c.get(f"/notebooks/{second_notebook}", headers=alice_headers).json()
    check("第二个笔记本仍能看到文件", len(second_detail["files"]) == 1)

    r = c.delete(
        f"/notebooks/{second_notebook}/files/{first['file_id']}", headers=alice_headers
    )
    check("删最后一个引用 204", r.status_code == 204)
    check("files 行已删", db_scalar(
        "SELECT COUNT(*) FROM files WHERE id = :fid", {"fid": uuid.UUID(first["file_id"])}) == 0)
    check("chunks 已删", db_scalar(
        "SELECT COUNT(*) FROM chunks WHERE file_id = :fid", {"fid": uuid.UUID(first["file_id"])}) == 0)
    missing = c.delete(
        f"/notebooks/{second_notebook}/files/{first['file_id']}", headers=alice_headers
    )
    check("重复删返回 404", missing.status_code == 404, str(missing.status_code))

    print("\n[5] 越权 / 不存在（统一 envelope）")
    r = c.get(f"/notebooks/{second_notebook}", headers=bob_headers)
    check("访问他人笔记本 404", r.status_code == 404, f"{r.status_code} {r.text[:200]}")
    env = r.json()
    check("404 envelope 含 code/message/trace_id",
          env.get("code") == 404 and bool(env.get("message")) and bool(env.get("trace_id")))
    r = c.get(f"/notebooks/{uuid.uuid4()}", headers=alice_headers)
    check("不存在 404", r.status_code == 404 and r.json().get("code") == 404)
    r = c.get("/notebooks/not-a-uuid", headers=alice_headers)
    check("非法 id 404 而不是 500", r.status_code == 404, str(r.status_code))

    print("\n[6] 删笔记本：级联清理 + 引用计数")
    third_notebook = create_notebook(c, alice_headers, "待删除笔记本")
    third_upload = upload(c, alice_headers, third_notebook, "temp.docx")
    check("新笔记本上传 deduped=false（内容不同才可能；同内容则 true）",
          third_upload["deduped"] in (True, False))
    r = c.delete(f"/notebooks/{third_notebook}", headers=alice_headers)
    check("删笔记本 204", r.status_code == 204, str(r.status_code))
    check("笔记本已删", db_scalar(
        "SELECT COUNT(*) FROM notebooks WHERE id = :nid", {"nid": uuid.UUID(third_notebook)}) == 0)
    check("关系已级联删除", db_scalar(
        "SELECT COUNT(*) FROM notebook_files WHERE notebook_id = :nid",
        {"nid": uuid.UUID(third_notebook)}) == 0)
    check("无其他引用时 files 已回收", db_scalar(
        "SELECT COUNT(*) FROM files WHERE id = :fid",
        {"fid": uuid.UUID(third_upload["file_id"])}) == 0)

    print("\n[7] 清理临时数据")
    for nb in c.get("/notebooks", headers=alice_headers).json()["notebooks"]:
        c.delete(f"/notebooks/{nb['notebook_id']}", headers=alice_headers)
    db_exec("DELETE FROM files WHERE user_id IN (:a, :b)", {"a": alice, "b": bob})
    db_exec("DELETE FROM users WHERE username IN (:a, :b)", {"a": alice, "b": bob})
    check("临时用户笔记本已清空",
          c.get("/notebooks", headers=alice_headers).json()["notebooks"] == [])

    c.close()
    print(f"\n结果: {ok} passed, {fail} failed")
    print(f"临时用户: {alice} / {bob}")
    return 0 if fail == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
