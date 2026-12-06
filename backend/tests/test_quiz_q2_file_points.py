
from __future__ import annotations

import asyncio
import json
import threading
import time
import uuid

import pytest
from sqlalchemy import text

from exceptions import DeadlineExceeded
from notebook_test_utils import (
    cleanup_user,
    fetch_all,
    fetch_scalar,
    make_db,
    requires_db,
    unique_user,
)
from modules.files import points as file_points_module
from test_quiz_q1_acceptance import (
    _create_set,
    _notebook,
    _points_from_prompt,
    _quiz_payload,
    _run_worker,
    _seed_file,
)

DIM = 2048


def _one_hot(index: int) -> str:
    vector = [0.0] * DIM
    vector[index % DIM] = 1.0
    return "[" + ",".join(repr(value) for value in vector) + "]"




def _file_points_payload(prompt: str, batch_no: int) -> str:
    fragments = prompt.count("[片段 ")
    points = [
        {"fragment": fragment, "point": f"考点{batch_no}-{fragment}-{slot}"}
        for fragment in range(1, fragments + 1)
        for slot in (1, 2)
    ]
    return json.dumps({"knowledge_points": points}, ensure_ascii=False)


class _Chat:

    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.quiz_calls = 0
        self.batch_calls = 0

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
        self.calls.append({"prompt": prompt, "stage": stage, "deadline_at": deadline_at})
        if stage == "file_knowledge_points":
            self.batch_calls += 1
            return _file_points_payload(prompt, self.batch_calls), "stop"
        if stage == "knowledge_points":
            return _points_from_prompt(prompt), "stop"
        self.quiz_calls += 1
        return _quiz_payload("fill" if "出填空题" in prompt else "choice", self.quiz_calls), "stop"

    def stages(self) -> list[str]:
        return [call["stage"] for call in self.calls]

    def reset(self) -> None:
        self.calls.clear()
        self.quiz_calls = 0
        self.batch_calls = 0


@pytest.fixture
def chat(monkeypatch):
    from modules.quiz import generation as module

    stub = _Chat()
    monkeypatch.setattr(module, "get_chat_client", lambda: stub)
    return stub




def _pdf_chunks(count: int, *, chars: int = 700, start_page: int = 1) -> list[dict]:
    return [
        {
            "content": f"第{index + start_page}页：考点{index}。" + "说明" * (chars // 2),
            "page": start_page + index,
        }
        for index in range(count)
    ]


async def _set_points(db, set_id: str):
    return await fetch_all(
        db,
        "SELECT file_id, point, chapter, section_idx, page FROM quiz_set_knowledge_points"
        " WHERE set_id = :id ORDER BY created_at, id",
        {"id": uuid.UUID(set_id)},
    )


async def _file_state(db, file_id: str):
    rows = await fetch_all(
        db,
        "SELECT status, retry_count, batch_total, batch_done, truncated,"
        "       chunks_fingerprint"
        " FROM notebook_knowledge_extractions WHERE file_id = :id",
        {"id": uuid.UUID(file_id)},
    )
    return rows[0] if rows else None


async def _fingerprint(db, file_id: str) -> str:
    async with db() as session:
        return await file_points_module._chunk_fingerprint(session, uuid.UUID(file_id))




@requires_db
@pytest.mark.asyncio
async def test_second_set_reuses_file_points_without_any_model_call(chat):
    """1 + 2：第一套慢（提炼 + 落库条目 ≥ 9），第二套**一次提炼调用都没有**。"""
    user = unique_user("t_q2_acc1")
    async with make_db() as db:
        try:
            notebook_id = await _notebook(db, user, "Q2 两套题")
            file_id = await _seed_file(
                db,
                user_id=user,
                notebook_id=notebook_id,
                filename="57页课件.pdf",
                chunks=_pdf_chunks(12),
            )

            first = await _create_set(
                db, notebook_id=notebook_id, user=user, file_ids=[file_id], count=3
            )
            await _run_worker(db, first["id"])

            extracted = [call for call in chat.calls if call["stage"] == "file_knowledge_points"]
            assert extracted, "第一套应当现场提炼"
            assert len(extracted) >= 2, "12 块 × 700 字该分成多批，不是一批读完"

            points = await _set_points(db, first["id"])
            assert len(points) >= 9, f"落库条目只有 {len(points)} 条"
            pages = [row["page"] for row in points if row["page"] is not None]
            assert pages and min(pages) <= 2, f"没覆盖到开头：{sorted(pages)}"
            assert max(pages) >= 10, f"没覆盖到结尾：{sorted(pages)}"

            state = await _file_state(db, file_id)
            assert state["status"] == "ok"
            assert state["batch_done"] == state["batch_total"]

            chat.reset()
            second = await _create_set(
                db, notebook_id=notebook_id, user=user, file_ids=[file_id], count=3
            )
            await _run_worker(db, second["id"])

            assert chat.stages().count("file_knowledge_points") == 0, (
                "第二套不该再提炼一次："
                f"{[call['stage'] for call in chat.calls]}"
            )
            second_points = await _set_points(db, second["id"])
            assert len(second_points) >= 9
            assert {row["point"] for row in second_points} == {
                row["point"] for row in points
            }
            assert await fetch_scalar(
                db,
                "SELECT status FROM quiz_sets WHERE id = :id",
                {"id": uuid.UUID(second["id"])},
            ) == "completed"
        finally:
            await cleanup_user(db, user)




@requires_db
@pytest.mark.asyncio
async def test_points_are_copied_with_section_and_chapter(chat):
    """按节的文件：复制进套卡表时带上 `section_idx` 与 `chapter`（薄弱节聚合要用）。"""
    user = unique_user("t_q2_copy")
    async with make_db() as db:
        try:
            notebook_id = await _notebook(db, user, "Q2 复制")
            file_id = await _seed_file(
                db,
                user_id=user,
                notebook_id=notebook_id,
                filename="有节的讲义.docx",
                chunks=[
                    {"content": "第0节：正则表达式与 NFA", "section": 0, "heading": "第1章 词法分析"},
                    {"content": "第1节：FIRST 与 FOLLOW 集合", "section": 1, "heading": "第2章 语法分析"},
                ],
            )
            created = await _create_set(
                db, notebook_id=notebook_id, user=user, file_ids=[file_id], count=2
            )
            await _run_worker(db, created["id"])

            points = await _set_points(db, created["id"])
            assert points, "清单应当被复制进套卡表"
            assert {row["section_idx"] for row in points} == {0, 1}
            chapters = {row["chapter"] for row in points}
            assert "第1章 词法分析" in chapters
            assert "第2章 语法分析" in chapters
            assert all(str(row["file_id"]) == file_id for row in points)
        finally:
            await cleanup_user(db, user)




@requires_db
@pytest.mark.asyncio
async def test_copied_points_carry_the_notebook_point_id(chat):
    """双写（施工单 §2.4）：新行同时有 `point_id` 与从主证据推导的老列。

    只填 `point_id` 是不行的：`_weak_sections` 的 `WHERE kp.section_idx IS NOT NULL`
    会把所有新行滤掉（薄弱节统计静默归零），`_section_usage` 按
    `(file_id, section_idx, page)` 分组会把新行全落到垃圾键上。
    这条用例同时钉住「两套都写」，将来谁想「省一列」会先撞到这里。
    """
    user = unique_user("t_q2_dw")
    async with make_db() as db:
        try:
            notebook_id = await _notebook(db, user, "P1 双写")
            file_id = await _seed_file(
                db,
                user_id=user,
                notebook_id=notebook_id,
                filename="有节的讲义.docx",
                chunks=[
                    {"content": "第0节：正则表达式与 NFA", "section": 0, "heading": "第1章 词法分析"},
                    {"content": "第1节：FIRST 与 FOLLOW 集合", "section": 1, "heading": "第2章 语法分析"},
                ],
            )
            created = await _create_set(
                db, notebook_id=notebook_id, user=user, file_ids=[file_id], count=2
            )
            await _run_worker(db, created["id"])

            rows = await fetch_all(
                db,
                "SELECT kp.point_id::text AS point_id, kp.file_id, kp.section_idx,"
                "       kp.chapter, kp.page, p.notebook_id"
                "  FROM quiz_set_knowledge_points kp"
                "  JOIN notebook_knowledge_points p ON p.id = kp.point_id"
                " WHERE kp.set_id = :id",
                {"id": uuid.UUID(created["id"])},
            )
            assert rows, "清单应当被复制进套卡表"
            for row in rows:
                assert str(row["notebook_id"]) == notebook_id
                assert str(row["file_id"]) == file_id
                assert row["section_idx"] is not None
                assert row["chapter"] and row["chapter"] != ""
            assert {row["section_idx"] for row in rows} == {0, 1}
        finally:
            await cleanup_user(db, user)




@requires_db
@pytest.mark.asyncio
async def test_scanned_file_falls_back_to_sampling_and_still_generates(chat):
    """6：扫描件（没有文字层）→ `no_text_layer`、不报错、本套退回抽样照常出题。"""
    user = unique_user("t_q2_scan")
    async with make_db() as db:
        try:
            notebook_id = await _notebook(db, user, "Q2 扫描件")
            file_id = await _seed_file(
                db,
                user_id=user,
                notebook_id=notebook_id,
                filename="扫描件.pdf",
                chunks=[{"content": "   ", "page": 1}, {"content": "\n\t", "page": 2}],
            )
            created = await _create_set(
                db, notebook_id=notebook_id, user=user, file_ids=[file_id], count=2
            )
            await _run_worker(db, created["id"])

            state = await _file_state(db, file_id)
            assert state["status"] == "no_text_layer"
            assert chat.stages().count("file_knowledge_points") == 0, "没有文字层不该花提炼调用"
            assert chat.stages().count("knowledge_points") == 1
            assert await fetch_scalar(
                db,
                "SELECT COUNT(*) FROM quizzes WHERE set_id = :id",
                {"id": uuid.UUID(created["id"])},
            ) == 2
            assert await fetch_scalar(
                db,
                "SELECT status FROM quiz_sets WHERE id = :id",
                {"id": uuid.UUID(created["id"])},
            ) == "completed"
        finally:
            await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_gave_up_file_keeps_the_set_going_via_sampling(chat):
    """7：提炼两次都失败 → `gave_up`，本套走抽样照常出题，卡片有原因。"""
    user = unique_user("t_q2_gaveup")
    async with make_db() as db:
        try:
            notebook_id = await _notebook(db, user, "Q2 兜底")
            file_id = await _seed_file(
                db,
                user_id=user,
                notebook_id=notebook_id,
                filename="有毒的.pdf",
                chunks=_pdf_chunks(2),
            )
            fingerprint = await _fingerprint(db, file_id)
            async with db() as session:
                await session.execute(
                    text(
                        """
                        INSERT INTO notebook_knowledge_extractions
                            (notebook_id, file_id, status, extracted_at, batch_total,
                             batch_done, truncated, retry_count,
                             chunks_fingerprint, error_message)
                        VALUES (:notebook_id, :id, 'gave_up', NULL, 1, 0, false, 2,
                                :fingerprint, '模型回了坏 JSON')
                        """
                    ),
                    {
                        "notebook_id": uuid.UUID(notebook_id),
                        "id": uuid.UUID(file_id),
                        "fingerprint": fingerprint,
                    },
                )
                await session.commit()

            created = await _create_set(
                db, notebook_id=notebook_id, user=user, file_ids=[file_id], count=2
            )
            await _run_worker(db, created["id"])

            assert chat.stages().count("file_knowledge_points") == 0, "gave_up 之后不许再烧调用"
            assert chat.stages().count("knowledge_points") == 1, "退回按套抽样提炼"
            assert await fetch_scalar(
                db,
                "SELECT COUNT(*) FROM quizzes WHERE set_id = :id",
                {"id": uuid.UUID(created["id"])},
            ) == 2
            state = await _file_state(db, file_id)
            assert state["status"] == "gave_up"
        finally:
            await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_empty_list_falls_back_to_sampling_and_is_not_retried(monkeypatch):
    """7b：模型返回空列表 → `status='empty'`、本套退回抽样、**第二次不再调模型**。"""
    user = unique_user("t_q2_empty")

    class _EmptyChat(_Chat):
        def text_with_finish_reason(self, messages, **kwargs):
            prompt = messages[0]["content"]
            self.calls.append(
                {"prompt": prompt, "stage": kwargs.get("stage"), "deadline_at": None}
            )
            if kwargs.get("stage") == "file_knowledge_points":
                return json.dumps({"knowledge_points": []}), "stop"
            if kwargs.get("stage") == "knowledge_points":
                return _points_from_prompt(prompt), "stop"
            self.quiz_calls += 1
            return _quiz_payload("choice", self.quiz_calls), "stop"

    stub = _EmptyChat()
    from modules.quiz import generation as module

    monkeypatch.setattr(module, "get_chat_client", lambda: stub)

    async with make_db() as db:
        try:
            notebook_id = await _notebook(db, user, "Q2 空清单")
            file_id = await _seed_file(
                db, user_id=user, notebook_id=notebook_id, filename="空清单.pdf",
                chunks=_pdf_chunks(3),
            )
            first = await _create_set(
                db, notebook_id=notebook_id, user=user, file_ids=[file_id], count=2
            )
            await _run_worker(db, first["id"])

            state = await _file_state(db, file_id)
            assert state["status"] == "empty", "0 个点不许写成 ok"
            assert state["retry_count"] == 0, "空清单不是失败，不算进连续失败次数"
            extracts = [call for call in stub.calls if call["stage"] == "file_knowledge_points"]
            assert len(extracts) == 1
            assert chat_stages(stub).count("knowledge_points") == 1
            assert await fetch_scalar(
                db,
                "SELECT COUNT(*) FROM quizzes WHERE set_id = :id",
                {"id": uuid.UUID(first["id"])},
            ) == 2

            stub.calls.clear()
            second = await _create_set(
                db, notebook_id=notebook_id, user=user, file_ids=[file_id], count=2
            )
            await _run_worker(db, second["id"])
            assert chat_stages(stub).count("file_knowledge_points") == 0, "empty 不该重试"
            assert (await _file_state(db, file_id))["status"] == "empty"
        finally:
            await cleanup_user(db, user)


def chat_stages(stub) -> list[str]:
    return [call["stage"] for call in stub.calls]




@requires_db
@pytest.mark.asyncio
async def test_mixed_files_decide_per_file(chat):
    """一份有清单、一份没有 → 有清单的用清单（0 次提炼），没有的退回抽样。"""
    user = unique_user("t_q2_mixed")
    async with make_db() as db:
        try:
            notebook_id = await _notebook(db, user, "Q2 混合")
            cached = await _seed_file(
                db, user_id=user, notebook_id=notebook_id, filename="有缓存.pdf",
                chunks=_pdf_chunks(3, start_page=1),
            )
            scanned = await _seed_file(
                db, user_id=user, notebook_id=notebook_id, filename="没文字.pdf",
                chunks=[{"content": "  ", "page": 1}],
            )
            recorder_status, recorder_ids = await file_points_module.FilePointsService(
                session_factory=db
            ).ensure_file_points(
                cached, notebook_id, deadline_at=time.monotonic() + 60
            )
            assert recorder_status == "ok" and recorder_ids
            chat.reset()

            created = await _create_set(
                db,
                notebook_id=notebook_id,
                user=user,
                file_ids=[cached, scanned],
                count=2,
            )
            await _run_worker(db, created["id"])

            assert chat.stages().count("file_knowledge_points") == 0, "有清单的那份不该再提炼"
            points = await _set_points(db, created["id"])
            assert points, "有清单的那份应当被复制进套卡表"
            assert {str(row["file_id"]) for row in points} == {cached}
            assert await fetch_scalar(
                db,
                "SELECT COUNT(*) FROM quizzes WHERE set_id = :id",
                {"id": uuid.UUID(created["id"])},
            ) >= 1
        finally:
            await cleanup_user(db, user)




@requires_db
@pytest.mark.asyncio
async def test_same_concept_from_two_files_merges_with_evidence_from_both(monkeypatch):
    """跨文件同名 → **一个点、两条证据**；套卡表仍按 `(点, 文件)` 各落一行。

    Q2 那一版钉的是「跨文件不去重」（`file_knowledge_points` 按文件存，两条互不相认）。
    P1 把归属升到笔记本之后，同一本笔记本里归一化同名就是同一概念：合并成一行、
    另一种写法进 `aliases`（施工单 §7.1 的留痕：接受合并，但必须查得到）。

    但**套卡表仍然两行**，一行一份文件，各自带自己那份文件的主证据（章节 / 页码 /
    节号）。只落一行的话，另一份文件的节会被下游 `_prepare_from_units` 的 `missing`
    判成「没提炼过」——那正是 v4 评审修掉的那条方向性错误。
    """
    import re

    user = unique_user("t_q2_crossfile")

    class _NamedChat:
        def __init__(self) -> None:
            self.calls: list[str] = []
            self.quiz_calls = 0

        def text_with_finish_reason(
            self, messages, *, session_id=None, temperature=None, max_tokens=None,
            deadline_at=None, stage=None,
        ):
            prompt = messages[0]["content"]
            self.calls.append(stage or "")
            if stage == "file_knowledge_points":
                hit = re.search(r"MARKER:(\S+)", prompt)
                name = hit.group(1) if hit else "考点"
                return json.dumps(
                    {"knowledge_points": [{"fragment": 1, "point": name}]},
                    ensure_ascii=False,
                ), "stop"
            if stage == "knowledge_points":
                return json.dumps({"knowledge_points": []}), "stop"
            self.quiz_calls += 1
            return _quiz_payload("choice", self.quiz_calls), "stop"

    stub = _NamedChat()
    from modules.quiz import generation as module

    monkeypatch.setattr(module, "get_chat_client", lambda: stub)

    async with make_db() as db:
        try:
            notebook_id = await _notebook(db, user, "Q2 跨文件")
            frontend = await _seed_file(
                db, user_id=user, notebook_id=notebook_id, filename="前端.pdf",
                chunks=[{"content": "MARKER:React 是一个前端框架", "page": 1}],
            )
            agent = await _seed_file(
                db, user_id=user, notebook_id=notebook_id, filename="agent.pdf",
                chunks=[{"content": "MARKER:ReAct 是一种 agent 范式", "page": 7}],
            )
            created = await _create_set(
                db,
                notebook_id=notebook_id,
                user=user,
                file_ids=[frontend, agent],
                count=2,
            )
            from modules.quiz.generation import QuizGenerationService

            await QuizGenerationService(session_factory=db).prepare_quiz_sources(
                set_id=created["id"],
                notebook_id=notebook_id,
                user_id=user,
                file_ids=[frontend, agent],
                count=2,
                deadline_at=time.monotonic() + 60,
            )

            rows = await fetch_all(
                db,
                "SELECT name, aliases FROM notebook_knowledge_points"
                " WHERE notebook_id = :notebook_id",
                {"notebook_id": uuid.UUID(notebook_id)},
            )
            assert len(rows) == 1, rows
            aliases = rows[0]["aliases"]
            names = {rows[0]["name"], *aliases}
            assert names == {"React", "ReAct"}, rows[0]
            assert len(aliases) == 1, "另一种写法进别名，且只记一次"

            evidence = await fetch_all(
                db,
                "SELECT c.file_id::text AS file_id FROM knowledge_point_evidence e"
                "  JOIN chunks c ON c.id = e.chunk_id"
                "  JOIN notebook_knowledge_points p ON p.id = e.point_id"
                " WHERE p.notebook_id = :notebook_id",
                {"notebook_id": uuid.UUID(notebook_id)},
            )
            assert {row["file_id"] for row in evidence} == {frontend, agent}

            points = await _set_points(db, created["id"])
            assert len(points) == 2, points
            assert len({str(row["file_id"]) for row in points}) == 2
            assert {row["page"] for row in points} == {1, 7}
            assert {row["point"] for row in points} == {rows[0]["name"]}
        finally:
            await cleanup_user(db, user)




@requires_db
@pytest.mark.asyncio
async def test_prepare_without_deadline_still_bounds_extraction(monkeypatch):
    """直接调用（不传 deadline_at）时也要有上界：不能变成「无预算」。"""
    user = unique_user("t_q2_budget")
    seen: list[float] = []

    class _Recorder:
        async def ensure_file_points(
            self, file_id, notebook_id, *, deadline_at
        ):  # noqa: ARG002
            seen.append(deadline_at)
            return ("missing", [])

    async with make_db() as db:
        try:
            notebook_id = await _notebook(db, user, "Q2 预算")
            file_id = await _seed_file(
                db, user_id=user, notebook_id=notebook_id, filename="随便.pdf",
                chunks=_pdf_chunks(2),
            )
            created = await _create_set(
                db, notebook_id=notebook_id, user=user, file_ids=[file_id], count=1
            )
            from modules.quiz.generation import QuizGenerationService

            service = QuizGenerationService(session_factory=db)
            monkeypatch.setattr(service, "_file_points", _Recorder())

            started = time.monotonic()
            await service.prepare_quiz_sources(
                set_id=created["id"],
                notebook_id=notebook_id,
                user_id=user,
                file_ids=[file_id],
                count=1,
            )

            assert len(seen) == 1
            assert seen[0] > started, "预算终点必须在未来"
            assert seen[0] <= started + 302, f"没有上界：{seen[0] - started:.0f}s"
        finally:
            await cleanup_user(db, user)




class _SlowChat:

    def __init__(self, delay: float = 0.35) -> None:
        self.delay = delay
        self.inflight = 0
        self.peak = 0
        self.calls = 0
        self._lock = threading.Lock()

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
        with self._lock:
            self.inflight += 1
            self.calls += 1
            self.peak = max(self.peak, self.inflight)
        try:
            time.sleep(self.delay)
            if "BOOM" in prompt:
                raise DeadlineExceeded("注入超时")
            return _points_from_prompt(prompt), "stop"
        finally:
            with self._lock:
                self.inflight -= 1


@requires_db
@pytest.mark.asyncio
async def test_five_files_extract_concurrently_capped_at_three(monkeypatch):
    """4：5 份文件首次提炼 → 同时提炼 ≤ 3（全局信号量）且 > 1（不是串行）；一份超时不牵连。"""
    from modules.quiz.generation import QuizGenerationService

    user = unique_user("t_q2_conc")
    stub = _SlowChat()
    from modules.quiz import generation as module

    monkeypatch.setattr(module, "get_chat_client", lambda: stub)

    async with make_db() as db:
        try:
            notebook_id = await _notebook(db, user, "Q2 并发")
            file_ids = []
            for index in range(5):
                body = "BOOM " if index == 3 else ""
                file_ids.append(
                    await _seed_file(
                        db,
                        user_id=user,
                        notebook_id=notebook_id,
                        filename=f"并发{index}.pdf",
                        chunks=[
                            {
                                "content": f"{body}第{index}份资料：讲的是考点{index}",
                                "page": 1,
                            }
                        ],
                    )
                )
            created = await _create_set(
                db, notebook_id=notebook_id, user=user, file_ids=file_ids, count=2
            )

            await QuizGenerationService(session_factory=db).prepare_quiz_sources(
                set_id=created["id"],
                notebook_id=notebook_id,
                user_id=user,
                file_ids=file_ids,
                count=2,
                deadline_at=time.monotonic() + 60,
            )

            assert file_points_module.EXTRACT_CONCURRENCY == 3
            assert stub.peak <= 3, f"并发超了：peak={stub.peak}"
            assert stub.peak > 1, f"还是串行：peak={stub.peak}"

            states = [await _file_state(db, file_id) for file_id in file_ids]
            failed = [state for state in states if state["status"] == "failed"]
            assert len(failed) == 1, f"应当只有注入超时的那一份失败：{states}"
            ok = [state for state in states if state["status"] == "ok"]
            assert len(ok) == 4, f"其余 4 份应当正常落库：{states}"
        finally:
            await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_one_file_raising_does_not_abort_the_fan_out(monkeypatch):
    """`gather(return_exceptions=True)`：一份文件抛异常，其余清单照样复制进套卡表。"""
    user = unique_user("t_q2_raise")
    from modules.quiz import generation as module

    monkeypatch.setattr(module, "get_chat_client", lambda: _Chat())

    async with make_db() as db:
        try:
            notebook_id = await _notebook(db, user, "Q2 异常隔离")
            good = await _seed_file(
                db, user_id=user, notebook_id=notebook_id, filename="好.pdf",
                chunks=_pdf_chunks(2),
            )
            bad = uuid.uuid4()
            created = await _create_set(
                db, notebook_id=notebook_id, user=user, file_ids=[str(bad), good], count=2
            )

            from modules.quiz.generation import QuizGenerationService

            await QuizGenerationService(session_factory=db).prepare_quiz_sources(
                set_id=created["id"],
                notebook_id=notebook_id,
                user_id=user,
                file_ids=[str(bad), good],
                count=2,
                deadline_at=time.monotonic() + 60,
            )

            points = await _set_points(db, created["id"])
            assert points
            assert {str(row["file_id"]) for row in points} == {good}
        finally:
            await cleanup_user(db, user)
