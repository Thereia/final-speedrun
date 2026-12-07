
from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
import uuid
from pathlib import Path

import pytest
from sqlalchemy import text

from exam_test_utils import (
    ScriptedVision,
    StubRenderer,
    classify,
    install_vision,
    questions_only,
    seed_exam_file,
    seed_exam_questions,
    seed_material_point,
    vision_settings,
)
from notebook_test_utils import (
    cleanup_user,
    fetch_all,
    fetch_scalar,
    headers_for,
    make_client,
    make_db,
    requires_db,
    unique_user,
)
from test_quiz_q1_acceptance import (
    _create_set,
    _notebook,
    _run_worker,
    _section_chunks,
    _seed_file,
    chat,  # noqa: F401  —— 出题/提炼的替身夹具，import 进来才自动可用
)

pytestmark = pytest.mark.integration

BACKEND_ROOT = Path(__file__).resolve().parents[1]
MIGRATION_029 = BACKEND_ROOT / "migrations" / "029_drop_quiz_exam_columns.py"




def _load_migration(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, BACKEND_ROOT / "migrations" / filename)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


async def _seed_past_exam_card(
    db,
    *,
    user: str,
    notebook_id: str,
    status: str = "completed",
    questions: int = 2,
) -> tuple[str, list[str]]:
    set_id = uuid.uuid4()
    quiz_ids = [uuid.uuid4() for _ in range(questions)]
    async with db() as session:
        await session.execute(
            text(
                """
                INSERT INTO quiz_sets
                    (id, notebook_id, user_id, title, source, difficulty,
                     requested_count, generated_count, failed_count, status,
                     origin, auto_retries_used, created_at, completed_at,
                     source_file_ids)
                VALUES (:id, :n, :u, '试卷自测 · 11-20 10:00', 'past_exam', NULL,
                        :requested, :generated, 0, :status, 'generated', 0,
                        now() AT TIME ZONE 'UTC', now() AT TIME ZONE 'UTC',
                        '[]'::jsonb)
                """
            ),
            {
                "id": set_id,
                "n": uuid.UUID(str(notebook_id)),
                "u": user,
                "requested": questions,
                "generated": 0 if status == "partial" else questions,
                "status": status,
            },
        )
        for slot, quiz_id in enumerate(quiz_ids):
            await session.execute(
                text(
                    """
                    INSERT INTO quizzes
                        (id, set_id, slot, question, correct_answer, options,
                         created_at, updated_at, source_pages, quiz_type)
                    VALUES (:id, :set_id, :slot, :question, '答案', NULL,
                            now() AT TIME ZONE 'UTC', now() AT TIME ZONE 'UTC',
                            CAST('[2]' AS jsonb), 'fill_blank')
                    """
                ),
                {
                    "id": quiz_id,
                    "set_id": set_id,
                    "slot": slot,
                    "question": f"老卡第 {slot + 1} 题：这题考什么？",
                },
            )
        await session.commit()
    return str(set_id), [str(quiz_id) for quiz_id in quiz_ids]


async def _await_background_classify() -> None:
    from modules.exam import classify as module

    tasks = [task for task in module._BACKGROUND_TASKS if not task.done()]
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


async def _seed_points_ready(db, *, notebook_id: str, file_id: str) -> None:
    async with db() as session:
        await session.execute(
            text(
                """
                INSERT INTO notebook_knowledge_extractions
                    (notebook_id, file_id, status, extracted_at, batch_total,
                     batch_done, truncated, retry_count, chunks_fingerprint,
                     error_message)
                VALUES (:notebook_id, :file_id, 'ok', now(), 1, 1, false, 0,
                        NULL, NULL)
                ON CONFLICT (notebook_id, file_id) DO UPDATE SET status = 'ok'
                """
            ),
            {
                "notebook_id": uuid.UUID(str(notebook_id)),
                "file_id": uuid.UUID(str(file_id)),
            },
        )
        await session.commit()


async def _stub_classifier(monkeypatch, calls: list[dict], *, map_first: bool = True):
    from modules.exam import classify as classify_module

    async def _ask(self, *, points, questions, deadline_at):  # noqa: ARG001
        calls.append({"points": len(points), "questions": len(questions)})
        first = next(iter(points))
        mapping = []
        for index, question in enumerate(questions):
            picked = [first] if index == 0 and map_first else []
            mapping.append(
                {
                    "number": int(question["number"]),
                    "sub": int(question["sub_number"]),
                    "points": picked,
                }
            )
        return {"mapping": mapping}

    monkeypatch.setattr(classify_module.ExamClassifyService, "_ask_parsed", _ask)


def _stub_judge_correct(monkeypatch) -> None:

    class _Judge:
        def text_with_finish_reason(
            self, messages, *, session_id=None, temperature=None, max_tokens=None,
            deadline_at=None, stage=None
        ):
            return (
                json.dumps(
                    {"verdict": "correct", "covered": [], "missing": [], "reason": "答对了"},
                    ensure_ascii=False,
                ),
                "stop",
            )

    from modules.quiz import judge as judge_module

    monkeypatch.setattr(judge_module, "get_chat_client", lambda: _Judge())




@requires_db
@pytest.mark.asyncio
async def test_01_create_without_source_writes_material(monkeypatch, tmp_path, no_worker):
    """#1：请求里不出现 `source` → 201，库里 `source='material'`。"""
    user = unique_user("t_s5_c1")
    async with make_db() as db:
        try:
            async with make_client(monkeypatch, db, tmp_path / "store") as (client, *_):
                headers = headers_for(user)
                notebook_id = await _notebook(db, user, "S5 #1")
                file_id = await _seed_file(
                    db, user_id=user, notebook_id=notebook_id,
                    chunks=_section_chunks(1),
                )

                resp = await client.post(
                    "/api/quiz-sets",
                    json={
                        "notebook_id": notebook_id,
                        "requested_count": 2,
                        "file_ids": [file_id],
                    },
                    headers=headers,
                )

                assert resp.status_code == 201, resp.text
                body = resp.json()
                assert body["source"] == "material"
                assert body["title"].startswith("课件自测 · ")
                assert await fetch_scalar(
                    db,
                    "SELECT source FROM quiz_sets WHERE id = :id",
                    {"id": uuid.UUID(body["id"])},
                ) == "material"
        finally:
            await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_02_create_with_past_exam_source_is_400(monkeypatch, tmp_path, no_worker):
    """#2：`source="past_exam"` → 400，文案说清「试卷已并入题库」。"""
    user = unique_user("t_s5_c2")
    async with make_db() as db:
        try:
            async with make_client(monkeypatch, db, tmp_path / "store") as (client, *_):
                headers = headers_for(user)
                notebook_id = await _notebook(db, user, "S5 #2")

                resp = await client.post(
                    "/api/quiz-sets",
                    json={
                        "notebook_id": notebook_id,
                        "requested_count": 2,
                        "source": "past_exam",
                    },
                    headers=headers,
                )

                assert resp.status_code == 400, resp.text
                assert "试卷已并入题库" in resp.text
                assert await fetch_scalar(
                    db,
                    "SELECT COUNT(*) FROM quiz_sets WHERE notebook_id = :n",
                    {"n": uuid.UUID(notebook_id)},
                ) == 0
        finally:
            await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_03_source_in_request_is_logged(
    monkeypatch, tmp_path, no_worker, capfd
):
    """#3：请求里出现 `source` 就记 `quiz_set_source_ignored`（老客户端还在传）。"""
    user = unique_user("t_s5_c3")
    async with make_db() as db:
        try:
            async with make_client(monkeypatch, db, tmp_path / "store") as (client, *_):
                headers = headers_for(user)
                notebook_id = await _notebook(db, user, "S5 #3")
                file_id = await _seed_file(
                    db, user_id=user, notebook_id=notebook_id,
                    chunks=_section_chunks(1),
                )

                capfd.readouterr()

                resp = await client.post(
                    "/api/quiz-sets",
                    json={
                        "notebook_id": notebook_id,
                        "requested_count": 2,
                        "source": "material",
                        "file_ids": [file_id],
                    },
                    headers=headers,
                )

                assert resp.status_code == 201, resp.text
                captured = capfd.readouterr().out
                assert "quiz_set_source_ignored" in captured, captured[-2000:]
        finally:
            await cleanup_user(db, user)




@requires_db
@pytest.mark.asyncio
async def test_04_material_quiz_refs_are_chunks_not_exam_questions(chat):
    """#4：5 道题的出处全部是课件片段，且 `quizzes` 上已经没有试卷题那两个列。"""
    user = unique_user("t_s5_c4")
    async with make_db() as db:
        try:
            notebook_id = await _notebook(db, user, "S5 #4")
            file_id = await _seed_file(
                db,
                user_id=user,
                notebook_id=notebook_id,
                chunks=_section_chunks(3),
            )
            created = await _create_set(
                db, notebook_id=notebook_id, user=user, file_ids=[file_id], count=5
            )
            await _run_worker(db, created["id"])

            rows = await fetch_all(
                db,
                "SELECT slot, source_chunk_ids, source_pages, knowledge_point_id "
                "FROM quizzes WHERE set_id = :id ORDER BY slot",
                {"id": uuid.UUID(created["id"])},
            )
            assert len(rows) == 5, [dict(row) for row in rows]
            for row in rows:
                assert row["source_chunk_ids"], dict(row)
                assert row["knowledge_point_id"], "凭常识出的题不该出现在按节路径上"

            chunk_ids = {
                str(value)
                for row in rows
                for value in (row["source_chunk_ids"] or [])
            }
            material_chunks = await fetch_all(
                db,
                "SELECT id::text AS chunk_id FROM chunks WHERE file_id = :f",
                {"f": uuid.UUID(file_id)},
            )
            assert chunk_ids <= {row["chunk_id"] for row in material_chunks}, chunk_ids

            from storage.models import Quiz

            assert not hasattr(Quiz, "exam_question_id")
            assert not hasattr(Quiz, "source_question_label")
        finally:
            await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_15_section_path_still_spreads_across_sections(chat):
    """#15：课件出题的行为没变——5 道题铺到 5 个不同的知识点，每题都挂在课件片段上。

    Q3 起选题单位是**知识点**（不再是节）：铺开由「点内每出一题 `×0.25`」保证，
    所以断言从「5 个不同的节」改成「5 个不同的点」。S5 要钉的那件事没变——
    出题来源只剩课件（`source_chunk_ids` 全部有值），没有试卷题混进来。
    """
    user = unique_user("t_s5_c15")
    async with make_db() as db:
        try:
            notebook_id = await _notebook(db, user, "S5 #15")
            file_id = await _seed_file(
                db,
                user_id=user,
                notebook_id=notebook_id,
                chunks=_section_chunks(5),
            )
            created = await _create_set(
                db, notebook_id=notebook_id, user=user, file_ids=[file_id], count=5
            )
            await _run_worker(db, created["id"])

            rows = await fetch_all(
                db,
                """
                SELECT kp.point_id::text AS point_id,
                       q.source_chunk_ids,
                       q.source_file_id::text AS source_file_id
                  FROM quizzes q
                  JOIN quiz_set_knowledge_points kp ON kp.id = q.knowledge_point_id
                 WHERE q.set_id = :id
                 ORDER BY q.slot
                """,
                {"id": uuid.UUID(created["id"])},
            )
            points = [row["point_id"] for row in rows]
            assert len(points) == 5, points
            assert len(set(points)) == 5, f"题目挤在同样几个知识点上：{points}"
            assert all(row["source_chunk_ids"] for row in rows), rows
            assert all(row["source_file_id"] == file_id for row in rows), rows
        finally:
            await cleanup_user(db, user)




@requires_db
@pytest.mark.asyncio
async def test_05_exam_file_in_selection_is_400(monkeypatch, tmp_path, no_worker):
    """#5：`file_ids` 里混进一份试卷 → 400「试卷不能作为出题来源」。"""
    user = unique_user("t_s5_c5")
    async with make_db() as db:
        try:
            async with make_client(monkeypatch, db, tmp_path / "store") as (client, *_):
                headers = headers_for(user)
                notebook_id = await _notebook(db, user, "S5 #5")
                material = await _seed_file(
                    db, user_id=user, notebook_id=notebook_id,
                    chunks=_section_chunks(1),
                )
                exam_file = await seed_exam_file(
                    db, user_id=user, notebook_id=notebook_id, pages=1
                )

                resp = await client.post(
                    "/api/quiz-sets",
                    json={
                        "notebook_id": notebook_id,
                        "requested_count": 2,
                        "file_ids": [material, exam_file],
                    },
                    headers=headers,
                )

                assert resp.status_code == 400, resp.text
                assert "试卷不能作为出题来源" in resp.text
        finally:
            await cleanup_user(db, user)




@requires_db
@pytest.mark.asyncio
async def test_06_reference_questions_are_visible_on_the_point(
    monkeypatch, tmp_path, no_worker
):
    """#6：切题 + 标完之后，知识点详情里该点带题号与卷名。"""
    user = unique_user("t_s5_c6")
    async with make_db() as db:
        try:
            async with make_client(monkeypatch, db, tmp_path / "store") as (client, *_):
                headers = headers_for(user)
                notebook_id = await _notebook(db, user, "S5 #6")
                material = await seed_material_point(
                    db, user_id=user, notebook_id=notebook_id
                )
                await _seed_points_ready(
                    db, notebook_id=notebook_id, file_id=material["file_id"]
                )
                exam_file = await seed_exam_file(
                    db,
                    user_id=user,
                    notebook_id=notebook_id,
                    filename="2024期末.pdf",
                    pages=2,
                )
                question_ids = await seed_exam_questions(
                    db, file_id=exam_file, questions=[(3, 2), (5, 0)]
                )
                await classify(
                    db,
                    point_id=material["point_id"],
                    question_ids=question_ids,
                )
                await _stub_classifier(monkeypatch, [])

                resp = await client.get(
                    f"/api/notebooks/{notebook_id}/files/{material['file_id']}"
                    "/knowledge-points",
                    headers=headers,
                )

                assert resp.status_code == 200, resp.text
                body = resp.json()
                await _await_background_classify()
                assert body["points"], body
                point = body["points"][0]
                assert point["point_id"] == material["point_id"]
                refs = point["reference_questions"]
                assert [(item["number"], item["sub_number"]) for item in refs] == [
                    (3, 2),
                    (5, 0),
                ]
                assert refs[0]["file_name"] == "2024期末.pdf"
                assert "stem" not in refs[0] and "answer" not in refs[0]
        finally:
            await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_07_reference_questions_do_not_enter_generation(chat):
    """#7：同一本笔记本里有切好、标好的卷，出题的证据仍然全部来自课件块。"""
    user = unique_user("t_s5_c7")
    async with make_db() as db:
        try:
            notebook_id = await _notebook(db, user, "S5 #7")
            file_id = await _seed_file(
                db,
                user_id=user,
                notebook_id=notebook_id,
                chunks=_section_chunks(2),
            )
            exam_file = await seed_exam_file(
                db, user_id=user, notebook_id=notebook_id, pages=2
            )
            question_ids = await seed_exam_questions(
                db, file_id=exam_file, questions=[(1, 1), (2, 1)]
            )
            points = await fetch_all(
                db,
                "SELECT id::text AS point_id FROM notebook_knowledge_points "
                "WHERE notebook_id = :n",
                {"n": uuid.UUID(notebook_id)},
            )
            material_point = await seed_material_point(
                db, user_id=user, notebook_id=notebook_id
            )
            await classify(
                db,
                point_id=material_point["point_id"],
                question_ids=question_ids,
            )
            assert points is not None

            created = await _create_set(
                db, notebook_id=notebook_id, user=user, file_ids=[file_id], count=2
            )
            await _run_worker(db, created["id"])

            rows = await fetch_all(
                db,
                "SELECT source_chunk_ids, source_pages FROM quizzes "
                "WHERE set_id = :id",
                {"id": uuid.UUID(created["id"])},
            )
            assert len(rows) == 2, [dict(row) for row in rows]
            exam_row_ids = {
                row["id"]
                for row in await fetch_all(
                    db,
                    "SELECT id::text AS id FROM exam_questions WHERE file_id = :f",
                    {"f": uuid.UUID(exam_file)},
                )
            }
            for row in rows:
                assert row["source_chunk_ids"], dict(row)
                assert not (set(row["source_chunk_ids"]) & exam_row_ids), dict(row)
            assert all("试卷" not in prompt for prompt in chat.prompts("quiz"))
        finally:
            await cleanup_user(db, user)




@requires_db
@pytest.mark.asyncio
async def test_08_opening_points_schedules_classification_once(
    monkeypatch, tmp_path, no_worker
):
    """#8：GET 知识点详情排一次分类；第二次靠双指纹零调用返回。"""
    user = unique_user("t_s5_c8")
    async with make_db() as db:
        try:
            async with make_client(monkeypatch, db, tmp_path / "store") as (client, *_):
                headers = headers_for(user)
                notebook_id = await _notebook(db, user, "S5 #8")
                material = await seed_material_point(
                    db, user_id=user, notebook_id=notebook_id
                )
                exam_file = await seed_exam_file(
                    db, user_id=user, notebook_id=notebook_id, pages=2
                )
                await seed_exam_questions(
                    db, file_id=exam_file, questions=[(1, 1), (2, 1)]
                )

                calls: list[dict] = []
                await _stub_classifier(monkeypatch, calls)

                url = (
                    f"/api/notebooks/{notebook_id}/files/{material['file_id']}"
                    "/knowledge-points"
                )
                first = await client.get(url, headers=headers)
                assert first.status_code == 200, first.text
                await _await_background_classify()

                assert len(calls) == 1, calls
                token = await fetch_all(
                    db,
                    "SELECT classified_count, unclassified_count, points_fingerprint "
                    "FROM exam_classifications WHERE file_id = :f",
                    {"f": uuid.UUID(exam_file)},
                )
                assert token and token[0]["classified_count"] == 1
                assert token[0]["unclassified_count"] == 1
                assert token[0]["points_fingerprint"]

                second = await client.get(url, headers=headers)
                assert second.status_code == 200, second.text
                await _await_background_classify()
                assert len(calls) == 1, calls
        finally:
            await cleanup_user(db, user)




@requires_db
@pytest.mark.asyncio
async def test_09_real_past_exam_cards_open(monkeypatch, tmp_path, no_worker):
    """#9：库里那 2 张 `source='past_exam'` 的卡（真数据）打得开，知识点那一块不炸。"""
    cards = await _real_past_exam_cards_loose(db_available=True)
    assert len(cards) >= 1, "共享库里那两张老卡不见了"

    async with make_db() as db:
        async with make_client(monkeypatch, db, tmp_path / "store") as (client, *_):
            for card in cards:
                headers = headers_for(card["user_id"])
                resp = await client.get(
                    f"/api/quiz-sets/{card['set_id']}", headers=headers
                )
                assert resp.status_code == 200, resp.text
                body = resp.json()
                assert body["source"] == "past_exam"
                assert len(body["quizzes"]) == card["quizzes"]
                assert "exam_split" not in body, "exam_split 已下线，老卡也不该再给"
                assert isinstance(body["knowledge_points"], list)


async def _real_past_exam_cards_loose(*, db_available: bool) -> list[dict]:
    assert db_available
    async with make_db() as db:
        rows = await fetch_all(
            db,
            """
            SELECT s.id::text            AS set_id,
                   s.user_id             AS user_id,
                   (SELECT count(*) FROM quizzes q WHERE q.set_id = s.id) AS quizzes
              FROM quiz_sets s
             WHERE s.source = 'past_exam'
             ORDER BY s.created_at
            """,
        )
    return [dict(row) for row in rows]


@requires_db
@pytest.mark.asyncio
async def test_10_past_exam_card_is_still_answerable(monkeypatch, tmp_path, no_worker):
    """#10：`submit?quiz_type=past_exam_quiz` 仍然成功，历史里仍显示为试卷题。

    老卡里的题是填空题，填空题现在过判卷模型（Q4 之后），所以判卷也打桩：这条验的是
    「老卡还能做」，不是判得对不对。
    """
    user = unique_user("t_s5_c10")
    async with make_db() as db:
        try:
            async with make_client(monkeypatch, db, tmp_path / "store") as (client, *_):
                _stub_judge_correct(monkeypatch)
                headers = headers_for(user)
                notebook_id = await _notebook(db, user, "S5 #10")
                _set_id, quiz_ids = await _seed_past_exam_card(
                    db, user=user, notebook_id=notebook_id
                )

                resp = await client.post(
                    f"/api/notebooks/{notebook_id}/quizzes/{quiz_ids[0]}/submit"
                    "?quiz_type=past_exam_quiz",
                    json={"user_answer": "答案", "time_spent_seconds": 3},
                    headers=headers,
                )

                assert resp.status_code == 200, resp.text
                assert resp.json()["quiz"]["type"] == "past_exam_quiz"

                history = await client.get("/api/user/quiz-history", headers=headers)
                assert history.status_code == 200, history.text
                items = history.json().get("history") or []
                assert items, history.text
                assert items[0]["type"] == "past_exam_quiz"
                assert items[0]["quiz_id"] == quiz_ids[0]
        finally:
            await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_11_past_exam_card_cannot_fill_failures(monkeypatch, tmp_path, no_worker):
    """#11：旧试卷卡点「补全」→ 400，文案说清不能补、可以重练或新建。"""
    user = unique_user("t_s5_c11")
    async with make_db() as db:
        try:
            async with make_client(monkeypatch, db, tmp_path / "store") as (client, *_):
                headers = headers_for(user)
                notebook_id = await _notebook(db, user, "S5 #11")
                set_id, _quiz_ids = await _seed_past_exam_card(
                    db, user=user, notebook_id=notebook_id, status="partial"
                )
                resp = await client.post(
                    f"/api/quiz-sets/{set_id}/fill-failures", headers=headers
                )

                assert resp.status_code == 400, resp.text
                assert "旧版试卷卡" in resp.text
                assert "重练" in resp.text
        finally:
            await cleanup_user(db, user)




@requires_db
@pytest.mark.asyncio
async def test_12_deprecated_generate_job_says_the_same_400(
    monkeypatch, tmp_path, no_worker
):
    """#12：`generate-job` 带 `past_exam_quiz` → 同一个 400 文案，不是 500。"""
    user = unique_user("t_s5_c12")
    async with make_db() as db:
        try:
            async with make_client(monkeypatch, db, tmp_path / "store") as (client, *_):
                headers = headers_for(user)
                notebook_id = await _notebook(db, user, "S5 #12")

                resp = await client.post(
                    f"/api/notebooks/{notebook_id}/quizzes/generate-job",
                    json={"count": 3, "quiz_type": "past_exam_quiz"},
                    headers=headers,
                )

                assert resp.status_code == 400, resp.text
                assert "试卷已并入题库" in resp.text
        finally:
            await cleanup_user(db, user)




@requires_db
@pytest.mark.asyncio
async def test_13_backfill_script_is_idempotent(monkeypatch):
    """#13：`backfill_exam_bank.backfill()` 跑两次幂等，跑完题数 > 0。"""
    from scripts import backfill_exam_bank as script

    user = unique_user("t_s5_c13")
    async with make_db() as db:
        try:
            vision_settings(monkeypatch)
            install_vision(
                monkeypatch,
                ScriptedVision({1: questions_only(1), 2: questions_only(2)}),
            )
            notebook_id = await _notebook(db, user, "S5 #13")
            exam_file = await seed_exam_file(
                db, user_id=user, notebook_id=notebook_id, pages=2
            )

            class _SplitWithStub(script.ExamSplitService):  # type: ignore[misc]

                def __init__(self, session_factory=None):
                    super().__init__(
                        session_factory=session_factory, renderer=StubRenderer(2)
                    )

            monkeypatch.setattr(script, "ExamSplitService", _SplitWithStub)

            first = await script.backfill(db, notebook_id=notebook_id)
            rows_after_first = await fetch_scalar(
                db, "SELECT count(*) FROM exam_questions WHERE file_id = :f",
                {"f": uuid.UUID(exam_file)},
            )
            assert first.split == 1, [item.status for item in first.files]
            assert rows_after_first > 0, "切完题库还是空的"
            assert first.files[0].layout_after == "by_question"

            second = await script.backfill(db, notebook_id=notebook_id)
            assert second.split == 0
            assert [item.status for item in second.files] == ["already_split"]
            assert await fetch_scalar(
                db, "SELECT count(*) FROM exam_questions WHERE file_id = :f",
                {"f": uuid.UUID(exam_file)},
            ) == rows_after_first
        finally:
            await cleanup_user(db, user)




@requires_db
@pytest.mark.asyncio
async def test_16_backfill_reports_incomplete_not_no_text(monkeypatch):
    """#16a：某页还能重试时，脚本不能把它报成「没有文字层」。

    `ensure_split` 返回 None 有三种含义，脚本原先一律写成 `skipped_no_text`：
    视觉没配（部署级）、**某页失败但还能重试**、文件缺失/读不了。第二种最常见，
    而它被报成「没有文字层」之后，日志里没有任何提示，看报告的人会以为这份卷
    是空的、永远切不出来。
    """
    from scripts import backfill_exam_bank as script

    user = unique_user("t_s5_c16")
    async with make_db() as db:
        try:
            vision_settings(monkeypatch)
            install_vision(
                monkeypatch,
                ScriptedVision(
                    {1: questions_only(1), 2: RuntimeError("429 upstream")}
                ),
            )
            notebook_id = await _notebook(db, user, "S5 #16")
            await seed_exam_file(
                db, user_id=user, notebook_id=notebook_id, pages=2
            )

            class _SplitWithStub(script.ExamSplitService):  # type: ignore[misc]
                def __init__(self, session_factory=None):
                    super().__init__(
                        session_factory=session_factory, renderer=StubRenderer(2)
                    )

            monkeypatch.setattr(script, "ExamSplitService", _SplitWithStub)

            report = await script.backfill(db, notebook_id=notebook_id)
            statuses = [item.status for item in report.files]
            assert statuses == ["incomplete"], statuses
            assert report.split == 0
            assert report.files[0].layout_after is None
        finally:
            await cleanup_user(db, user)


def test_16_backfill_main_parses_argv(monkeypatch):
    from scripts import backfill_exam_bank as script

    def _explode(*args, **kwargs):
        raise AssertionError("--help 不该触发回填")

    monkeypatch.setattr(script, "backfill", _explode)

    with pytest.raises(SystemExit) as exc:
        script.main(["--help"])
    assert exc.value.code == 0




@requires_db
@pytest.mark.asyncio
async def test_14_migration_029_is_idempotent():
    """#14：029 连跑两次无报错；两列确实不在了。"""
    migration = _load_migration("s5_migration_029", MIGRATION_029.name)

    async with make_db() as db:
        first = await migration.apply(session_factory=db)
        second = await migration.apply(session_factory=db)

        assert first.executed and second.executed
        assert second.dropped == [], second.dropped

    async with make_db() as db:
        columns = await fetch_all(
            db,
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_name = 'quizzes' AND column_name IN "
            "('exam_question_id', 'source_question_label')",
        )
    assert columns == [], [dict(row) for row in columns]




@pytest.fixture
def no_worker(monkeypatch):
    """接口用例：生成排期换空实现（只验受理与库内状态）。"""

    async def _noop(set_id: str) -> None:  # noqa: ARG001
        return None

    from modules.quiz import worker as quiz_generation_worker

    monkeypatch.setattr(quiz_generation_worker, "process_quiz_set", _noop)
    return _noop
