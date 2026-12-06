"""P2 c2 验收：切题（多模态）+ 逐页落库 + 字段级合并 + 降级（`spec-p2-exam-bank.md` §4/§9）。

一条用例钉一条验收项：

======  ==========================================================================
#1      切题落库：从 fixture PNG 切出题，题数 > 0、stem 不含大题标题、answer 非空
#2      纯答案页：page_role='answers'、questions 空；整卷全空 → by_page
#3      答案跨页同号：两半合一条，answer 含两半，page_from/page_to 取 min/max
#4      续跑：第 2 页失败 → 重跑只补第 2 页，且最终题库里有第 1、3 页的题
#5      一页最终坏 → 整卷 by_page（不是半成品进题库）
#6      重切幂等 + 令牌清空：题集合不变、不撞 UNIQUE、exam_classifications 被清
#7      视觉不可用：全部按页，上传与出题都不报错
#18     后台任务异常落日志（done 回调里 task.exception()）
#20     懒切限量：6 份未切卷只切 2 份，不超 300s
======  ==========================================================================

模型一律打桩（`ScriptedVision` 返回 canned 输出），像素是真的（真卷页 100dpi PNG）。
"""

from __future__ import annotations

from pathlib import Path

import asyncio
import json
import time
import uuid

import pytest
import structlog
from sqlalchemy import text

from exam_test_utils import (
    CANNED_PAGE_1,
    ScriptedVision,
    StubRenderer,
    install_vision,
    questions_only,
    seed_exam_file,
    vision_settings,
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

# 一份真实的小 PDF（1 页），上传用例拿它走真解析链路
BACKEND_FIXTURES = Path(__file__).resolve().parent / "fixtures"


async def _notebook(db, user: str, title: str = "P2 切题") -> str:
    from modules.notebook.service import NotebookService

    return (
        await NotebookService(session_factory=db).create(user_id=user, title=title)
    )["notebook_id"]


def _service(db, pages: int):
    """一份切题服务：渲图换成 fixture PNG，模型换成脚本替身。"""
    from modules.exam.split import ExamSplitService

    return ExamSplitService(session_factory=db, renderer=StubRenderer(pages))


async def _layout(db, file_id: str):
    return await fetch_scalar(
        db, "SELECT exam_layout FROM files WHERE id = :id", {"id": uuid.UUID(file_id)}
    )


async def _questions(db, file_id: str):
    return await fetch_all(
        db,
        """
        SELECT number, sub_number, label, stem, answer, page_from, page_to
          FROM exam_questions WHERE file_id = :id
         ORDER BY number, sub_number
        """,
        {"id": uuid.UUID(file_id)},
    )


async def _pages(db, file_id: str):
    return await fetch_all(
        db,
        """
        SELECT page_number, status, page_role, questions, retry_count, error_message
          FROM exam_page_extractions WHERE file_id = :id ORDER BY page_number
        """,
        {"id": uuid.UUID(file_id)},
    )


def _stored(page) -> list:
    """库里的 `questions` 是 jsonb，裸 SQL 读回来是字符串（测试里要自己解）。"""
    value = page["questions"]
    if isinstance(value, list):
        return value
    return json.loads(value) if value else []


# ==========================================================================
# #1 切题落库
# ==========================================================================


@requires_db
@pytest.mark.asyncio
async def test_page_one_is_cut_and_stored(monkeypatch):
    """#1：真卷页的 canned 输出 → 3 道题落库，题干不含大题标题，答案非空。"""
    user = unique_user("t_p2_cut1")
    async with make_db() as db:
        try:
            vision_settings(monkeypatch)
            install_vision(monkeypatch, ScriptedVision({1: CANNED_PAGE_1}))
            notebook_id = await _notebook(db, user)
            file_id = await seed_exam_file(
                db, user_id=user, notebook_id=notebook_id, pages=1
            )

            layout = await _service(db, 1).ensure_split(file_id=file_id)

            assert layout == "by_question"
            assert await _layout(db, file_id) == "by_question"

            rows = await _questions(db, file_id)
            assert len(rows) == 3, [dict(row) for row in rows]
            stems = [row["stem"] for row in rows]
            assert not any("如下右线性文法" in stem for stem in stems), (
                "题干里混进了大题标题"
            )
            assert all(row["answer"] for row in rows), "答案段没读出来"
            assert [row["sub_number"] for row in rows] == [1, 2, 3]
            assert {row["number"] for row in rows} == {1}
            assert rows[0]["label"] == "一、"
            assert rows[0]["page_from"] == 1 and rows[0]["page_to"] == 1

            pages = await _pages(db, file_id)
            assert len(pages) == 1
            assert pages[0]["status"] == "ok"
            assert pages[0]["page_role"] == "mixed"
            # 逐页结果必须落库：只有状态没有结果的话「续跑」是假的
            assert len(_stored(pages[0])) == 3
        finally:
            await cleanup_user(db, user)


# ==========================================================================
# #2 纯答案页
# ==========================================================================


@requires_db
@pytest.mark.asyncio
async def test_answer_only_page_keeps_role_and_degrades_whole_file(monkeypatch):
    """#2：纯答案页 → `page_role='answers'`、questions 空；整卷全空 → by_page。"""
    user = unique_user("t_p2_cut2")
    async with make_db() as db:
        try:
            vision_settings(monkeypatch)
            install_vision(monkeypatch, ScriptedVision())
            notebook_id = await _notebook(db, user)
            file_id = await seed_exam_file(
                db, user_id=user, notebook_id=notebook_id, pages=2
            )

            layout = await _service(db, 2).ensure_split(file_id=file_id)

            assert layout == "by_page"
            pages = await _pages(db, file_id)
            assert [page["page_role"] for page in pages] == ["answers", "answers"]
            assert [page["status"] for page in pages] == ["empty", "empty"]
            assert all(_stored(page) == [] for page in pages)
            assert await _questions(db, file_id) == []
        finally:
            await cleanup_user(db, user)


# ==========================================================================
# #3 答案跨页同号（字段级合并）
# ==========================================================================


@requires_db
@pytest.mark.asyncio
async def test_cross_page_answer_keeps_both_halves(monkeypatch):
    """#3：`(2) 20 分` 在 p3、`(2) 10 分。` 在 p4 → 一条题，answer 含两半。

    这是探针唯一实测到的跨页形状，也是 v7「保留页序靠前」会静默丢数据的那个例子。
    """
    user = unique_user("t_p2_cut3")
    async with make_db() as db:
        try:
            vision_settings(monkeypatch)
            install_vision(
                monkeypatch,
                ScriptedVision(
                    {
                        1: questions_only(1),
                        2: questions_only(2),
                        3: {
                            "page_role": "mixed",
                            "questions": [
                                {
                                    "number": 3,
                                    "sub": 2,
                                    "stem": "把该文法改写成 LL(1) 文法。",
                                    "answer": "20 分",
                                    "cross_page": True,
                                }
                            ],
                        },
                        4: {
                            "page_role": "answers",
                            "questions": [
                                {
                                    "number": 3,
                                    "sub": 2,
                                    "stem": "",
                                    "answer": "10 分。",
                                    "cross_page": True,
                                }
                            ],
                        },
                    }
                ),
            )
            notebook_id = await _notebook(db, user)
            file_id = await seed_exam_file(
                db, user_id=user, notebook_id=notebook_id, pages=4
            )

            layout = await _service(db, 4).ensure_split(file_id=file_id)

            assert layout == "by_question"
            rows = await _questions(db, file_id)
            third = [row for row in rows if row["number"] == 3]
            assert len(third) == 1, f"同号被切成两条：{third}"
            answer = third[0]["answer"]
            assert "20 分" in answer and "10 分。" in answer, f"答案被丢了一半：{answer}"
            assert third[0]["stem"] == "把该文法改写成 LL(1) 文法。"
            assert (third[0]["page_from"], third[0]["page_to"]) == (3, 4)
        finally:
            await cleanup_user(db, user)


# ==========================================================================
# #4 续跑（真落库）
# ==========================================================================


@requires_db
@pytest.mark.asyncio
async def test_rerun_only_fills_the_failed_page(monkeypatch):
    """#4：第 2 页失败过 → 重跑只补第 2 页，**且最终题库里有第 1、3 页的题**。

    后半句是关键：只数调用次数会漏掉「已完成页的结果没落库」，而那正是 v7 会静默半卷
    的地方。
    """
    user = unique_user("t_p2_cut4")
    async with make_db() as db:
        try:
            vision_settings(monkeypatch)
            broken = ScriptedVision(
                {1: questions_only(1), 2: RuntimeError("429 限流"), 3: questions_only(3)}
            )
            install_vision(monkeypatch, broken)
            notebook_id = await _notebook(db, user)
            file_id = await seed_exam_file(
                db, user_id=user, notebook_id=notebook_id, pages=3
            )

            first = await _service(db, 3).ensure_split(file_id=file_id)

            assert first is None, "还有能重试的页时不该落结论"
            assert await _layout(db, file_id) is None
            assert await _questions(db, file_id) == []
            pages = await _pages(db, file_id)
            assert {page["page_number"]: page["status"] for page in pages} == {
                1: "ok",
                2: "failed",
                3: "ok",
            }
            # 已完成页的结果在库里（不是只在内存里）
            stored = {page["page_number"]: _stored(page) for page in pages}
            assert len(stored[1]) == 2 and len(stored[3]) == 2

            # 第二次：只补第 2 页
            fixed = ScriptedVision(
                {1: questions_only(1), 2: questions_only(2), 3: RuntimeError("不该再切")}
            )
            install_vision(monkeypatch, fixed)
            second = await _service(db, 3).ensure_split(file_id=file_id)

            assert second == "by_question"
            assert fixed.calls_of(1) == 0 and fixed.calls_of(3) == 0, (
                f"已完成的页被重切了：{fixed.pages}"
            )
            assert fixed.calls_of(2) == 1

            stems = [row["stem"] for row in await _questions(db, file_id)]
            assert any("第 1 题" in stem for stem in stems), stems
            assert any("第 2 题" in stem for stem in stems), stems
            assert any("第 3 题" in stem for stem in stems), stems
        finally:
            await cleanup_user(db, user)


# ==========================================================================
# #5 一页最终坏 → 整卷降级
# ==========================================================================


@requires_db
@pytest.mark.asyncio
async def test_one_dead_page_degrades_the_whole_file(monkeypatch):
    """#5：4 页里第 2 页最终失败（retry_count>=2）→ `by_page`，题不进库。"""
    user = unique_user("t_p2_cut5")
    async with make_db() as db:
        try:
            vision_settings(monkeypatch)
            install_vision(
                monkeypatch,
                ScriptedVision(
                    {
                        1: questions_only(1),
                        2: RuntimeError("网关 500"),
                        3: questions_only(3),
                        4: questions_only(4),
                    }
                ),
            )
            notebook_id = await _notebook(db, user)
            file_id = await seed_exam_file(
                db, user_id=user, notebook_id=notebook_id, pages=4
            )
            service = _service(db, 4)

            await service.ensure_split(file_id=file_id)
            layout = await service.ensure_split(file_id=file_id)

            assert layout == "by_page"
            assert await _layout(db, file_id) == "by_page"
            assert await _questions(db, file_id) == [], "半成品进题库了"
            page2 = [page for page in await _pages(db, file_id) if page["page_number"] == 2]
            assert page2[0]["retry_count"] >= 2
        finally:
            await cleanup_user(db, user)


# ==========================================================================
# #6 重切幂等 + 令牌清空
# ==========================================================================


@requires_db
@pytest.mark.asyncio
async def test_resplit_is_idempotent_and_clears_the_token(monkeypatch):
    """#6：同一卷切两次：题集合不变、不撞 UNIQUE、`exam_classifications` 被清。"""
    user = unique_user("t_p2_cut6")
    async with make_db() as db:
        try:
            vision_settings(monkeypatch)
            install_vision(
                monkeypatch,
                ScriptedVision({1: questions_only(1), 2: questions_only(2)}),
            )
            notebook_id = await _notebook(db, user)
            file_id = await seed_exam_file(
                db, user_id=user, notebook_id=notebook_id, pages=2
            )
            service = _service(db, 2)

            await service.ensure_split(file_id=file_id)
            first = {(row["number"], row["sub_number"]): row["stem"] for row in await _questions(db, file_id)}

            # 造一条令牌（真实来路是分类；这里直接写，只为断言「重切会清掉它」）
            async with db() as session:
                await session.execute(
                    text(
                        """
                        INSERT INTO exam_classifications
                            (notebook_id, file_id, points_fingerprint,
                             questions_fingerprint, classified_at,
                             classified_count, unclassified_count)
                        VALUES (:notebook_id, :file_id, 'p', 'q',
                                now() AT TIME ZONE 'UTC', 4, 0)
                        """
                    ),
                    {
                        "notebook_id": uuid.UUID(notebook_id),
                        "file_id": uuid.UUID(file_id),
                    },
                )
                await session.commit()

            # 第二次切题前把逐页状态清成「还没切」，逼它真的重切一遍
            async with db() as session:
                await session.execute(
                    text("DELETE FROM exam_page_extractions WHERE file_id = :id"),
                    {"id": uuid.UUID(file_id)},
                )
                await session.commit()

            layout = await service.ensure_split(file_id=file_id)

            assert layout == "by_question"
            second = {
                (row["number"], row["sub_number"]): row["stem"]
                for row in await _questions(db, file_id)
            }
            assert second == first, "重切后题集合变了（或撞了 UNIQUE）"
            assert (
                await fetch_scalar(
                    db,
                    "SELECT count(*) FROM exam_classifications WHERE file_id = :id",
                    {"id": uuid.UUID(file_id)},
                )
                == 0
            ), "重切没清令牌：这份卷的题库会被静默打死"
        finally:
            await cleanup_user(db, user)


# ==========================================================================
# #7 视觉不可用
# ==========================================================================


@requires_db
@pytest.mark.asyncio
async def test_no_vision_model_means_no_split_and_no_error(monkeypatch):
    """#7：`chat_vision_model` 为空 → 什么都不切、不报错、layout 保持 NULL。

    保持 NULL 而不是写 `by_page`：视觉不可用是**部署级**状态，不是这份卷的属性。写成
    by_page 会让「配好模型之后再也不重试」变成永久事实。
    """
    import types

    from modules.exam import split as exam_split_service
    from modules.exam import vision as exam_vision

    user = unique_user("t_p2_cut7")
    async with make_db() as db:
        try:
            monkeypatch.setattr(
                exam_vision,
                "get_settings",
                lambda: types.SimpleNamespace(chat_vision_model=""),
            )
            exam_vision.reset_probe()
            notebook_id = await _notebook(db, user)
            file_id = await seed_exam_file(
                db, user_id=user, notebook_id=notebook_id, pages=2
            )
            client = ScriptedVision({1: CANNED_PAGE_1})
            install_vision(monkeypatch, client)

            layout = await _service(db, 2).ensure_split(file_id=file_id)

            assert layout is None
            assert await _layout(db, file_id) is None
            assert await _pages(db, file_id) == []
            assert client.pages == [], "视觉不可用却调了模型"

            # 上传那条路：连任务都不建（不排一个必然什么都不写的后台任务）
            assert exam_split_service.schedule_split(file_id) is None
        finally:
            exam_vision.reset_probe()
            await cleanup_user(db, user)


# ==========================================================================
# #18 后台任务异常落日志
# ==========================================================================


@requires_db
@pytest.mark.asyncio
async def test_background_task_logs_its_exception(monkeypatch):
    """#18：后台切题抛异常 → 日志里有 `exam_split_crashed`（带 exc_info）。"""
    from modules.exam import split as exam_split_service

    user = unique_user("t_p2_cut18")
    async with make_db() as db:
        try:
            vision_settings(monkeypatch)

            async def _boom(self, *, file_id, deadline_at=None):
                raise RuntimeError("切题炸了")

            monkeypatch.setattr(exam_split_service.ExamSplitService, "ensure_split", _boom)
            notebook_id = await _notebook(db, user)
            file_id = await seed_exam_file(
                db, user_id=user, notebook_id=notebook_id, pages=1
            )

            with structlog.testing.capture_logs() as logs:
                task = exam_split_service.schedule_split(
                    file_id, session_factory=db
                )
                assert task is not None
                # 后台任务没人 await：异常只有回调里取一次才会被记下来
                await task

            names = [entry["event"] for entry in logs]
            assert "exam_split_crashed" in names, names
            # 异常在协程里落地一次（带栈），所以任务本身没有再抛出；强引用已被摘掉
            assert task.exception() is None
            assert task not in exam_split_service._BACKGROUND_TASKS
        finally:
            await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_done_callback_retrieves_an_escaped_exception(monkeypatch):
    """#18 的后半：连协程那层都炸了（不在 try 里）时，done 回调取 `task.exception()`。

    不取的话后台任务只剩 asyncio 的 "Task exception was never retrieved"，排障要的那条
    日志一个字都没有（AGENTS.md 契约 6）。
    """
    from modules.exam import split as exam_split_service

    async def _uncaught() -> None:
        raise RuntimeError("连壳都炸了")

    with structlog.testing.capture_logs() as logs:
        task = asyncio.create_task(_uncaught())
        exam_split_service._BACKGROUND_TASKS.add(task)
        task.add_done_callback(exam_split_service._log_task_result)
        with pytest.raises(RuntimeError):
            await task

    names = [entry["event"] for entry in logs]
    assert "exam_split_crashed" in names, names
    assert task not in exam_split_service._BACKGROUND_TASKS


# ==========================================================================
# #20 懒切限量
# ==========================================================================


@requires_db
@pytest.mark.asyncio
async def test_lazy_split_caps_at_two_files(monkeypatch):
    """#20：一次出题遇到 6 份未切的卷 → 只切 2 份，其余留给下次，不超 300s。"""
    from modules.exam.split import LAZY_FILES_PER_RUN

    user = unique_user("t_p2_cut20")
    async with make_db() as db:
        try:
            vision_settings(monkeypatch)
            client = ScriptedVision({1: questions_only(1), 2: questions_only(2)})
            install_vision(monkeypatch, client)
            notebook_id = await _notebook(db, user)
            file_ids = [
                await seed_exam_file(
                    db,
                    user_id=user,
                    notebook_id=notebook_id,
                    filename=f"卷{i}.pdf",
                    pages=2,
                )
                for i in range(6)
            ]
            service = _service(db, 2)

            started = time.monotonic()
            layouts = await service.ensure_split_for_quiz(
                file_ids=file_ids, deadline_at=time.monotonic() + 300
            )
            elapsed = time.monotonic() - started

            assert elapsed < 300
            assert len(layouts) == LAZY_FILES_PER_RUN == 2
            cut = [
                file_id
                for file_id in file_ids
                if await _layout(db, file_id) is not None
            ]
            assert len(cut) == 2, f"懒切没有限量：切了 {len(cut)} 份"
            assert set(layouts) == set(cut)
            # 4 份没切的保持 NULL，下一次出题继续
            assert len(file_ids) - len(cut) == 4
        finally:
            await cleanup_user(db, user)


# ==========================================================================
# 上传后台切：什么时候排期，什么时候不排
# ==========================================================================


@requires_db
@pytest.mark.asyncio
async def test_upload_schedules_split_only_for_new_exam_files(monkeypatch, tmp_path):
    """上传成功后后台切：只在「新入盘的试卷」上排期。

    三条边界各有理由（§4.1）：

    - 课件不排：它不是试卷
    - 内容寻址命中（第二次上传同一份）不排：不落盘、不解析，也就不会重切；存量卷
      还没切由出题兜底负责
    """
    from notebook_test_utils import make_services
    from modules.files import service as module

    user = unique_user("t_p2_uploadsched")
    calls: list[str] = []

    def _record(file_id, **_kwargs):
        calls.append(file_id)

    monkeypatch.setattr(module, "schedule_exam_split", _record)
    pdf = (BACKEND_FIXTURES / "os-ch4-deadlock.pdf").read_bytes()

    async with make_db() as db:
        try:
            async with make_services(monkeypatch, db, tmp_path) as (
                notebooks,
                files,
                _stub,
            ):
                notebook_id = (
                    await notebooks.create(user_id=user, title="P2 上传")
                )["notebook_id"]

                await files.upload(
                    notebook_id=notebook_id,
                    user_id=user,
                    filename="期中卷.pdf",
                    content=pdf,
                    category="exam",
                )
                assert len(calls) == 1, "新的试卷没有排后台切题"

                await files.upload(
                    notebook_id=notebook_id,
                    user_id=user,
                    filename="期中卷.pdf",
                    content=pdf,
                    category="exam",
                )
                assert len(calls) == 1, "内容寻址命中的第二次上传不该重排"

                await files.upload(
                    notebook_id=notebook_id,
                    user_id=user,
                    filename="课件.pdf",
                    content=pdf,
                    category="material",
                )
                assert len(calls) == 1, "课件不该排切题"
        finally:
            await cleanup_user(db, user)


# ==========================================================================
# 合并/归一的纯函数面
# ==========================================================================


def test_merge_is_field_level_and_drops_orphan_answers():
    """合并三件事：answer 拼接、page 区间取 min/max、孤儿答案丢弃（不造空壳题）。"""
    from modules.exam.split import merge_pages

    merged = merge_pages(
        [
            {
                "page_number": 1,
                "questions": [
                    {"number": 1, "sub": 0, "stem": "整道大题", "answer": None},
                ],
            },
            {
                "page_number": 2,
                "questions": [
                    {"number": 1, "sub": 0, "stem": "", "answer": "答案前半"},
                    {"number": 2, "sub": 1, "stem": "", "answer": "孤儿答案"},
                ],
            },
            {
                "page_number": 3,
                "questions": [
                    {"number": 1, "sub": 0, "stem": "", "answer": "答案后半"},
                ],
            },
        ]
    )

    assert [row["sub_number"] for row in merged] == [0], "孤儿答案造出了空壳题"
    assert merged[0]["stem"] == "整道大题"
    assert merged[0]["answer"] == "答案前半\n答案后半"
    assert (merged[0]["page_from"], merged[0]["page_to"]) == (1, 3)


def test_normalize_carries_number_across_pages():
    """规则 2 的服务端兜底：模型没给 number 时沿用上一页最后的 `(number, sub)`。"""
    from modules.exam.split import normalize_questions

    pieces = normalize_questions(
        {"questions": [{"stem": "接着上一页", "answer": None}]},
        page_number=4,
        previous=(3, 2),
    )
    assert len(pieces) == 1
    assert (pieces[0]["number"], pieces[0]["sub"]) == (3, 2)


def test_parse_payload_handles_none_and_fences():
    """正文可能是 None（思考烧光预算），不能直接 `.strip()`；```json 围栏要能剥。"""
    from modules.exam.split import _parse_payload

    with pytest.raises(ValueError, match="空正文"):
        _parse_payload(None)
    with pytest.raises(ValueError, match="空正文"):
        _parse_payload("   ")

    assert _parse_payload('```json\n{"page_role":"questions"}\n```') == {
        "page_role": "questions"
    }
