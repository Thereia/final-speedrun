"""真实 PG + Redis 下的文档链路验收：上传 → 列表（缓存）→ 删除 → 列表 / 检索复查。

覆盖验收标准：
1. 上传返回真实切片数、标题为原始文件名 stem，列表缓存写入 Redis
2. DELETE 删 documents 行 + document_chunks + uploads/ 落盘文件 + 两个列表缓存 key
3. 删别人的文档 403、删不存在的 404（含统一 envelope）
4. 删除后立刻查列表不再包含该文档（缓存被主动失效，不是等 TTL）
5. 删除后检索不再命中该文档切片
6. 并发删除同一文档：一个 200、一个 404，不出现 500

用法（后端服务在 8200 端口）：
    cd backend
    .venv\\Scripts\\python.exe -m uvicorn main:app --host 127.0.0.1 --port 8200
    .venv\\Scripts\\python.exe tests/smoke_documents_delete.py

脚本会创建临时用户与临时文档，并在结束时删掉自己造的数据。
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

BASE = "http://127.0.0.1:8200/api"
DOC = BACKEND_ROOT / "tests" / "fixtures" / "os-ch3-scheduling.docx"
DOC_TITLE = DOC.stem

ok = fail = 0


def check(name: str, cond: bool, extra: str = "") -> None:
    global ok, fail
    if cond:
        ok += 1
        print(f"  PASS  {name}")
    else:
        fail += 1
        print(f"  FAIL  {name}  {extra}")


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


def upload(c: httpx.Client, headers: dict[str, str]) -> dict:
    with open(DOC, "rb") as f:
        r = c.post(
            "/documents/upload",
            headers=headers,
            files={
                "file": (
                    DOC.name,
                    f,
                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                )
            },
            params={"category": "课件"},
        )
    if r.status_code != 200:
        raise SystemExit(f"upload failed: {r.status_code} {r.text[:300]}")
    return r.json()


def _fresh_engine():
    """脚本里每次 asyncio.run 都会新建事件循环，连接池不能跨循环复用。"""
    from sqlalchemy.ext.asyncio import create_async_engine
    from sqlalchemy.pool import NullPool

    from config import get_settings

    return create_async_engine(get_settings().database_url, poolclass=NullPool)


async def _db_fetch(sql: str, params: dict):
    engine = _fresh_engine()
    try:
        async with engine.connect() as conn:
            result = await conn.execute(text(sql), params)
            return result.first()
    finally:
        await engine.dispose()


async def db_row_counts(document_id: str) -> tuple[int, int]:
    """直接查库确认级联删除真的落到了 PostgreSQL。"""
    doc_uuid = uuid.UUID(document_id)
    docs_row = await _db_fetch(
        "SELECT COUNT(*) FROM documents WHERE id = :id", {"id": doc_uuid}
    )
    chunks_row = await _db_fetch(
        "SELECT COUNT(*) FROM document_chunks WHERE document_id = :id",
        {"id": doc_uuid},
    )
    return docs_row[0], chunks_row[0]


async def db_document_file_path(document_id: str) -> str:
    row = await _db_fetch(
        "SELECT file_path FROM documents WHERE id = :id",
        {"id": uuid.UUID(document_id)},
    )
    return row[0] if row else ""


async def db_list_count_for_user(user_id: str) -> int:
    row = await _db_fetch(
        "SELECT COUNT(*) FROM documents WHERE user_id = :uid", {"uid": user_id}
    )
    return row[0]


async def concurrent_delete_statuses(
    base: str, document_id: str, headers: dict[str, str]
) -> list[int]:
    async with httpx.AsyncClient(base_url=base, trust_env=False, timeout=30) as ac:
        responses = await asyncio.gather(
            ac.delete(f"/documents/{document_id}", headers=headers),
            ac.delete(f"/documents/{document_id}", headers=headers),
            return_exceptions=True,
        )
    statuses = []
    for resp in responses:
        statuses.append(getattr(resp, "status_code", 0))
    return sorted(statuses)


def main() -> int:
    c = httpx.Client(base_url=BASE, trust_env=False, timeout=300)

    print("[1] 注册两个临时用户")
    alice, alice_headers = register_and_login(c, "smoke_del")
    bob, bob_headers = register_and_login(c, "smoke_del_other")
    check("两个用户注册登录成功", bool(alice and bob))

    print("\n[2] 上传文档（解析 + 切片 + 向量化）")
    first = upload(c, alice_headers)
    first_id = first["document_id"]
    check("upload 返回 document_id", bool(first_id), str(first))
    check("chunks 为真实切片数（>0）", int(first.get("chunks", 0)) > 0, str(first))
    check("title 为原始文件名 stem", first.get("title") == DOC_TITLE, str(first))

    print("\n[3] 删除前：列表（同时写缓存）与检索命中")
    before_list = c.get("/documents/list", headers=alice_headers)
    check("list 200", before_list.status_code == 200, before_list.text[:200])
    before_docs = before_list.json()["documents"]
    check(
        "列表包含刚上传的文档",
        any(d["document_id"] == first_id for d in before_docs),
        str(before_docs)[:300],
    )
    # 第二次请求走缓存；删除后如果还是这份缓存，说明失效没做
    c.get("/documents/list", headers=alice_headers)

    before_search = c.get(
        "/documents/search",
        headers=alice_headers,
        params={"query": "时间片轮转的响应时间上界是多少", "limit": 5},
    )
    check("search 200", before_search.status_code == 200, before_search.text[:200])
    before_hits = before_search.json().get("results", [])
    check(
        "删除前检索命中该文档切片",
        any(hit.get("doc_title") == DOC_TITLE for hit in before_hits),
        f"hits={len(before_hits)}",
    )

    file_path = asyncio.run(db_document_file_path(first_id))
    check("落盘文件存在", bool(file_path) and Path(file_path).exists(), file_path)
    docs_before, chunks_before = asyncio.run(db_row_counts(first_id))
    check(
        "库里 documents=1 且切片>0",
        docs_before == 1 and chunks_before > 0,
        f"docs={docs_before} chunks={chunks_before}",
    )

    print("\n[4] 越权与不存在：403 / 404 与统一 envelope")
    r = c.delete(f"/documents/{first_id}", headers=bob_headers)
    check("删别人的文档 403", r.status_code == 403, f"{r.status_code} {r.text[:200]}")
    env403 = r.json()
    check(
        "403 envelope 含 code/message/trace_id",
        env403.get("code") == 403
        and bool(env403.get("message"))
        and bool(env403.get("trace_id")),
        str(env403),
    )
    after_403_docs, after_403_chunks = asyncio.run(db_row_counts(first_id))
    check(
        "403 请求没有动数据",
        after_403_docs == docs_before and after_403_chunks == chunks_before,
        f"docs={after_403_docs} chunks={after_403_chunks}",
    )

    r = c.delete(f"/documents/{uuid.uuid4()}", headers=alice_headers)
    check("删不存在的文档 404", r.status_code == 404, f"{r.status_code} {r.text[:200]}")
    check("404 envelope 含 code/message/trace_id", r.json().get("code") == 404)

    r = c.delete("/documents/not-a-uuid", headers=alice_headers)
    check("非法 id 返回 404 而不是 500", r.status_code == 404, str(r.status_code))

    print("\n[5] 正式删除：级联清理 + 缓存主动失效")
    r = c.delete(f"/documents/{first_id}", headers=alice_headers)
    check("delete 200", r.status_code == 200, f"{r.status_code} {r.text[:200]}")

    docs_after, chunks_after = asyncio.run(db_row_counts(first_id))
    check("documents 行已删", docs_after == 0, f"docs={docs_after}")
    check("document_chunks 已级联删", chunks_after == 0, f"chunks={chunks_after}")
    check("uploads/ 落盘文件已清理", not Path(file_path).exists(), file_path)

    after_list = c.get("/documents/list", headers=alice_headers)
    check("删除后 list 200", after_list.status_code == 200, after_list.text[:200])
    after_docs = after_list.json()["documents"]
    check(
        "删除后列表立刻不含该文档（不是等 TTL）",
        all(d["document_id"] != first_id for d in after_docs),
        str(after_docs)[:300],
    )
    check("删除后该用户库里文档数为 0", asyncio.run(db_list_count_for_user(alice)) == 0)

    after_search = c.get(
        "/documents/search",
        headers=alice_headers,
        params={"query": "时间片轮转的响应时间上界是多少", "limit": 5},
    )
    check("删除后 search 200", after_search.status_code == 200, after_search.text[:200])
    after_hits = after_search.json().get("results", [])
    check(
        "删除后检索不再命中该文档切片",
        all(hit.get("doc_title") != DOC_TITLE for hit in after_hits),
        f"hits={len(after_hits)}",
    )

    print("\n[6] 并发删除同一文档：一个 200、一个 404，不出现 500")
    second = upload(c, alice_headers)
    second_id = second["document_id"]
    statuses = asyncio.run(concurrent_delete_statuses(BASE, second_id, alice_headers))
    check(
        "并发删除结果为 [200, 404]",
        statuses == [200, 404],
        f"statuses={statuses}",
    )
    check("并发删除没有 500", 500 not in statuses, f"statuses={statuses}")
    docs2, chunks2 = asyncio.run(db_row_counts(second_id))
    check(
        "并发删除后数据清干净",
        docs2 == 0 and chunks2 == 0,
        f"docs={docs2} chunks={chunks2}",
    )

    print("\n[7] 清理临时用户留下的数据")
    for doc in c.get("/documents/list", headers=alice_headers).json()["documents"]:
        c.delete(f"/documents/{doc['document_id']}", headers=alice_headers)
    check("临时用户文档已清空", asyncio.run(db_list_count_for_user(alice)) == 0)

    c.close()
    print(f"\n结果: {ok} passed, {fail} failed")
    print(f"临时用户: {alice} / {bob}")
    return 0 if fail == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
