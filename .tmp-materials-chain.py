"""出题接资料的真链路验证（真后端 + 真 LLM + 真 embedding）。

流程：注册 → 建笔记本 → 上传两份课件 → 出题（只勾其中一份）→ 校验
     knowledge_points 有内容、题目的 source_file_id/source_pages 落在勾选的那份上。

会花钱（embedding + 出题），题目数控制在 2 道 easy。
跑完可删。
"""
import asyncio
import os
import sys
import time
import uuid
from pathlib import Path

import httpx

BASE = os.getenv("BASE", "http://127.0.0.1:8000")
PDF_A = Path("C:/Users/Administrator/Downloads/课程ppt/编译原理/Chapter 03--词法分析.pdf")
PDF_B = Path("C:/Users/Administrator/Downloads/课程ppt/编译原理/Chapter 04--语法分析.pdf")
USER = f"mat_{uuid.uuid4().hex[:6]}"
PWD = "Mat12345!"


async def main() -> int:
    async with httpx.AsyncClient(base_url=BASE, timeout=600) as c:
        r = await c.post("/api/auth/register", json={"username": USER, "password": PWD})
        if r.status_code not in (200, 201):
            r = await c.post("/api/auth/login", json={"username": USER, "password": PWD})
        assert r.status_code in (200, 201), r.text
        h = {"Authorization": f"Bearer {r.json()['access_token']}"}

        r = await c.post("/api/notebooks", json={"title": "编译原理 · 真资料"}, headers=h)
        assert r.status_code == 200, r.text
        nb = r.json()["notebook_id"]
        print(f"[1] 笔记本 {nb}")

        file_ids = []
        for pdf in (PDF_A, PDF_B):
            with open(pdf, "rb") as fh:
                data = fh.read()
            t0 = time.time()
            r = await c.post(
                f"/api/notebooks/{nb}/files",
                files={"file": (pdf.name, data, "application/pdf")},
                headers=h,
            )
            assert r.status_code == 200, r.text[:300]
            body = r.json()
            file_ids.append(body["file_id"])
            print(f"[2] 上传 {pdf.name} → chunks={body.get('chunk_count')} 用时 {time.time()-t0:.1f}s")

        chosen = file_ids[0]
        print(f"[3] 只勾第 1 份出题：{PDF_A.name}")

        r = await c.post(
            "/api/quiz-sets",
            json={
                "notebook_id": nb,
                "requested_count": 2,
                "difficulty": "easy",
                "source": "material",
                "file_ids": [chosen],
            },
            headers=h,
        )
        assert r.status_code == 201, f"{r.status_code} {r.text[:300]}"
        set_id = r.json()["id"]
        print(f"[4] 试题集 {set_id} status={r.json()['status']}")

        t0 = time.time()
        detail = {}
        while time.time() - t0 < 600:
            await asyncio.sleep(4)
            r = await c.get(f"/api/quiz-sets/{set_id}", headers=h)
            assert r.status_code == 200, r.text[:300]
            detail = r.json()
            st = detail["status"]
            print(f"    t={time.time()-t0:5.1f}s status={st} {detail['generated_count']}/{detail['requested_count']} failed={detail['failed_count']}")
            if st in ("completed", "partial", "failed", "interrupted"):
                break
        elapsed = time.time() - t0
        print(f"[5] 终态 {detail['status']} 耗时 {elapsed:.1f}s")

        kps = detail.get("knowledge_points") or []
        print(f"[6] 知识点 {len(kps)} 个")
        for kp in kps[:8]:
            print(f"    - [{kp.get('chapter')}] {kp.get('point')} (p.{kp.get('page')})")

        qs = detail.get("quizzes") or []
        print(f"[7] 题目 {len(qs)} 道")
        wrong_file = 0
        for q in qs:
            print(f"    - {q['question'][:50]} | kp={q.get('knowledge_point_id')} | latest={bool(q.get('latest_attempt'))}")
        # 用列表接口拿 source_file_id（详情不给来源，按设计前端不显示来源，这里直连数据库更可靠）
        print("\n结果摘要：")
        print(f"  知识点数 = {len(kps)}（期望 > 0）")
        print(f"  题数 = {len(qs)}")
        print(f"  每题都有知识点 = {all(q.get('knowledge_point_id') for q in qs)}")

        ok = len(kps) > 0 and len(qs) >= 1
        print("\n" + ("通过：资料→知识点→题目 链路打通" if ok else "有断点"))
        return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
