"""S5 验收：试卷退出出题链路，只做知识点的参考题（`docs/archive/spec-s5-exam-out-of-quiz.md` §10）。

一条用例钉一条验收项，编号照抄施工单：

=====  ==========================================================================
#1     建卡不带 source → 201，`source='material'`
#2     建卡带 `source="past_exam"` → 400「试卷已并入题库」
#3     请求里出现 source → 记一条 `quiz_set_source_ignored`
#4     课件出题 → 5 道题，引用是页码/章节（`quizzes` 上已没有那两个出处列）
#5     勾选里含试卷文件 → 400「试卷不能作为出题来源」
#6     参考题挂得上：切题 + 标完之后，知识点详情里有题号与文件名
#7     参考题不影响出题：出题的证据全部来自 chunk，没有一条来自题目
#8     谁触发分类：打开知识点详情 → 后台排一次；再打开不重复（双指纹）
#9     老卡详情 200：库里那 2 张 `source='past_exam'` 的卡打得开
#10    老卡做题 200：`submit?quiz_type=past_exam_quiz`，历史仍显示为试卷题
#11    老卡补全 400：文案说明旧卡不能补题
#12    弃用端点：带 `past_exam_quiz` → 同一个 400 文案（不是 500）
#13    存量脚本：`backfill_exam_bank.backfill()` 连跑两次幂等，跑完题数 > 0
#14    迁移幂等：029 连跑两次无报错
#15    不回归：课件按节出题（A6）铺开到不同节
=====  ==========================================================================

模型一律在进程里替掉（出题 / 提炼 / 分类 / 视觉四条链都有替身），一条网络请求都不发；
需要真库的用例挂 `@requires_db`（integration 标记）。

#13 用 `backfill(notebook_id=...)` 把范围收在自己的造数上：脚本默认是全库，拿替身视觉
去切库里真实的试卷文件会往里写假题。
"""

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


# ==========================================================================
# 造数辅助
# ==========================================================================


def _load_migration(name: str, filename: str):
    """按路径加载迁移脚本（`migrations/` 不是包，没有 `__init__.py` 可 import）。"""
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
    """直接插一张 `source='past_exam'` 的老卡（+ 题目行），返回 (set_id, quiz_ids)。

    不走服务层：S5 之后建那张卡的路已经 400 了，库里那两张就是这种形状。
    """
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
    """等懒触发排出去的分类任务跑完（否则断言会跑在它前面）。"""
    from services import exam_classify_service as module

    tasks = [task for task in module._BACKGROUND_TASKS if not task.done()]
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)


async def _seed_points_ready(db, *, notebook_id: str, file_id: str) -> None:
    """把一份资料的清单写成「已提炼」（`status='ok'`）。

    官方入口（`ensure_file_points`）要调模型；这条验收只关心「读侧能不能把参考题挂上
    去」，所以缓存用手写造数（与 `test_file_points_api._seed_points` 同一口径）。
    """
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
    """把分类的模型调用换成替身（这条链不许发网络请求）。

    第 1 道题挂上那个点、其余题给空数组：未归类数就是「题数 - 1」，断言好算。
    """
    from services import exam_classify_service as classify_module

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
    """把判卷的模型调用换成「判对」的替身（填空题也过模型了，这条链同样不许发网络请求）。

    只用在这条「老卡还能做」的用例上：它要的是历史里有一行 `done`，不是判卷准不准。
    """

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

    from services import quiz_judge_service as judge_module

    monkeypatch.setattr(judge_module, "get_chat_client", lambda: _Judge())


# ==========================================================================
# #1 / #2 / #3 建卡：不带 source 可以、带 past_exam 400、带了就记一条日志
# ==========================================================================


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

                # 400 而不是 422：字段还在枚举里，判 400 的是服务层（照 quiz_types 的先例）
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

                # 先读掉之前几条用例留下的日志
                capfd.readouterr()

                resp = await client.post(
                    "/api/quiz-sets",
                    json={
                        "notebook_id": notebook_id,
                        "requested_count": 2,
                        # 显式传一个合法值也算「请求里出现过 source」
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


# ==========================================================================
# #4 / #15 课件出题：引用是页码/章节、按节铺开
# ==========================================================================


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
            # 每一道题都有出处，且出处是 chunk（课件块），不是空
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

            # 迁移 029 之后题目行上不再有「出自试卷第几题」的两列。
            # 断言打在 ORM 上而不是 `information_schema`：028 的迁移测试会把这两列
            # 加回来（那是它的职责），而「代码里还有没有这个字段」与别的用例的先后
            # 无关。库形状本身由 #14 钉住。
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
            # 出处仍然是课件片段（S5 删掉了试卷那条来源）
            assert all(row["source_chunk_ids"] for row in rows), rows
            assert all(row["source_file_id"] == file_id for row in rows), rows
        finally:
            await cleanup_user(db, user)


# ==========================================================================
# #5 勾选里含试卷文件 → 400
# ==========================================================================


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


# ==========================================================================
# #6 / #7 参考题：挂得上，且不影响出题
# ==========================================================================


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
                # 清单已提炼：参考题正是挂在「这份资料的点」上的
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
                # 分类结果：这两道题考那一个点（切题 + 分类的实际产物）
                await classify(
                    db,
                    point_id=material["point_id"],
                    question_ids=question_ids,
                )
                # 打开清单会懒触发一次分类：模型必须打桩（这条链不许发网络请求）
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
                # 列表不带题干与答案（§5.2）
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
            # 先造一个笔记本级点（参考题要靠它挂），再把那两道题标上去
            material_point = await seed_material_point(
                db, user_id=user, notebook_id=notebook_id
            )
            await classify(
                db,
                point_id=material_point["point_id"],
                question_ids=question_ids,
            )
            assert points is not None  # 只是让「先有」这件事显式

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
                # 证据全是 chunk id，一个 exam_question 的 id 都没有
                assert not (set(row["source_chunk_ids"]) & exam_row_ids), dict(row)
            # 出题 prompt 里不出现试卷那种抬头
            assert all("试卷" not in prompt for prompt in chat.prompts("quiz"))
        finally:
            await cleanup_user(db, user)


# ==========================================================================
# #8 谁触发分类：打开知识点详情 → 后台排一次，再打开不重复
# ==========================================================================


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
                # 2 道题里只有第 1 道标上了（替身只给第 1 题一个点）
                assert token[0]["unclassified_count"] == 1
                assert token[0]["points_fingerprint"]

                # 再打开一次：两个指纹都没变 → 不重复排、不重复调模型
                second = await client.get(url, headers=headers)
                assert second.status_code == 200, second.text
                await _await_background_classify()
                assert len(calls) == 1, calls
        finally:
            await cleanup_user(db, user)


# ==========================================================================
# #9 / #10 / #11 老试卷卡：打得开、做得了题、补不了题
# ==========================================================================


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
    """共享库里 `source='past_exam'` 的卡（只读，用来验老卡还能开）。"""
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
                # 历史行的题型名来自 `CASE WHEN s.source='past_exam'`（§3 保留项）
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


# ==========================================================================
# #12 弃用端点
# ==========================================================================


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


# ==========================================================================
# #13 存量脚本：连跑两次幂等
# ==========================================================================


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
                """脚本里的分割器换成带渲图替身的那一版（真渲图要 PyMuPDF 打开 PDF）。"""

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

            # 第二遍：`exam_layout` 非空 → 跳过，行数不变
            second = await script.backfill(db, notebook_id=notebook_id)
            assert second.split == 0
            assert [item.status for item in second.files] == ["already_split"]
            assert await fetch_scalar(
                db, "SELECT count(*) FROM exam_questions WHERE file_id = :f",
                {"f": uuid.UUID(exam_file)},
            ) == rows_after_first
        finally:
            await cleanup_user(db, user)


# ==========================================================================
# #16 脚本的两个 bug（回填时发现的）
# ==========================================================================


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
            # 第 2 页每次都 429：retry_count 到不了 RETRY_LIMIT，判「还没到终态」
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
            # 什么都没写：重跑才会继续试那一页
            assert report.files[0].layout_after is None
        finally:
            await cleanup_user(db, user)


def test_16_backfill_main_parses_argv(monkeypatch):
    """#16b：`--help` 不能真的开跑。

    `main()` 原先不解析 argv，`python -m scripts.backfill_exam_bank --help` 会对全库
    开始回填。这里把 `backfill` 换成「被调用就炸」，再传 `--help`。
    """
    from scripts import backfill_exam_bank as script

    def _explode(*args, **kwargs):
        raise AssertionError("--help 不该触发回填")

    monkeypatch.setattr(script, "backfill", _explode)

    with pytest.raises(SystemExit) as exc:
        script.main(["--help"])
    assert exc.value.code == 0


# ==========================================================================
# #14 迁移 029 幂等
# ==========================================================================


@requires_db
@pytest.mark.asyncio
async def test_14_migration_029_is_idempotent():
    """#14：029 连跑两次无报错；两列确实不在了。"""
    migration = _load_migration("s5_migration_029", MIGRATION_029.name)

    async with make_db() as db:
        first = await migration.apply(session_factory=db)
        second = await migration.apply(session_factory=db)

        assert first.executed and second.executed
        # 第二遍什么都不删就是幂等。第一遍的 `dropped` 取决于这一跑之前库的形状：
        # 028 的迁移测试会 `ADD COLUMN` 把这两列加回来（那是一条既有用例的副作用），
        # 所以这里不钉「第一遍必须空手」。
        assert second.dropped == [], second.dropped

    async with make_db() as db:
        columns = await fetch_all(
            db,
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_name = 'quizzes' AND column_name IN "
            "('exam_question_id', 'source_question_label')",
        )
    assert columns == [], [dict(row) for row in columns]


# ==========================================================================
# 夹具
# ==========================================================================


@pytest.fixture
def no_worker(monkeypatch):
    """接口用例：生成排期换空实现（只验受理与库内状态）。"""

    async def _noop(set_id: str) -> None:  # noqa: ARG001
        return None

    from workers import quiz_generation_worker

    monkeypatch.setattr(quiz_generation_worker, "process_quiz_set", _noop)
    return _noop
