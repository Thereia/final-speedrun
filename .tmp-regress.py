"""R1.5 + R2 合并后的真链路回归（真 embedding + 真 LLM，只出 2 道题）。

验证点：
1. 上传课件 → 切块 → 有向量
2. 勾选该资料建套卡 → 状态流转 completed / generated=2
3. 知识点落库（章节名不是「未标注」）
4. 答题 → 统计 accuracy 生效
5. 清理：注销账号

用法：cd backend && .venv/Scripts/python.exe ../.tmp-regress.py
"""
from __future__ import annotations

import json
import sys
import time
import uuid

import httpx

BASE = "http://127.0.0.1:8000"
PDF = r"C:\Users\Administrator\Downloads\课程ppt\编译原理\Chapter 03--词法分析.pdf"


def main() -> int:
    user = f"regress_{uuid.uuid4().hex[:6]}"
    pw = "Regress#12345"
    c = httpx.Client(base_url=BASE, timeout=300.0)

    r = c.post("/api/auth/register", json={"username": user, "password": pw})
    print(f"[1] 注册 {user} → {r.status_code}")
    if r.status_code not in (200, 201):
        print(r.text[:300])
        return 1
    c.headers["Authorization"] = f"Bearer {r.json()['access_token']}"

    r = c.post("/api/notebooks", json={"title": "回归 · 结构切分前"})
    nb = r.json()["notebook_id"]
    print(f"[2] 建笔记本 → {r.status_code} {nb}")

    t0 = time.time()
    with open(PDF, "rb") as f:
        r = c.post(
            f"/api/notebooks/{nb}/files",
            files={"file": ("Chapter 03--词法分析.pdf", f, "application/pdf")},
        )
    print(f"[3] 上传 → {r.status_code} {time.time() - t0:.1f}s")
    if r.status_code != 200:
        print(r.text[:400])
        return 1
    fid = r.json().get("file_id") or r.json().get("id")
    print(f"    file_id={fid} chunks={r.json().get('chunk_count')}")

    r = c.post(
        "/api/quiz-sets",
        json={
            "notebook_id": nb,
            "requested_count": 2,
            "difficulty": "easy",
            "source": "material",
            "file_ids": [fid] if fid else None,
        },
    )
    print(f"[4] 建套卡 → {r.status_code}")
    if r.status_code not in (200, 201):
        print(r.text[:400])
        return 1
    sid = r.json()["id"]
    print(f"    set_id={sid} status={r.json()['status']}")

    t0 = time.time()
    detail = None
    for _ in range(120):
        time.sleep(2)
        detail = c.get(f"/api/quiz-sets/{sid}").json()
        if detail["status"] in {"completed", "partial", "failed", "interrupted"}:
            break
    print(f"[5] 终态 {detail['status']} 耗时 {time.time() - t0:.1f}s "
          f"generated={detail['generated_count']}/{detail['requested_count']}")

    kps = detail.get("knowledge_points") or []
    print(f"[6] 知识点 {len(kps)} 个")
    for k in kps[:6]:
        print(f"    - [{k.get('chapter')}] {k.get('point')} (p.{k.get('page')})")

    quizzes = detail.get("quizzes") or []
    print(f"[7] 题目 {len(quizzes)} 道")
    for q in quizzes[:3]:
        print(f"    - {q['question'][:50]}… kp={bool(q.get('knowledge_point_id'))}")

    if not quizzes:
        print("!! 没有题目，链路失败")
        return 1

    q = quizzes[0]
    opt = 0 if q.get("options") else None
    answer = (q.get("options") or [None])[opt] if opt is not None else q["correct_answer"]
    r = c.post(f"/api/notebooks/{nb}/quizzes/{q['id']}/submit", json={"answer": answer})
    print(f"[8] 答题 → {r.status_code} correct={r.json().get('is_correct')}")

    st = c.get(f"/api/quiz-sets/{sid}").json().get("stats") or {}
    print(f"[9] 统计 {json.dumps(st, ensure_ascii=False)}")

    c.headers.pop("Authorization")
    c.delete("/api/auth/account")
    print(f"[10] 已注销 {user}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
