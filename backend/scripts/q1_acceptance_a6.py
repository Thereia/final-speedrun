
from __future__ import annotations

import asyncio
import json
import sys
import uuid
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
for extra in (BACKEND_ROOT, BACKEND_ROOT / "tests"):
    if str(extra) not in sys.path:
        sys.path.insert(0, str(extra))

from sqlalchemy import text  # noqa: E402

from conftest import make_db, unique_user  # noqa: E402
from notebook_test_utils import (  # noqa: E402
    StubEmbedding,
    cleanup_user,
    docx_bytes,
    headers_for,
    make_client,
)

FIXTURE = BACKEND_ROOT / "tests" / "fixtures" / "os-ch3-scheduling.docx"
REQUESTED = 5
EXPECTED_MIN_POINTS = 4


class ScriptedChat:

    def __init__(self) -> None:
        self.calls: list[str] = []

    def text_with_finish_reason(
        self,
        messages,
        *,
        session_id=None,
        temperature=None,
        max_tokens=None,
        deadline_at=None,
        stage=None,
    ):
        prompt = messages[0]["content"]
        self.calls.append(prompt)
        if stage in ("knowledge_points", "file_knowledge_points"):
            fragments = prompt.count("[片段 ")
            points = [
                {"fragment": fragment, "point": f"考点{stage[0]}{fragment}-{slot}"}
                for fragment in range(1, fragments + 1)
                for slot in (1, 2)
            ]
            return json.dumps({"knowledge_points": points}, ensure_ascii=False), "stop"
        return (
            json.dumps(
                {
                    "question": f"这道题考什么（{uuid.uuid4().hex[:6]}）？",
                    "correct_answer": "调度算法",
                    "options": ["调度算法", "内存分配", "文件索引", "页面置换"],
                    "explanation": "片段里讲的就是调度。",
                },
                ensure_ascii=False,
            ),
            "stop",
        )


async def main() -> int:
    from modules.quiz import generation as generation_module
    from modules.quiz.generation import QuizGenerationService
    from modules.quiz.set_service import QuizSetService
    from workers.quiz_generation_worker import QuizGenerationWorker

    if not FIXTURE.exists():
        print(f"缺少夹具 {FIXTURE}")
        return 2

    user = unique_user("q1_a6")
    chat = ScriptedChat()
    generation_module.get_chat_client = lambda: chat

    async with make_db() as db:
        try:
            import tempfile

            with tempfile.TemporaryDirectory() as store:
                async with make_client(
                    _NoopMonkeypatch(), db, Path(store), stub=StubEmbedding()
                ) as (client, *_):
                    headers = headers_for(user)
                    created = await client.post(
                        "/api/notebooks", json={"title": "A6 按节分题"}, headers=headers
                    )
                    assert created.status_code == 200, created.text
                    notebook_id = created.json()["notebook_id"]

                    uploaded = await client.post(
                        f"/api/notebooks/{notebook_id}/files",
                        headers=headers,
                        data={"category": "material"},
                        files={
                            "file": (
                                FIXTURE.name,
                                docx_bytes(),
                                "application/vnd.openxmlformats-officedocument"
                                ".wordprocessingml.document",
                            )
                        },
                    )
                    assert uploaded.status_code == 200, uploaded.text
                    file_id = uploaded.json()["file_id"] if "file_id" in uploaded.json() else None
                    if file_id is None:
                        rows = await _fetch_all(
                            db,
                            "SELECT id::text FROM files WHERE user_id = :user",
                            {"user": user},
                        )
                        file_id = rows[0]["id"]

                    sections = await _fetch_all(
                        db,
                        """
                        SELECT section_idx,
                               MIN(heading_path) AS heading_path,
                               COUNT(*) AS chunk_count,
                               SUM(char_length(content)) AS char_total
                          FROM chunks
                         WHERE file_id = :file_id AND section_idx IS NOT NULL
                         GROUP BY section_idx
                         ORDER BY section_idx
                        """,
                        {"file_id": uuid.UUID(file_id)},
                    )
                    print(
                        f"夹具切出的节：{len(sections)} 个；"
                        f"非空节 {sum(1 for s in sections if (s['heading_path'] or '').strip())} 个"
                    )
                    for section in sections:
                        print(
                            f"  - section_idx={section['section_idx']:>2}  "
                            f"块数={section['chunk_count']:<3} "
                            f"字数={section['char_total']:<5} "
                            f"{section['heading_path']}"
                        )

                    sets = QuizSetService(session_factory=db)
                    quiz_set = await sets.create(
                        notebook_id=notebook_id,
                        user_id=user,
                        requested_count=REQUESTED,
                        source="material",
                        file_ids=[file_id],
                    )
                    worker = QuizGenerationWorker(
                        session_factory=db,
                        sets=sets,
                        generation=QuizGenerationService(session_factory=db),
                    )
                    await worker.process_quiz_set(quiz_set["id"])

                    rows = await _fetch_all(
                        db,
                        """
                        SELECT q.slot, kp.section_idx, kp.chapter, kp.point,
                               kp.point_id
                          FROM quizzes q
                          JOIN quiz_set_knowledge_points kp
                            ON kp.id = q.knowledge_point_id
                         WHERE q.set_id = :set_id
                         ORDER BY q.slot
                        """,
                        {"set_id": uuid.UUID(quiz_set["id"])},
                    )
                    status = (
                        await _fetch_all(
                            db,
                            "SELECT status, error_message FROM quiz_sets WHERE id = :id",
                            {"id": uuid.UUID(quiz_set["id"])},
                        )
                    )[0]
                    distinct = len({row["section_idx"] for row in rows})
                    distinct_points = len(
                        {row["point_id"] for row in rows if row["point_id"]}
                    )

                    print("\n取证 SQL：")
                    print(
                        "  SELECT q.slot, kp.section_idx, kp.chapter FROM quizzes q "
                        "JOIN quiz_set_knowledge_points kp ON kp.id = q.knowledge_point_id "
                        f"WHERE q.set_id = '{quiz_set['id']}' ORDER BY q.slot;"
                    )
                    for row in rows:
                        where = (
                            "  无节  "
                            if row["section_idx"] is None
                            else f"{row['section_idx']:>2} 节"
                        )
                        print(
                            f"  slot={row['slot']}  {where}  "
                            f"chapter={row['chapter']}  point={row['point']}  "
                            f"point_id={row['point_id']}"
                        )
                    print(
                        f"\n题目数 {len(rows)} / 请求 {REQUESTED}；"
                        f"COUNT(DISTINCT point_id) = {distinct_points}"
                        f"（要求 >= {EXPECTED_MIN_POINTS}）；"
                        f"COUNT(DISTINCT section_idx) = {distinct}（仅记录：Q3 起节不再是"
                        f"选题单位）；"
                        f"套卡状态 {status['status']}（{status['error_message']}）"
                    )
                    ok = len(rows) == REQUESTED and distinct_points >= EXPECTED_MIN_POINTS
                    print("A6 " + ("通过" if ok else "未通过"))
                    return 0 if ok else 1
        finally:
            await cleanup_user(db, user)


class _NoopMonkeypatch:

    def setattr(self, target, name, value, raising=True):  # noqa: ARG002
        setattr(target, name, value)


async def _fetch_all(db, sql: str, params: dict) -> list[dict]:
    async with db() as session:
        return [dict(row) for row in (await session.execute(text(sql), params)).mappings().all()]


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
