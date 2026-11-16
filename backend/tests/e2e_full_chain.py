"""完整链路验收：注册 → 登录 → 上传 → 分块 → 向量化 → 检索 → Agent 作答。

用真实 PG + Redis + opencode(deepseek-v4.1-flash) + 智谱 embedding-3。
"""
import json
import sys
import uuid

import httpx

BASE = "http://127.0.0.1:8000/api"
DOC = "tests/fixtures/os-ch3-scheduling.docx"
c = httpx.Client(base_url=BASE, trust_env=False, timeout=300)

ok = fail = 0


def check(name: str, cond: bool, extra: str = "") -> None:
    global ok, fail
    if cond:
        ok += 1
        print(f"  PASS  {name}")
    else:
        fail += 1
        print(f"  FAIL  {name}  {extra}")


u = f"e2e_{uuid.uuid4().hex[:8]}"
pw = "Test12345"

print("[1] 注册 + 登录")
r = c.post("/auth/register", json={"username": u, "password": pw})
check("register", r.status_code in (200, 201), r.text[:200])
r = c.post("/auth/login", json={"username": u, "password": pw})
check("login", r.status_code == 200, r.text[:200])
token = r.json()["access_token"]
H = {"Authorization": f"Bearer {token}"}

print("\n[2] 上传文档（解析 + 分块 + 向量化，同步）")
with open(DOC, "rb") as f:
    r = c.post(
        "/documents/upload",
        headers=H,
        files={"file": ("os-ch3-scheduling.docx", f,
                        "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
        data={"category": "课件"},
    )
check("upload 200", r.status_code == 200, r.text[:400])
if r.status_code != 200:
    print("\n上传失败，后续跳过")
    sys.exit(1)
upload = r.json()
print("       返回:", json.dumps(upload, ensure_ascii=False)[:300])
doc_id = upload.get("document_id") or upload.get("id")
chunk_count = upload.get("chunk_count") or upload.get("chunks")
check("拿到 document_id", bool(doc_id), str(upload))
check("产生了切片", bool(chunk_count) and int(chunk_count) > 0, f"chunk_count={chunk_count}")

print("\n[3] 文档列表（含缓存）")
r = c.get("/documents/list", headers=H)
check("list 200", r.status_code == 200, r.text[:200])
docs = r.json().get("documents", [])
check("列表含刚上传的文档", any(d.get("id") == doc_id or d.get("document_id") == doc_id for d in docs),
      json.dumps(docs, ensure_ascii=False)[:300])
r2 = c.get("/documents/list", headers=H)  # 第二次走缓存
check("缓存后仍一致", r2.status_code == 200 and r2.json() == r.json())

print("\n[4] 向量检索（限定该文档）")
r = c.get("/documents/search", headers=H,
          params={"query": "时间片轮转的响应时间上界是多少", "limit": 3})
check("search 200", r.status_code == 200, r.text[:300])
hits = r.json().get("results", r.json() if isinstance(r.json(), list) else [])
print(f"       命中 {len(hits)} 条")
for i, h in enumerate(hits[:3], 1):
    preview = (h.get("content") or "")[:70].replace("\n", " ")
    print(f"         {i}. score={h.get('score') or h.get('similarity')} | {preview}")
check("有检索结果", len(hits) > 0)

print("\n[5] Agent 对话（路径C，限定该文档）")
session = f"e2e-sess-{uuid.uuid4().hex[:8]}"
r = c.post("/chat/", headers=H, json={
    "session_id": session,
    "message": "按讲义内容，时间片轮转里最坏响应时间怎么算？举例说明。",
    "learning_path": "C",
    "document_ids": [doc_id],
})
check("chat 200", r.status_code == 200, r.text[:500])
if r.status_code == 200:
    body = r.json()
    print("\n       --- Agent 回复 ---")
    for line in (body.get("response") or "").splitlines():
        print("       " + line)
    print("       ------------------")
    print("       knowledge_points:", body.get("knowledge_points"))
    print("       selected_tools:", body.get("selected_tools"))
    ans = (body.get("response") or "")
    check("回复非空", len(ans) > 20, ans[:100])
    check("回复引用了讲义内容（响应时间/时间片）",
          ("响应时间" in ans or "时间片" in ans), ans[:200])
    check("同会话返回同一 session_id", body.get("session_id") == session)

print("\n[6] 同会话追问（验证会话续接）")
r = c.post("/chat/", headers=H, json={
    "session_id": session,
    "message": "那 FCFS 的护航效应是什么？用讲义里的例子说。",
    "learning_path": "C",
    "document_ids": [doc_id],
})
check("追问 200", r.status_code == 200, r.text[:400])
if r.status_code == 200:
    ans2 = r.json().get("response") or ""
    print("\n       --- 追问回复 ---")
    for line in ans2.splitlines():
        print("       " + line)
    print("       ------------------")
    check("追问有内容", len(ans2) > 20)
    check("提到护航效应/组合", ("护航" in ans2 or "Convoy" in ans2 or "27" in ans2), ans2[:200])

print(f"\n结果: {ok} passed, {fail} failed")
print(f"测试用户: {u}   文档: {doc_id}   会话: {session}")
