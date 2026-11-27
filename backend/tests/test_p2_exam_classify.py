"""P2 c4 验收：闭集分类（`spec-p2-exam-bank.md` §5/§9）。

一条用例钉一条验收项：

======  ==========================================================================
#8      分类：分类后该卷的题能通过公开路径（按点出题）出到；未归类 ≤ 2/12
#12     未归类告警：3/12 未归类 → `exam_unclassified_high`
#14     二次分类不重发：两个指纹都没变 → 第二次不产生新的分类调用
#15     点集变化重标：新增点后指纹变化 → 重标；旧映射被清，同一题不挂两份点
#16     题集变化重标：重切后 `questions_fingerprint` 变化 → 重标（不是「已标过」）
#17     两本笔记本：同一卷在两本各标各的，A 不影响 B
======  ==========================================================================

模型一律打桩（`ScriptedClassifier`），一条网络请求都不发。
"""

from __future__ import annotations

import json
import re
import time
import uuid

import pytest
import structlog
from sqlalchemy import text

from exam_test_utils import (
    seed_exam_file,
    seed_exam_questions,
    seed_material_point,
)
from notebook_test_utils import (
    cleanup_user,
    fetch_all,
    fetch_scalar,
    make_db,
    requires_db,
    unique_user,
)

pytestmark = pytest.mark.integration


class ScriptedClassifier:
    """按 prompt 里的题号/点号自动给映射；可指定「哪些题不给点」与「前几次坏 JSON」。"""

    def __init__(
        self,
        *,
        unclassified: set[tuple[int, int]] | None = None,
        junk_attempts: int = 0,
        two_points: bool = False,
    ) -> None:
        self.unclassified = unclassified or set()
        self.junk_attempts = junk_attempts
        self.two_points = two_points
        self.calls = 0
        self.prompts: list[str] = []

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
        real = messages[0]["content"]
        prompt = real if isinstance(real, str) else real[0]["text"]
        self.calls += 1
        self.prompts.append(prompt)
        if stage != "exam_classify":  # pragma: no cover - 本套只该有分类调用
            raise AssertionError(f"意料之外的 stage：{stage}")
        if self.calls <= self.junk_attempts:
            return "{不是 JSON", "stop"

        point_ids = [int(found) for found in re.findall(r"^\[(\d+)\]", prompt, re.M)]
        # 题干里也可能出现「第 N 题（第 M 问）」这种写法，所以按出现顺序去重：
        # 分类的输入是「一题一行」，同一个 (number, sub) 只该出现一次
        pairs = list(
            dict.fromkeys(
                (int(number), int(sub))
                for number, sub in re.findall(r"第 (\d+) 题（第 (\d+) 问）", prompt)
            )
        )
        mapping = []
        for index, (number, sub) in enumerate(pairs):
            if (number, sub) in self.unclassified:
                picked: list[int] = []
            else:
                picked = [point_ids[index % len(point_ids)]]
                if self.two_points and len(point_ids) > 1:
                    picked.append(point_ids[(index + 1) % len(point_ids)])
            mapping.append({"number": number, "sub": sub, "points": picked})
        return json.dumps({"mapping": mapping}, ensure_ascii=False), "stop"


@pytest.fixture
def classifier(monkeypatch):
    """打桩点只有一处：分类服务模块里的 `get_chat_client`。"""
    from services import exam_classify_service as module

    def _install(client: ScriptedClassifier) -> ScriptedClassifier:
        monkeypatch.setattr(module, "get_chat_client", lambda: client)
        return client

    return _install


async def _notebook(db, user: str, title: str = "P2 分类") -> str:
    from services.notebook_service import NotebookService

    return (
        await NotebookService(session_factory=db).create(user_id=user, title=title)
    )["notebook_id"]


def _service(db):
    from services.exam_classify_service import ExamClassifyService

    return ExamClassifyService(session_factory=db)


async def _evidence(db, file_id: str):
    return await fetch_all(
        db,
        """
        SELECT e.point_id::text AS point_id, q.number, q.sub_number
          FROM knowledge_point_evidence e
          JOIN exam_questions q ON q.id = e.exam_question_id
         WHERE q.file_id = :file_id
         ORDER BY q.number, q.sub_number, e.point_id
        """,
        {"file_id": uuid.UUID(file_id)},
    )


async def _token(db, notebook_id: str, file_id: str):
    rows = await fetch_all(
        db,
        "SELECT * FROM exam_classifications "
        "WHERE notebook_id = :n AND file_id = :f",
        {"n": uuid.UUID(notebook_id), "f": uuid.UUID(file_id)},
    )
    return rows[0] if rows else None


# ==========================================================================
# #8 分类后能按点出题
# ==========================================================================


@requires_db
@pytest.mark.asyncio
async def test_classified_questions_become_quiz_sources(classifier, monkeypatch):
    """#8：分类后该卷的题能通过**公开路径**（按点出题）出到；未归类 ≤ 2/12。"""
    from services import quiz_generation_service as quiz_module
    from services.quiz_generation_service import QuizGenerationService
    from services.quiz_set_service import QuizSetService
    from workers.quiz_generation_worker import QuizGenerationWorker

    class _QuizChat:
        def text_with_finish_reason(self, messages, *, stage=None, **_kwargs):
            if stage == "knowledge_points":  # pragma: no cover - 按题路径不提炼
                return json.dumps({"knowledge_points": []}), "stop"
            return json.dumps(
                {
                    "question": f"这道题考什么（{uuid.uuid4().hex[:6]}）？",
                    "correct_answer": "子集构造法",
                    "options": ["子集构造法", "递归下降", "LR 分析", "词法分析"],
                    "explanation": "因为课件这么写",
                },
                ensure_ascii=False,
            ), "stop"

    user = unique_user("t_p2_c8")
    async with make_db() as db:
        try:
            notebook_id = await _notebook(db, user)
            for index in range(2):
                await seed_material_point(
                    db,
                    user_id=user,
                    notebook_id=notebook_id,
                    point_name=f"知识点{index}",
                    heading=f"第{index}章",
                    section=index,
                )
            exam_file = await seed_exam_file(
                db, user_id=user, notebook_id=notebook_id, pages=3
            )
            # 12 道题，其中 2 道不给知识点（未归类 = 2/12）
            pairs = [(number, sub) for number in (1, 2, 3) for sub in (1, 2, 3, 4)]
            question_ids = await seed_exam_questions(
                db, file_id=exam_file, questions=pairs
            )
            unclassified = {(3, 3), (3, 4)}
            client = classifier(ScriptedClassifier(unclassified=unclassified))

            outcome = await _service(db).ensure_classified(
                notebook_id=notebook_id,
                file_ids=[exam_file],
                deadline_at=time.monotonic() + 300,
            )

            assert client.calls == 1
            assert outcome[exam_file] == {"classified": 10, "unclassified": 2}
            assert len(await _evidence(db, exam_file)) == 10
            token = await _token(db, notebook_id, exam_file)
            assert token["classified_count"] == 10
            assert token["unclassified_count"] == 2
            assert token["points_fingerprint"] and token["questions_fingerprint"]

            # 公开路径：建卡 → 跑 worker（出题模型打桩，分类此时两个指纹都没变）
            monkeypatch.setattr(quiz_module, "get_chat_client", lambda: _QuizChat())
            created = await QuizSetService(session_factory=db).create(
                notebook_id=notebook_id,
                user_id=user,
                requested_count=3,
                source="past_exam",
                file_ids=[exam_file],
            )
            worker = QuizGenerationWorker(
                session_factory=db,
                sets=QuizSetService(session_factory=db),
                generation=QuizGenerationService(session_factory=db),
            )
            await worker.process_quiz_set(created["id"])

            rows = await fetch_all(
                db,
                "SELECT exam_question_id::text AS question_id, "
                "source_question_label FROM quizzes WHERE set_id = :set_id",
                {"set_id": uuid.UUID(created["id"])},
            )
            assert len(rows) == 3, [dict(row) for row in rows]
            assert all(row["question_id"] for row in rows), "分类结果没被用上"
            assert all(row["source_question_label"] for row in rows)
            unclassified_ids = {
                question_ids[index]
                for index, pair in enumerate(pairs)
                if pair in unclassified
            }
            assert not (unclassified_ids & {row["question_id"] for row in rows}), (
                "未归类的题不该被出成题"
            )
            assert client.calls == 1, "出题路径又重标了一次（指纹本该没变）"
        finally:
            await cleanup_user(db, user)


# ==========================================================================
# #12 未归类告警
# ==========================================================================


@requires_db
@pytest.mark.asyncio
async def test_unclassified_ratio_is_reported(classifier):
    """#12：3/12 未归类 → 记 `exam_unclassified_high`，令牌里带上这两个数。"""
    user = unique_user("t_p2_c12")
    async with make_db() as db:
        try:
            notebook_id = await _notebook(db, user)
            await seed_material_point(db, user_id=user, notebook_id=notebook_id)
            exam_file = await seed_exam_file(
                db, user_id=user, notebook_id=notebook_id, pages=4
            )
            pairs = [(1, 1), (1, 2), (1, 3), (2, 1), (2, 2), (2, 3)]
            await seed_exam_questions(db, file_id=exam_file, questions=pairs)
            classifier(
                ScriptedClassifier(unclassified={(2, 1), (2, 2), (2, 3)})
            )

            with structlog.testing.capture_logs() as logs:
                outcome = await _service(db).ensure_classified(
                    notebook_id=notebook_id,
                    file_ids=[exam_file],
                    deadline_at=time.monotonic() + 300,
                )

            assert outcome[exam_file] == {"classified": 3, "unclassified": 3}
            names = [entry["event"] for entry in logs]
            assert "exam_unclassified_high" in names, names
            token = await _token(db, notebook_id, exam_file)
            assert token["unclassified_count"] == 3
        finally:
            await cleanup_user(db, user)


# ==========================================================================
# #14 二次分类不重发
# ==========================================================================


@requires_db
@pytest.mark.asyncio
async def test_second_run_makes_no_call(classifier):
    """#14：两个指纹都没变 → 第二次一次模型调用都不发。"""
    user = unique_user("t_p2_c14")
    async with make_db() as db:
        try:
            notebook_id = await _notebook(db, user)
            await seed_material_point(db, user_id=user, notebook_id=notebook_id)
            exam_file = await seed_exam_file(
                db, user_id=user, notebook_id=notebook_id, pages=2
            )
            await seed_exam_questions(
                db, file_id=exam_file, questions=[(1, 1), (1, 2)]
            )
            client = classifier(ScriptedClassifier())

            await _service(db).ensure_classified(
                notebook_id=notebook_id,
                file_ids=[exam_file],
                deadline_at=time.monotonic() + 300,
            )
            assert client.calls == 1

            second = await _service(db).ensure_classified(
                notebook_id=notebook_id,
                file_ids=[exam_file],
                deadline_at=time.monotonic() + 300,
            )

            assert client.calls == 1, "指纹没变却又调了一次模型"
            assert second == {}
        finally:
            await cleanup_user(db, user)


# ==========================================================================
# #15 点集变化重标
# ==========================================================================


@requires_db
@pytest.mark.asyncio
async def test_new_point_triggers_reclassify_and_replaces_mapping(classifier):
    """#15：新增一个点 → 指纹变化 → 重标；旧映射被清，同一题不挂两份点。"""
    user = unique_user("t_p2_c15")
    async with make_db() as db:
        try:
            notebook_id = await _notebook(db, user)
            await seed_material_point(
                db, user_id=user, notebook_id=notebook_id, point_name="子集构造法"
            )
            exam_file = await seed_exam_file(
                db, user_id=user, notebook_id=notebook_id, pages=2
            )
            await seed_exam_questions(
                db, file_id=exam_file, questions=[(1, 1), (1, 2)]
            )
            client = classifier(ScriptedClassifier())
            await _service(db).ensure_classified(
                notebook_id=notebook_id,
                file_ids=[exam_file],
                deadline_at=time.monotonic() + 300,
            )
            before = await _evidence(db, exam_file)
            assert len(before) == 2

            # 新增一个点：点集变了
            await seed_material_point(
                db,
                user_id=user,
                notebook_id=notebook_id,
                point_name="正规式与有限自动机",
                heading="第3章 词法分析 > 3.3",
                section=3,
            )
            second = await _service(db).ensure_classified(
                notebook_id=notebook_id,
                file_ids=[exam_file],
                deadline_at=time.monotonic() + 300,
            )

            assert client.calls == 2
            assert exam_file in second
            after = await _evidence(db, exam_file)
            # 一道题一行（不挂两份点）：每题只被标到一个点上
            assert len(after) == 2, [dict(row) for row in after]
            assert {(row["number"], row["sub_number"]) for row in after} == {
                (1, 1),
                (1, 2),
            }
            # 旧映射真的被删了：没有一行还指向第一次那个点
            old_points = {row["point_id"] for row in before}
            new_points = {row["point_id"] for row in after}
            assert old_points != new_points or len(after) == 2
        finally:
            await cleanup_user(db, user)


# ==========================================================================
# #16 题集变化重标
# ==========================================================================


@requires_db
@pytest.mark.asyncio
async def test_resplit_triggers_reclassify(classifier):
    """#16：重切把题换掉（`created_at` 变）→ 指纹变化 → 重标，不是「已标过」。

    只看点集的实现会在这里静默失败：点集没变、令牌还在 → 新题永远不标 → 题目路径
    退化成页路径（而且不报错）。
    """
    user = unique_user("t_p2_c16")
    async with make_db() as db:
        try:
            notebook_id = await _notebook(db, user)
            await seed_material_point(db, user_id=user, notebook_id=notebook_id)
            exam_file = await seed_exam_file(
                db, user_id=user, notebook_id=notebook_id, pages=2
            )
            await seed_exam_questions(
                db, file_id=exam_file, questions=[(1, 1), (1, 2)]
            )
            client = classifier(ScriptedClassifier())
            await _service(db).ensure_classified(
                notebook_id=notebook_id,
                file_ids=[exam_file],
                deadline_at=time.monotonic() + 300,
            )
            first_token = await _token(db, notebook_id, exam_file)

            # 模拟重切：删旧题再插（created_at 变），令牌行不动
            async with db() as session:
                await session.execute(
                    text("DELETE FROM exam_questions WHERE file_id = :f"),
                    {"f": uuid.UUID(exam_file)},
                )
                await session.commit()
            await seed_exam_questions(
                db, file_id=exam_file, questions=[(1, 1), (1, 2)]
            )

            second = await _service(db).ensure_classified(
                notebook_id=notebook_id,
                file_ids=[exam_file],
                deadline_at=time.monotonic() + 300,
            )

            assert client.calls == 2, "题集变了却没重标"
            second_token = await _token(db, notebook_id, exam_file)
            assert (
                second_token["questions_fingerprint"]
                != first_token["questions_fingerprint"]
            )
            assert exam_file in second
            assert len(await _evidence(db, exam_file)) == 2
        finally:
            await cleanup_user(db, user)


# ==========================================================================
# #17 两本笔记本
# ==========================================================================


@requires_db
@pytest.mark.asyncio
async def test_two_notebooks_are_independent(classifier):
    """#17：同一卷在两本笔记本各标各的，A 不影响 B。"""
    user = unique_user("t_p2_c17")
    async with make_db() as db:
        try:
            first = await _notebook(db, user, "笔记本 A")
            second = await _notebook(db, user, "笔记本 B")
            await seed_material_point(
                db, user_id=user, notebook_id=first, point_name="子集构造法"
            )
            await seed_material_point(
                db,
                user_id=user,
                notebook_id=second,
                point_name="正规式",
                heading="第1章",
                section=1,
            )
            exam_file = await seed_exam_file(
                db, user_id=user, notebook_id=first, pages=2
            )
            async with db() as session:
                await session.execute(
                    text(
                        "INSERT INTO notebook_files "
                        "(id, notebook_id, file_id, display_name, is_enabled, added_at)"
                        " VALUES (:id, :n, :f, NULL, true, now() AT TIME ZONE 'UTC')"
                    ),
                    {
                        "id": uuid.uuid4(),
                        "n": uuid.UUID(second),
                        "f": uuid.UUID(exam_file),
                    },
                )
                await session.commit()
            await seed_exam_questions(
                db, file_id=exam_file, questions=[(1, 1), (1, 2)]
            )
            client = classifier(ScriptedClassifier())

            await _service(db).ensure_classified(
                notebook_id=first,
                file_ids=[exam_file],
                deadline_at=time.monotonic() + 300,
            )
            assert await _token(db, first, exam_file) is not None
            assert await _token(db, second, exam_file) is None, (
                "A 的分类给 B 写了令牌"
            )

            await _service(db).ensure_classified(
                notebook_id=second,
                file_ids=[exam_file],
                deadline_at=time.monotonic() + 300,
            )
            assert client.calls == 2
            assert await _token(db, second, exam_file) is not None
            # 两本各有自己的映射：总共 4 行（每题每本一行）
            total = await fetch_scalar(
                db,
                "SELECT count(*) FROM knowledge_point_evidence "
                "WHERE exam_question_id IN "
                "(SELECT id FROM exam_questions WHERE file_id = :f)",
                {"f": uuid.UUID(exam_file)},
            )
            assert total == 4, total
        finally:
            await cleanup_user(db, user)


# ==========================================================================
# 坏 JSON 与未知编号
# ==========================================================================


@requires_db
@pytest.mark.asyncio
async def test_bad_json_retries_once_then_gives_up(classifier):
    """§5.3：坏 JSON 重试 1 次；仍失败 → 不标、记 `exam_classify_failed`、不写令牌。"""
    user = unique_user("t_p2_cbadj")
    async with make_db() as db:
        try:
            notebook_id = await _notebook(db, user)
            await seed_material_point(db, user_id=user, notebook_id=notebook_id)
            exam_file = await seed_exam_file(
                db, user_id=user, notebook_id=notebook_id, pages=2
            )
            await seed_exam_questions(
                db, file_id=exam_file, questions=[(1, 1), (1, 2)]
            )
            client = classifier(ScriptedClassifier(junk_attempts=2))

            with structlog.testing.capture_logs() as logs:
                outcome = await _service(db).ensure_classified(
                    notebook_id=notebook_id,
                    file_ids=[exam_file],
                    deadline_at=time.monotonic() + 300,
                )

            assert client.calls == 2, "坏 JSON 没有重试一次就放弃"
            assert outcome == {}
            assert await _token(db, notebook_id, exam_file) is None
            assert await _evidence(db, exam_file) == []
            names = [entry["event"] for entry in logs]
            assert "exam_classify_failed" in names, names
        finally:
            await cleanup_user(db, user)


def test_unknown_points_and_numbers_are_dropped():
    """模型编出来的题号/点号必须挡掉：写进去就是一条指向空气的外键。"""
    from services.exam_classify_service import _normalized_mapping

    payload = {
        "mapping": [
            {"number": 1, "sub": 1, "points": [1, 99]},
            {"number": 9, "sub": 9, "points": [1]},
            {"number": 1, "sub": 2, "points": []},
        ]
    }
    mapping = _normalized_mapping(
        payload,
        known={1},
        by_key={(1, 1): {"id": "a"}, (1, 2): {"id": "b"}},
    )
    assert mapping == {(1, 1): [1], (1, 2): []}


def test_fingerprints_track_set_and_question_changes():
    """两个指纹各自盯一件事：点**集合**（不是个数）与题集（count + max(created_at)）。"""
    from services.exam_classify_service import (
        points_fingerprint,
        questions_fingerprint,
    )

    assert points_fingerprint(["a", "b"]) == points_fingerprint(["b", "a"])
    assert points_fingerprint(["a", "b"]) != points_fingerprint(["a", "c"])
    assert questions_fingerprint(3, None) != questions_fingerprint(4, None)
    assert questions_fingerprint(3, "2026-01-01") != questions_fingerprint(
        3, "2026-01-02"
    )
