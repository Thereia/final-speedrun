"""P1 验收：施工单 §6 的十三条（**行为断言**，不看内部函数）。

| # | 用例 | 用例节点 |
|---|---|---|
| 1 | 两份课件含同一概念 | `test_acceptance_01_same_concept_in_two_files_is_one_point` |
| 2 | 勾两份课件出题 | `test_acceptance_02_two_files_select_chunks_from_both` |
| 3 | 同一文件在两本笔记本 | `test_acceptance_03_same_file_in_two_notebooks` |
| 4 | 重跑提炼 | `test_acceptance_04_rerun_leaves_no_orphan_points` |
| 5 | 共享点 GC | `test_acceptance_05_shared_point_survives_gc` |
| 6 | S4 重提 | `test_file_points_service.py::test_new_chunks_after_no_text_layer_are_extracted_again` |
| 7 | 0 块 | `test_file_points_service.py::test_zero_chunks_terminal_only_while_the_fingerprint_holds` |
| 8 | 新行薄弱节 | `test_acceptance_08_new_rows_make_the_weak_section_first_choice` |
| 9 | 老行详情 | `test_acceptance_09_old_rows_still_show_chapter_and_page` |
| 10 | 新库 | `test_acceptance_10_fresh_schema_uploads_and_generates` |
| 11 | 迁移后可用性 | `test_acceptance_11_migrated_sets_stay_usable` |
| 12 | aliases 并发 | `test_acceptance_12_concurrent_merge_keeps_both_spellings` |
| 13 | 不回归 | `test_quiz_q1_acceptance.py` 的 A6 / E1 / E2（见 `_REGRESSION_NODES`） |

6 / 7 不在本文件重复写：它们的判据是「指纹与终态的关系」，那一层在
`test_file_points_service.py` 里已经有一对一的最短用例，抄一份只会让两份慢慢对不上。
13 也一样——A6（按节出题）、E1/E2（试卷按页）是既有真链路用例，它们**一行未改**，
跑绿就是「行为不变」的证据。

模型全部在进程里替掉，一条网络请求都不发。
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from config import get_settings
from notebook_test_utils import (
    cleanup_user,
    docx_bytes,
    fetch_all,
    fetch_scalar,
    headers_for,
    make_client,
    make_db,
    requires_db,
    unique_user,
)
from services import file_points_service as file_points_module
from services.file_points_service import FilePointsService
from test_quiz_q1_acceptance import (
    _create_set,
    _notebook,
    _points_from_prompt,
    _quiz_payload,
    _run_worker,
    _section_chunks,
    _seed_file,
)

BACKEND_ROOT = Path(__file__).resolve().parents[1]
MIGRATION_026 = BACKEND_ROOT / "migrations" / "026_notebook_knowledge_points.py"

# 施工单 §6-13 的两条真链路用例（按节出题 A6、试卷按页 E1/E2）。它们**没有改过一行**，
# 跑绿就说明「按节出题 / 按页出题」的行为没变。写在这里是为了让这张表能对上施工单。
_REGRESSION_NODES = (
    "tests/test_quiz_q1_acceptance.py::test_section_plan_spreads_quizzes_across_sections",
    "tests/test_quiz_q1_acceptance.py::test_exam_units_are_pages",
    "tests/test_quiz_q1_acceptance.py::test_exam_generation_uses_exam_pages",
)


# ==========================================================================
# 模型替身：文件级提炼按片段回点，按套提炼与出题也照回
# ==========================================================================


class _P1Chat:
    """按 stage 分派的替身；文件级那一支的答案可以由用例逐次排队。

    `file_points_replies` 是「每次文件级提炼回什么」的队列（弹出的那一项直接当
    `knowledge_points` 数组）。队列空了就退回「按片段编号造点」，够大多数用例用。
    """

    def __init__(self, *, per_fragment: int = 1) -> None:
        self.calls: list[str] = []
        self.quiz_calls = 0
        self.per_fragment = per_fragment
        self.file_points_replies: list[list[dict]] = []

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
        self.calls.append(stage or "")
        if stage == file_points_module.EXTRACT_STAGE:
            if self.file_points_replies:
                points = self.file_points_replies.pop(0)
            else:
                fragments = prompt.count("[片段 ")
                points = [
                    {"fragment": fragment, "point": f"考点{fragment}-{slot}"}
                    for fragment in range(1, fragments + 1)
                    for slot in range(1, self.per_fragment + 1)
                ]
            return json.dumps({"knowledge_points": points}, ensure_ascii=False), "stop"
        if stage == "knowledge_points":
            return _points_from_prompt(prompt), "stop"
        self.quiz_calls += 1
        return _quiz_payload("fill" if "出填空题" in prompt else "choice", self.quiz_calls), "stop"

    def stages(self) -> list[str]:
        return list(self.calls)


@pytest.fixture
def chat(monkeypatch):
    from services import quiz_generation_service as quiz_module

    stub = _P1Chat()
    monkeypatch.setattr(quiz_module, "get_chat_client", lambda: stub)
    return stub


# ==========================================================================
# 造数与查询
# ==========================================================================


async def _attach_to(db, *, notebook_id: str, file_id: str, name: str = "副本") -> None:
    """把已经存在的文件挂进另一本笔记本（内容寻址的第二次上传就是这样）。"""
    async with db() as session:
        await session.execute(
            text(
                """
                INSERT INTO notebook_files
                    (id, notebook_id, file_id, display_name, is_enabled, added_at)
                VALUES (:id, :notebook_id, :file_id, :name, true,
                        now() AT TIME ZONE 'UTC')
                ON CONFLICT (notebook_id, file_id) DO NOTHING
                """
            ),
            {
                "id": uuid.uuid4(),
                "notebook_id": uuid.UUID(notebook_id),
                "file_id": uuid.UUID(file_id),
                "name": name,
            },
        )
        await session.commit()


async def _points_of(db, notebook_id: str):
    return await fetch_all(
        db,
        "SELECT id, name, aliases FROM notebook_knowledge_points"
        " WHERE notebook_id = :notebook_id ORDER BY name",
        {"notebook_id": uuid.UUID(notebook_id)},
    )


async def _evidence_of(db, notebook_id: str):
    return await fetch_all(
        db,
        "SELECT c.file_id::text AS file_id, p.name AS point"
        "  FROM knowledge_point_evidence e"
        "  JOIN chunks c ON c.id = e.chunk_id"
        "  JOIN notebook_knowledge_points p ON p.id = e.point_id"
        " WHERE p.notebook_id = :notebook_id",
        {"notebook_id": uuid.UUID(notebook_id)},
    )


async def _set_points(db, set_id: str):
    return await fetch_all(
        db,
        "SELECT file_id::text AS file_id, point, chapter, page, section_idx,"
        "       point_id"
        "  FROM quiz_set_knowledge_points WHERE set_id = :id"
        " ORDER BY created_at, id",
        {"id": uuid.UUID(set_id)},
    )


async def _ensure(service, file_id: str, notebook_id: str):
    import time

    return await service.ensure_file_points(
        file_id, notebook_id, deadline_at=time.monotonic() + 60
    )


# ==========================================================================
# 1. 两份课件含同一概念 → 1 条点、2 条证据、aliases 有记录
# ==========================================================================


@requires_db
@pytest.mark.asyncio
async def test_acceptance_01_same_concept_in_two_files_is_one_point(db, chat):
    """1：两份课件的同一个概念**合成一条点**，两条证据，被合并的写法进 aliases。

    两种写法（「LL(1) 判定条件」/「ll1判定条件」）归一化后同键，所以是同一个概念。
    主名留先出现的写法，另一种进 `aliases`——这就是施工单 §7.1 的「接受合并 + 留痕」。

    反例同样重要：两份课件**逐字相同**的写法不该记出假别名（`name == 新name` 时
    aliases 原样不动）。这一点在同一条用例里顺手钉住。
    """
    user = unique_user("t_p1_a1")
    async with make_db() as db:
        try:
            notebook_id = await _notebook(db, user, "P1 验收 1")
            left = await _seed_file(
                db, user_id=user, notebook_id=notebook_id, filename="课件A.docx",
                chunks=[{"content": "A 讲 LL(1) 判定条件", "section": 0, "heading": "第1章"}],
            )
            right = await _seed_file(
                db, user_id=user, notebook_id=notebook_id, filename="课件B.docx",
                chunks=[{"content": "B 讲 ll1判定条件", "section": 2, "heading": "第3章"}],
            )
            chat.file_points_replies = [
                [{"fragment": 1, "point": "LL(1) 判定条件"}],
                [{"fragment": 1, "point": "ll1判定条件"}],
            ]
            service = FilePointsService(session_factory=db)
            assert (await _ensure(service, left, notebook_id))[0] == "ok"
            assert (await _ensure(service, right, notebook_id))[0] == "ok"

            points = await _points_of(db, notebook_id)
            assert len(points) == 1, points
            assert points[0]["name"] == "LL(1) 判定条件"
            assert points[0]["aliases"] == ["ll1判定条件"]

            evidence = await _evidence_of(db, notebook_id)
            assert {row["file_id"] for row in evidence} == {left, right}
            assert len(evidence) == 2

            # 逐字相同的写法：同一份文件重提一次，别名不许长出新的一条（假别名）
            chat.file_points_replies = [[{"fragment": 1, "point": "LL(1) 判定条件"}]]
            async with db() as session:
                await session.execute(
                    text(
                        "DELETE FROM notebook_knowledge_extractions"
                        " WHERE notebook_id = :notebook_id AND file_id = :file_id"
                    ),
                    {"notebook_id": uuid.UUID(notebook_id), "file_id": uuid.UUID(left)},
                )
                await session.commit()
            assert (await _ensure(service, left, notebook_id))[0] == "ok"
            points = await _points_of(db, notebook_id)
            assert points[0]["aliases"] == ["ll1判定条件"], "主名不该被记成自己的别名"
        finally:
            await cleanup_user(db, user)


# ==========================================================================
# 2. 勾两份课件出题 → 题目的证据跨两个文件
# ==========================================================================


@requires_db
@pytest.mark.asyncio
async def test_acceptance_02_two_files_select_chunks_from_both(db, chat):
    """2：一套题勾了两份课件 → `quizzes.source_chunk_ids` 里**两个文件的块都在**。

    判据用 `source_chunk_ids`（块 id）而不是 `source_file_ids`：后者只能证明
    「题目知道有两份资料」，前者才能证明「这一题真的是两份资料的块拼出来的」。

    `count=2` 是刻意的：覆盖轮给每份文件各 1 节，两题正好一人一节，于是「两份文件
    各出一道题」是**计划**保证的，不依赖等距抽样恰好抽到哪一节。
    """
    user = unique_user("t_p1_a2")
    async with make_db() as db:
        try:
            notebook_id = await _notebook(db, user, "P1 验收 2")
            left = await _seed_file(
                db, user_id=user, notebook_id=notebook_id, filename="课件A.docx",
                chunks=_section_chunks(4),
            )
            right = await _seed_file(
                db, user_id=user, notebook_id=notebook_id, filename="课件B.docx",
                chunks=_section_chunks(4, prefix="B第"),
            )
            created = await _create_set(
                db,
                notebook_id=notebook_id,
                user=user,
                file_ids=[left, right],
                count=2,
            )
            await _run_worker(db, created["id"])

            rows = await fetch_all(
                db,
                "SELECT q.source_chunk_ids, c.file_id::text AS file_id"
                "  FROM quizzes q"
                "  CROSS JOIN LATERAL jsonb_array_elements_text(q.source_chunk_ids)"
                "       AS chunk_text"
                "  JOIN chunks c ON c.id = chunk_text::uuid"
                " WHERE q.set_id = :id",
                {"id": uuid.UUID(created["id"])},
            )
            assert rows, "题目应当带出题依据的块"
            assert {row["file_id"] for row in rows} == {left, right}, (
                "取材没有跨两个文件：" f"{sorted({row['file_id'] for row in rows})}"
            )
        finally:
            await cleanup_user(db, user)


# ==========================================================================
# 3. 同一文件在两本笔记本
# ==========================================================================


@requires_db
@pytest.mark.asyncio
async def test_acceptance_03_same_file_in_two_notebooks(db, chat):
    """3：同一份文件被两本笔记本引用 → 各一份点；状态表两行。

    P1 之前这一步是做不到的：`file_knowledge_extractions` 的主键是 `file_id`，
    两本笔记本会共用一行状态，一方的 `gave_up` 会毒到另一方。
    """
    user = unique_user("t_p1_a3")
    async with make_db() as db:
        try:
            first = await _notebook(db, user, "P1 验收 3-甲")
            second = await _notebook(db, user, "P1 验收 3-乙")
            file_id = await _seed_file(
                db, user_id=user, notebook_id=first, filename="同一份.docx",
                chunks=[{"content": "讲死锁", "section": 0, "heading": "第1章"}],
            )
            await _attach_to(db, notebook_id=second, file_id=file_id)
            chat.file_points_replies = [
                [{"fragment": 1, "point": "死锁"}],
                [{"fragment": 1, "point": "死锁"}],
            ]
            service = FilePointsService(session_factory=db)

            assert (await _ensure(service, file_id, first))[0] == "ok"
            assert (await _ensure(service, file_id, second))[0] == "ok"

            for notebook in (first, second):
                assert [row["name"] for row in await _points_of(db, notebook)] == ["死锁"]
            states = await fetch_all(
                db,
                "SELECT notebook_id::text AS notebook_id, status"
                "  FROM notebook_knowledge_extractions WHERE file_id = :id",
                {"id": uuid.UUID(file_id)},
            )
            assert {row["notebook_id"] for row in states} == {first, second}
            assert len(states) == 2
            assert all(row["status"] == "ok" for row in states)
        finally:
            await cleanup_user(db, user)


# ==========================================================================
# 4. 重跑提炼：点集 / 证据集不变，无孤儿点
# ==========================================================================


@requires_db
@pytest.mark.asyncio
async def test_acceptance_04_rerun_leaves_no_orphan_points(db, chat):
    """4：同一份文件连提两次 → 点集与证据集一致，且库里没有「没有证据的点」。

    孤儿点是 GC 那一步的证据：点先 UPSERT、证据后写，两步之间崩掉会留下孤儿；
    重跑一次就该自愈（GC 删掉它，自己的证据重新挂回来）。
    """
    user = unique_user("t_p1_a4")
    async with make_db() as db:
        try:
            notebook_id = await _notebook(db, user, "P1 验收 4")
            file_id = await _seed_file(
                db, user_id=user, notebook_id=notebook_id, filename="重跑.docx",
                chunks=[
                    {"content": "第0节：死锁", "section": 0, "heading": "第1章"},
                    {"content": "第1节：活锁", "section": 1, "heading": "第2章"},
                ],
            )
            reply = [
                [{"fragment": 1, "point": "死锁"}],
                [{"fragment": 1, "point": "活锁"}],
            ]
            chat.file_points_replies = list(reply)
            service = FilePointsService(session_factory=db)
            assert (await _ensure(service, file_id, notebook_id))[0] == "ok"
            before = await _points_of(db, notebook_id)
            evidence_before = await _evidence_of(db, notebook_id)

            chat.file_points_replies = list(reply)
            async with db() as session:
                await session.execute(
                    text(
                        "DELETE FROM notebook_knowledge_extractions"
                        " WHERE notebook_id = :notebook_id AND file_id = :file_id"
                    ),
                    {"notebook_id": uuid.UUID(notebook_id), "file_id": uuid.UUID(file_id)},
                )
                await session.commit()
            assert (await _ensure(service, file_id, notebook_id))[0] == "ok"

            assert [row["name"] for row in await _points_of(db, notebook_id)] == [
                row["name"] for row in before
            ]
            assert len(await _evidence_of(db, notebook_id)) == len(evidence_before)
            orphans = await fetch_scalar(
                db,
                "SELECT count(*) FROM notebook_knowledge_points p"
                " WHERE p.notebook_id = :notebook_id"
                "   AND NOT EXISTS ("
                "       SELECT 1 FROM knowledge_point_evidence e WHERE e.point_id = p.id"
                "   )",
                {"notebook_id": uuid.UUID(notebook_id)},
            )
            assert orphans == 0
        finally:
            await cleanup_user(db, user)


# ==========================================================================
# 5. 共享点 GC
# ==========================================================================


@requires_db
@pytest.mark.asyncio
async def test_acceptance_05_shared_point_survives_gc(db, chat):
    """5：A、B 共享一个点 → A 重提后不含它、B 仍含 → **点活着**。

    这是 advisory lock 那条设计的验收面：GC 只删「本笔记本里一条证据都没有」的点。
    A 换了一批点之后，共享点的 A 侧证据没了，但 B 侧还在，所以删不掉。
    """
    user = unique_user("t_p1_a5")
    async with make_db() as db:
        try:
            notebook_id = await _notebook(db, user, "P1 验收 5")
            left = await _seed_file(
                db, user_id=user, notebook_id=notebook_id, filename="课件A.docx",
                chunks=[{"content": "A 也讲死锁", "section": 0, "heading": "第1章"}],
            )
            right = await _seed_file(
                db, user_id=user, notebook_id=notebook_id, filename="课件B.docx",
                chunks=[{"content": "B 讲死锁", "section": 1, "heading": "第2章"}],
            )
            service = FilePointsService(session_factory=db)

            chat.file_points_replies = [[{"fragment": 1, "point": "死锁"}]]
            assert (await _ensure(service, left, notebook_id))[0] == "ok"
            chat.file_points_replies = [[{"fragment": 1, "point": "死锁"}]]
            assert (await _ensure(service, right, notebook_id))[0] == "ok"
            assert len(await _points_of(db, notebook_id)) == 1

            # A 重提，这次不再讲死锁
            chat.file_points_replies = [[{"fragment": 1, "point": "自旋锁"}]]
            async with db() as session:
                await session.execute(
                    text(
                        "DELETE FROM notebook_knowledge_extractions"
                        " WHERE notebook_id = :notebook_id AND file_id = :file_id"
                    ),
                    {"notebook_id": uuid.UUID(notebook_id), "file_id": uuid.UUID(left)},
                )
                await session.commit()
            assert (await _ensure(service, left, notebook_id))[0] == "ok"

            names = [row["name"] for row in await _points_of(db, notebook_id)]
            assert "死锁" in names, f"共享点被误删了：{names}"
            evidence = await _evidence_of(db, notebook_id)
            deadlock = [row for row in evidence if row["point"] == "死锁"]
            assert [row["file_id"] for row in deadlock] == [right], (
                "A 侧的证据该没了，B 侧的该留着"
            )
            # A 的贡献里不再有它
            contributions = await service.contributions(
                notebook_id=notebook_id, file_id=left
            )
            assert [row["point"] for row in contributions] == ["自旋锁"]
        finally:
            await cleanup_user(db, user)


# ==========================================================================
# 8. 新行薄弱节：重做错一道 → 下次出题该节被优先
# ==========================================================================


async def _seed_new_row_history(
    db, *, user, notebook_id, file_id, section_idx, wrong_count=2
):
    """造「新行形状」的答题历史：`quiz_set_knowledge_points.point_id` 有值。

    与 `test_quiz_q1_acceptance._seed_history` 的差别只有这一点：那一版造的是
    P1 之前的行（`point_id IS NULL`）。薄弱节统计若看不见新行，这一条用例就会红——
    这正是施工单 §2.4 要钉的那条（新行的老列必须双写）。
    """
    set_id = uuid.uuid4()
    row_id = uuid.uuid4()
    notebook_point_id = uuid.uuid4()
    async with db() as session:
        await session.execute(
            text(
                """
                INSERT INTO notebook_knowledge_points
                    (id, notebook_id, point_key, name, aliases, created_at)
                VALUES (:id, :notebook_id, :key, :name, '[]'::jsonb,
                        now() AT TIME ZONE 'UTC')
                """
            ),
            {
                "id": notebook_point_id,
                "notebook_id": uuid.UUID(notebook_id),
                "key": file_points_module._point_key(f"薄弱考点{section_idx}"),
                "name": f"薄弱考点{section_idx}",
            },
        )
        await session.execute(
            text(
                """
                INSERT INTO quiz_sets
                    (id, notebook_id, user_id, title, source, requested_count,
                     generated_count, failed_count, status, origin, auto_retries_used,
                     created_at)
                VALUES (:id, :notebook_id, :user_id, '历史卡', 'material', :count,
                        :count, 0, 'completed', 'generated', 0,
                        now() AT TIME ZONE 'UTC')
                """
            ),
            {
                "id": set_id,
                "notebook_id": uuid.UUID(notebook_id),
                "user_id": user,
                "count": wrong_count,
            },
        )
        await session.execute(
            text(
                """
                INSERT INTO quiz_set_knowledge_points
                    (id, set_id, file_id, page, chapter, point, section_idx,
                     point_id, created_at)
                VALUES (:id, :set_id, :file_id, NULL, :chapter, :point, :section,
                        :point_id, now() AT TIME ZONE 'UTC')
                """
            ),
            {
                "id": row_id,
                "set_id": set_id,
                "file_id": uuid.UUID(file_id),
                "chapter": f"第{section_idx}节",
                "point": f"薄弱考点{section_idx}",
                "section": section_idx,
                "point_id": notebook_point_id,
            },
        )
        for index in range(wrong_count):
            quiz_id = uuid.uuid4()
            await session.execute(
                text(
                    """
                    INSERT INTO quizzes
                        (id, set_id, slot, question, correct_answer, options,
                         created_at, updated_at, knowledge_point_id)
                    VALUES (:id, :set_id, :slot, :question, '答案', NULL,
                            now() AT TIME ZONE 'UTC', now() AT TIME ZONE 'UTC', :point)
                    """
                ),
                {
                    "id": quiz_id,
                    "set_id": set_id,
                    "slot": index,
                    "question": f"历史题 {section_idx}-{index}-{uuid.uuid4().hex[:6]}",
                    "point": row_id,
                },
            )
            await session.execute(
                text(
                    """
                    INSERT INTO user_quiz_history
                        (id, quiz_id, set_id, user_id, notebook_id, user_answer,
                         correct_answer, is_correct, time_spent_seconds,
                         attempt_number, created_at)
                    VALUES (:id, :quiz_id, :set_id, :user_id, :notebook_id, '写错了',
                            '答案', false, 3, 1, now() AT TIME ZONE 'UTC')
                    """
                ),
                {
                    "id": uuid.uuid4(),
                    "quiz_id": quiz_id,
                    "set_id": set_id,
                    "user_id": user,
                    "notebook_id": uuid.UUID(notebook_id),
                },
            )
        await session.commit()


@requires_db
@pytest.mark.asyncio
async def test_acceptance_08_new_rows_make_the_weak_section_first_choice(db, chat):
    """8：新行的套卡重做错两道 → 再建一套时那一节进计划（行为断言）。

    等距计划在 8 节里取 0/1/4/7（`test_quiz_q1_acceptance` 的 F1 已经把这件事钉死），
    第 5 节不在里面。所以「第 5 节真的出了一道题」只可能是薄弱节优先级起了作用——
    而这只有在 `_weak_sections` 看得见**新行**（`section_idx` 有值）时才成立。
    """
    user = unique_user("t_p1_a8")
    async with make_db() as db:
        try:
            notebook_id = await _notebook(db, user, "P1 验收 8")
            file_id = await _seed_file(
                db, user_id=user, notebook_id=notebook_id, filename="八节讲义.docx",
                chunks=_section_chunks(8),
            )
            await _seed_new_row_history(
                db, user=user, notebook_id=notebook_id, file_id=file_id, section_idx=5
            )

            created = await _create_set(
                db, notebook_id=notebook_id, user=user, file_ids=[file_id], count=4
            )
            await _run_worker(db, created["id"])

            rows = await fetch_all(
                db,
                "SELECT kp.section_idx AS section_idx"
                "  FROM quizzes q"
                "  JOIN quiz_set_knowledge_points kp ON kp.id = q.knowledge_point_id"
                " WHERE q.set_id = :id",
                {"id": uuid.UUID(created["id"])},
            )
            sections = [row["section_idx"] for row in rows]
            assert len(rows) == 4, sections
            assert 5 in sections, f"薄弱节没有被优先：{sections}"
        finally:
            await cleanup_user(db, user)


# ==========================================================================
# 9 / 11. 老行与迁移后的可用性
# ==========================================================================


async def _seed_old_style_set(db, *, user, notebook_id, file_id, chapter="第3章 死锁",
                              page=42, section_idx=2) -> str:
    """造一张 P1 之前的套卡：知识点行 `point_id IS NULL`，章节与页码都在老列上。"""
    set_id = uuid.uuid4()
    row_id = uuid.uuid4()
    async with db() as session:
        await session.execute(
            text(
                """
                INSERT INTO quiz_sets
                    (id, notebook_id, user_id, title, source, requested_count,
                     generated_count, failed_count, status, origin, auto_retries_used,
                     created_at, completed_at)
                VALUES (:id, :notebook_id, :user_id, '迁移前的老卡', 'material', 1,
                        1, 0, 'completed', 'generated', 0,
                        now() AT TIME ZONE 'UTC', now() AT TIME ZONE 'UTC')
                """
            ),
            {"id": set_id, "notebook_id": uuid.UUID(notebook_id), "user_id": user},
        )
        await session.execute(
            text(
                """
                INSERT INTO quiz_set_knowledge_points
                    (id, set_id, file_id, page, chapter, point, section_idx,
                     point_id, created_at)
                VALUES (:id, :set_id, :file_id, :page, :chapter, '老知识点', :section,
                        NULL, now() AT TIME ZONE 'UTC')
                """
            ),
            {
                "id": row_id,
                "set_id": set_id,
                "file_id": uuid.UUID(file_id),
                "page": page,
                "chapter": chapter,
                "section": section_idx,
            },
        )
        await session.execute(
            text(
                """
                INSERT INTO quizzes
                    (id, set_id, slot, question, correct_answer, options,
                     created_at, updated_at, knowledge_point_id)
                VALUES (:id, :set_id, 0, '老题', '答案', NULL,
                        now() AT TIME ZONE 'UTC', now() AT TIME ZONE 'UTC', :point)
                """
            ),
            {"id": uuid.uuid4(), "set_id": set_id, "point": row_id},
        )
        await session.commit()
    return str(set_id)


async def _detail_points(client, set_id: str, user: str):
    response = await client.get(f"/api/quiz-sets/{set_id}", headers=headers_for(user))
    assert response.status_code == 200, response.text
    return response.json()["knowledge_points"]


@requires_db
@pytest.mark.asyncio
async def test_acceptance_09_old_rows_still_show_chapter_and_page(monkeypatch, tmp_path):
    """9：`point_id IS NULL` 的老套卡，详情页的章节与页码照旧显示。

    双写的理由之一就是这个：详情接口读的是老列，一行都不用改。如果哪天有人把它
    改成「从点表 join 出章节」，老行会静默变成「未标注 / 无页码」。
    """
    user = unique_user("t_p1_a9")
    async with make_db() as db:
        try:
            notebook_id = await _notebook(db, user, "P1 验收 9")
            file_id = await _seed_file(
                db, user_id=user, notebook_id=notebook_id, filename="老课件.docx",
                chunks=[{"content": "第3章 死锁", "section": 2, "heading": "第3章 死锁",
                         "page": 42}],
            )
            set_id = await _seed_old_style_set(
                db, user=user, notebook_id=notebook_id, file_id=file_id
            )
            async with make_client(monkeypatch, db, tmp_path) as (client, *_):
                points = await _detail_points(client, set_id, user)
            assert len(points) == 1
            assert points[0]["chapter"] == "第3章 死锁"
            assert points[0]["page"] == 42
            assert points[0]["section_idx"] == 2
        finally:
            await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_acceptance_11_migrated_sets_stay_usable(monkeypatch, tmp_path, chat):
    """11：迁移完成后**老套卡详情仍能看到章节与页码**，**新出题能跨文件取材**。

    两条一起验，因为它们描述的是同一件事：迁移是加法——老东西照旧能看，新东西
    多了一个维度。任何一条坏掉，用户看到的是「升级之后某个功能悄悄没了」。
    """
    user = unique_user("t_p1_a11")
    async with make_db() as db:
        try:
            notebook_id = await _notebook(db, user, "P1 验收 11")
            old_file = await _seed_file(
                db, user_id=user, notebook_id=notebook_id, filename="老课件.docx",
                chunks=[{"content": "第1章 概述", "section": 0, "heading": "第1章 概述"}],
            )
            set_id = await _seed_old_style_set(
                db, user=user, notebook_id=notebook_id, file_id=old_file,
                chapter="第1章 概述", page=7, section_idx=0,
            )

            left = await _seed_file(
                db, user_id=user, notebook_id=notebook_id, filename="新课件A.docx",
                chunks=_section_chunks(4),
            )
            right = await _seed_file(
                db, user_id=user, notebook_id=notebook_id, filename="新课件B.docx",
                chunks=_section_chunks(4, prefix="B第"),
            )
            created = await _create_set(
                db, notebook_id=notebook_id, user=user, file_ids=[left, right], count=2
            )
            await _run_worker(db, created["id"])

            async with make_client(monkeypatch, db, tmp_path) as (client, *_):
                old_points = await _detail_points(client, set_id, user)
            assert old_points[0]["chapter"] == "第1章 概述"
            assert old_points[0]["page"] == 7

            rows = await fetch_all(
                db,
                "SELECT q.slot AS slot, c.file_id::text AS file_id"
                "  FROM quizzes q"
                "  CROSS JOIN LATERAL jsonb_array_elements_text(q.source_chunk_ids)"
                "       AS chunk_text"
                "  JOIN chunks c ON c.id = chunk_text::uuid"
                " WHERE q.set_id = :id",
                {"id": uuid.UUID(created["id"])},
            )
            detail = await fetch_all(
                db,
                "SELECT q.slot, kp.file_id::text AS file_id, kp.section_idx,"
                "       jsonb_array_length(COALESCE(q.source_chunk_ids, '[]'::jsonb))"
                "       AS evidence"
                "  FROM quizzes q"
                "  LEFT JOIN quiz_set_knowledge_points kp"
                "    ON kp.id = q.knowledge_point_id"
                " WHERE q.set_id = :id ORDER BY q.slot",
                {"id": uuid.UUID(created["id"])},
            )
            assert {row["file_id"] for row in rows} == {left, right}, detail
        finally:
            await cleanup_user(db, user)


# ==========================================================================
# 10. 新库：create_all + 026 → 能上传一份课件并出题
# ==========================================================================


@asynccontextmanager
async def _scratch_schema(name: str):
    """在同一个库里开一个**空 schema** 当「新库」用（这个账号没有 CREATEDB 权限）。

    `search_path` 把它排在最前，于是 `create_all` / 迁移 / 所有查询都落在它里面，
    `public` 只用来解析 `vector` 类型。用完整个 schema 删掉，主库一行不动。
    """
    url = make_url(get_settings().database_url)
    admin = create_async_engine(url, isolation_level="AUTOCOMMIT")
    async with admin.connect() as conn:
        await conn.execute(text(f'CREATE SCHEMA "{name}"'))
    engine = create_async_engine(
        url,
        poolclass=NullPool,
        connect_args={"server_settings": {"search_path": f'"{name}",public'}},
    )
    maker = async_sessionmaker(engine, expire_on_commit=False)

    @asynccontextmanager
    async def factory():
        async with maker() as session:
            try:
                yield session
                await session.commit()
            except BaseException:
                await session.rollback()
                raise

    try:
        yield factory
    finally:
        await engine.dispose()
        async with admin.connect() as conn:
            await conn.execute(text(f'DROP SCHEMA "{name}" CASCADE'))
        await admin.dispose()


def _load_migration_026():
    """按文件路径加载 `026_*.py`（模块名以数字开头，`import` 语句写不出来）。

    必须先塞进 `sys.modules`：脚本里有 `@dataclass`，而 dataclass 解析注解时要拿
    `sys.modules[cls.__module__]`，没注册就会 AttributeError。
    """
    import sys

    module_name = "p1_migration_026"
    spec = importlib.util.spec_from_file_location(module_name, MIGRATION_026)
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


@requires_db
@pytest.mark.asyncio
async def test_acceptance_10_fresh_schema_uploads_and_generates(monkeypatch, tmp_path, chat):
    """10：空库 `create_all` + 026 跑完之后，上传一份真课件、出一套题，跑通。

    不看 schema 形状（那是迁移脚本自己的对账），看的是**这条路走得通**：
    上传 → 切块 → 提炼 → 出题，全程落在新表上。

    「空库」用**空 schema** 造：这个账号没有 CREATEDB 权限（`CREATE DATABASE` 报
    权限不足），所以用 `search_path` 隔离出一个干净的命名空间，再用
    `Table.to_metadata(schema=...)` 把 models 的全部表**复制一份**建进去。
    `create_all` 不行：它的 checkfirst 走的是可见性判断，`public` 里的同名表会被
    当成「已经存在」，结果一张表都不建。
    """
    from sqlalchemy import MetaData

    from storage.models import Base

    user = unique_user("t_p1_a10")
    schema = f"p1_scratch_{uuid.uuid4().hex[:8]}"
    async with _scratch_schema(schema) as db:
        try:
            # ① 建表（新库走 create_all 那条路，不走迁移）
            scratch = MetaData()
            for table in Base.metadata.tables.values():
                table.to_metadata(scratch, schema=schema)
            async with db() as session:
                connection = await session.connection()
                await connection.run_sync(scratch.create_all)
                await session.commit()
            assert await fetch_scalar(
                db,
                "SELECT count(*) FROM information_schema.tables"
                " WHERE table_schema = :schema AND table_name = 'notebook_knowledge_points'",
                {"schema": schema},
            ) == 1

            # ② 再跑 026：新库上它只做「什么都不用搬」的那一支，不许报错
            migration = _load_migration_026()
            monkeypatch.setattr(migration, "BACKUP_DIR", tmp_path / "backups")
            report = await migration.apply(session_factory=db)
            assert report.executed is True

            # ③ 上传一份真 DOCX（解析、切块、embedding 全是替身/真实夹具）
            async with make_client(monkeypatch, db, tmp_path) as (client, *_):
                notebook = (
                    await client.post(
                        "/api/notebooks",
                        json={"title": "新库验收"},
                        headers=headers_for(user),
                    )
                ).json()
                notebook_id = notebook["notebook_id"]
                uploaded = await client.post(
                    f"/api/notebooks/{notebook_id}/files",
                    files={
                        "file": (
                            "操作系统第3章.docx",
                            docx_bytes(),
                            "application/vnd.openxmlformats-officedocument"
                            ".wordprocessingml.document",
                        )
                    },
                    headers=headers_for(user),
                )
            assert uploaded.status_code == 200, uploaded.text
            file_id = uploaded.json()["file_id"]
            assert uploaded.json()["chunk_count"] >= 1

            # ④ 出题：文件级提炼 + 复制进套卡 + 排题
            created = await _create_set(
                db, notebook_id=notebook_id, user=user, file_ids=[file_id], count=3
            )
            await _run_worker(db, created["id"])

            assert await fetch_scalar(
                db,
                "SELECT count(*) FROM quizzes WHERE set_id = :id",
                {"id": uuid.UUID(created["id"])},
            ) >= 1
            assert await fetch_scalar(
                db,
                "SELECT count(*) FROM notebook_knowledge_points"
                " WHERE notebook_id = :id",
                {"id": uuid.UUID(notebook_id)},
            ) >= 1, "提炼结果应当落在新表上"
            assert await fetch_scalar(
                db,
                "SELECT count(*) FROM knowledge_point_evidence e"
                "  JOIN notebook_knowledge_points p ON p.id = e.point_id"
                " WHERE p.notebook_id = :id",
                {"id": uuid.UUID(notebook_id)},
            ) >= 1, "点必须有证据（没有证据的点会被 GC 删掉）"
        finally:
            await cleanup_user(db, user)


# ==========================================================================
# 12. aliases 并发
# ==========================================================================


@requires_db
@pytest.mark.asyncio
async def test_acceptance_12_concurrent_merge_keeps_both_spellings(db, chat):
    """12：两份文件**同时**提炼同名点 → 两种写法都留住，不丢。

    并发下 `ON CONFLICT DO UPDATE` 必须是一条语句完成「读已有别名 + 追加」，
    分成两条语句（先查再改）就会丢更新：两边都读到 `[]`，都写回只有自己那一种写法。
    advisory lock 又把「换证据 + GC」那一段串起来，所以这里同时验了不误删。
    """
    user = unique_user("t_p1_a12")
    async with make_db() as db:
        try:
            notebook_id = await _notebook(db, user, "P1 验收 12")
            left = await _seed_file(
                db, user_id=user, notebook_id=notebook_id, filename="前端.docx",
                chunks=[{"content": "讲 React", "section": 0, "heading": "第1章"}],
            )
            right = await _seed_file(
                db, user_id=user, notebook_id=notebook_id, filename="agent.docx",
                chunks=[{"content": "讲 ReAct", "section": 0, "heading": "第2章"}],
            )

            # 替身按片段正文里的写法回点：两个文件各自回自己的名字，与调用次序无关
            # （`gather` 的完成顺序不确定，按队列回话会让这条用例变成在测调度）
            def _by_content(messages, **kwargs):
                prompt = messages[0]["content"]
                stage = kwargs.get("stage")
                chat.calls.append(stage or "")
                if stage == file_points_module.EXTRACT_STAGE:
                    name = "React" if "React" in prompt else "ReAct"
                    return json.dumps(
                        {"knowledge_points": [{"fragment": 1, "point": name}]},
                        ensure_ascii=False,
                    ), "stop"
                if stage == "knowledge_points":
                    return _points_from_prompt(prompt), "stop"
                chat.quiz_calls += 1
                return _quiz_payload("choice", chat.quiz_calls), "stop"

            chat.text_with_finish_reason = _by_content

            service = FilePointsService(session_factory=db)
            results = await asyncio.gather(
                _ensure(service, left, notebook_id),
                _ensure(service, right, notebook_id),
                return_exceptions=True,
            )
            for result in results:
                assert not isinstance(result, BaseException), result
                assert result[0] == "ok", result

            points = await _points_of(db, notebook_id)
            assert len(points) == 1, points
            spellings = {points[0]["name"], *points[0]["aliases"]}
            assert spellings == {"React", "ReAct"}, points[0]
            assert len(await _evidence_of(db, notebook_id)) == 2
        finally:
            await cleanup_user(db, user)
