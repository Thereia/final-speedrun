"""文件级知识点这一层（`services/file_points_service.py`）的行为。

分两组：

- **纯函数**（分批 / 归一化 / 跨批合并）：不连库、不连模型。这一组钉的是几条
  「改一行就静默变坏」的规则——上限按批不按单元、切点落在节边界、跨节同名只留
  第一次出现。
- **替身模型 + 真库**：`ensure_file_points` 的状态机（ok / empty / failed /
  gave_up / no_text_layer）与落库幂等。模型全部在进程里替掉，一条网络请求都不发。

编号与施工单 §6 对应：这里覆盖 3（幂等）、6（扫描件）、7（兜底 gave_up）、
7b（有文字但 0 点）、7c（ok 但 0 行的残留）。
"""

from __future__ import annotations

import json
import uuid

import pytest
from sqlalchemy import text

from exceptions import DeadlineExceeded
from notebook_test_utils import cleanup_user, fetch_all, make_db, requires_db, unique_user
from services import file_points_service as module
from services.file_points_service import (
    MAX_BATCHES,
    MAX_RETRIES,
    POINTS_PER_BATCH,
    POINTS_PER_FILE,
    BatchPlan,
    FilePointsService,
)


# 不设模块级 pytestmark：这一文件里既有纯函数用例（`unit`），也有要真库的状态机
# 用例（`@requires_db` → `integration`）。模块级标一个会在另一组上多打一个假标签。


# ==========================================================================
# 造数：块与变量向量
# ==========================================================================

DIM = 2048


def _one_hot(index: int) -> str:
    vector = [0.0] * DIM
    vector[index % DIM] = 1.0
    return "[" + ",".join(repr(value) for value in vector) + "]"


def _chunk(index: int, *, content: str | None = None, page=None, section=None,
           heading=None, file_id: str = "00000000-0000-0000-0000-000000000001") -> dict:
    """一条 `chunks` 行在服务里的形状（键名与 `_load_chunks` 的 SELECT 一致）。"""
    return {
        "id": uuid.uuid4(),
        "file_id": file_id,
        "chunk_index": index,
        "content": content if content is not None else f"第{index}块：讲的是考点{index}",
        "page_number": page,
        "section_idx": section,
        "heading_path": heading,
        "doc_title": "讲义.docx",
    }


# ==========================================================================
# 1. 分批：切点、上限、截断
# ==========================================================================


@pytest.mark.unit
def test_batches_merge_adjacent_sections_up_to_char_budget():
    """有节时按节分组、相邻节合并到约 4000 字，**切点落在节边界**。

    这批的判据是「一批里不会出现两节的半节」：每节 1500 字，4000 字预算下
    一批 = 2 节（3000 字），第 3 节单独起一批。
    """
    chunks = []
    for section in range(5):
        for offset in range(3):
            chunks.append(
                _chunk(
                    section * 3 + offset,
                    content="字" * 500,
                    section=section,
                    heading=f"第{section}节",
                )
            )

    plan = module._plan_batches(chunks)

    assert isinstance(plan, BatchPlan)
    assert [len(batch) for _, batch in plan.batches] == [6, 6, 3]
    # 每批里的节号必须连续且不重复：切点落在节边界
    for _, batch in plan.batches:
        sections = [chunk["section_idx"] for chunk in batch]
        assert sections == sorted(sections)
        assert len(set(sections)) in (1, 2)
    assert plan.truncated is False


@pytest.mark.unit
def test_batches_without_sections_accumulate_by_chunk_order():
    """无节（当前 PDF）按块序累计到约 4000 字，切点落在块边界。"""
    chunks = [_chunk(index, content="字" * 1000) for index in range(6)]

    plan = module._plan_batches(chunks)

    assert [len(batch) for _, batch in plan.batches] == [4, 2]
    # 批内块序 = 文档序，且批与批首尾相接（没有块被跳过或重复）
    flat = [chunk["chunk_index"] for _, batch in plan.batches for chunk in batch]
    assert flat == list(range(6))


@pytest.mark.unit
def test_batches_truncate_at_ten_and_say_so():
    """超过 10 批截断，并置 `truncated=True`（前端要如实显示「仅前 10 批」）。"""
    # 48 块 × 1000 字、预算 4000 → 12 批：刚好越过上限 2 批
    chunks = [_chunk(index, content="字" * 1000) for index in range(48)]

    plan = module._plan_batches(chunks)

    assert plan.total == MAX_BATCHES
    assert plan.truncated is True
    # 截断的是**后面的**批：前 10 批仍然是文档开头那些块
    assert plan.batches[0][1][0]["chunk_index"] == 0


@pytest.mark.unit
def test_batches_keep_a_single_oversized_section_whole():
    """一节本身超预算也单独成批：宁可一批超预算，也不要把一节劈开。"""
    chunks = [_chunk(index, content="字" * 3000, section=0) for index in range(2)]

    plan = module._plan_batches(chunks)

    assert plan.total == 1
    assert len(plan.batches[0][1]) == 2


@pytest.mark.unit
def test_empty_file_plans_zero_batches():
    assert module._plan_batches([]).batches == []
    assert module._plan_batches([]).truncated is False


# ==========================================================================
# 2. 归一化：上限按批算（这条是评审定死的那一条）
# ==========================================================================


def _payload(*points: tuple[int, str], chapter: str | None = None) -> dict:
    return {
        "knowledge_points": [
            {"fragment": fragment, "point": point, **({"chapter": chapter} if chapter else {})}
            for fragment, point in points
        ]
    }


@pytest.mark.unit
def test_normalize_caps_per_batch_not_per_unit():
    """14 个点、都在同一页 → 留 6 个，不是 2 个。

    这就是不能直接调 `_normalize_points` 的那条：它的 `POINTS_PER_EXCERPT = 2`
    按单元（节 / 页）封顶，而文件级的一批跨多页、甚至没有页码，套用它会把整批
    压到 2 个点。
    """
    from services.quiz_generation_service import _normalize_points

    chunks = [_chunk(index, page=7) for index in range(7)]
    payload = _payload(*[(index + 1, f"考点{index}") for index in range(7)])

    points = module._normalize_file_points(payload, chunks)

    assert len(points) == POINTS_PER_BATCH
    assert [point["point"] for point in points] == [f"考点{index}" for index in range(6)]
    # 同样这 7 个点交给按单元封顶的老函数，只会留 2 个——差距正是这条规则的理由
    assert len(_normalize_points(payload, chunks)) == 2


@pytest.mark.unit
def test_normalize_prefers_heading_path_for_chapter():
    """`chapter` 优先取块的 `heading_path`，拿不到才用模型给的。"""
    chunks = [
        _chunk(0, section=3, heading="第3章 词法分析 > 3.1 正则"),
        _chunk(1, section=3, heading=None),
    ]

    with_heading, without_heading = module._normalize_file_points(
        _payload((1, "正则表达式"), (2, "DFA"), chapter="模型给的章节"), chunks
    )

    assert with_heading["chapter"] == "第3章 词法分析 > 3.1 正则"
    assert without_heading["chapter"] == "模型给的章节"


@pytest.mark.unit
def test_normalize_drops_invented_fragment_numbers():
    """模型编出来的片段编号（超范围）丢掉，不猜它想指哪一块。"""
    chunks = [_chunk(0, page=2)]

    points = module._normalize_file_points(_payload((1, "真考点"), (9, "编出来的")), chunks)

    assert [point["point"] for point in points] == ["真考点"]


@pytest.mark.unit
def test_normalize_dedupes_by_point_key_and_keeps_original_wording():
    """同批里「LL(1) 判定条件」与「ll1 判定条件」是同一个点：只留一条，写法留原始的。"""
    chunks = [_chunk(0, page=1), _chunk(1, page=2)]

    points = module._normalize_file_points(
        _payload((1, "LL(1) 判定条件"), (2, "ll1 判定条件")), chunks
    )

    assert len(points) == 1
    assert points[0]["point"] == "LL(1) 判定条件"
    # 保留的是**第一次出现**的那条，连它的页码一起
    assert points[0]["page"] == 1


@pytest.mark.unit
def test_point_key_normalizes_width_case_and_punctuation():
    assert module._point_key("LL(1) 判定条件") == module._point_key("ll1判定条件")
    assert module._point_key("ＬＬ（１）判定条件") == module._point_key("LL(1) 判定条件")
    assert module._point_key("  死锁 的 四个必要条件 ") == "死锁的四个必要条件"


# ==========================================================================
# 3. 跨批合并：同名只留第一次出现
# ==========================================================================


@pytest.mark.unit
def test_merge_across_batches_keeps_first_occurrence():
    """同一概念在两节出现：只留第一次那条（含它的 section_idx / page）。"""
    rows = [
        {"point_key": "死锁", "point": "死锁", "section_idx": 1, "page": None},
        {"point_key": "活锁", "point": "活锁", "section_idx": 1, "page": None},
        {"point_key": "死锁", "point": "死锁", "section_idx": 4, "page": None},
    ]

    kept, merged = module._merge_across_batches(rows)

    assert [row["point"] for row in kept] == ["死锁", "活锁"]
    assert kept[0]["section_idx"] == 1
    assert merged == 1


# ==========================================================================
# 替身模型
# ==========================================================================


class _Chat:
    """脚本化问答客户端：按调用次序回剧本，并记下每次的 prompt 与 deadline。

    剧本每一项可以是三种之一：一段固定 JSON、一个 `prompt -> JSON` 的**可调用**、
    或一个要抛出的异常。可调用那一种是为「按 prompt 里的片段数造点」准备的——
    固定字符串写不出来（片段数取决于这一批有几块）。
    """

    def __init__(self, script) -> None:
        self.calls: list[dict] = []
        self._script = list(script)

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
        step = self._script[min(len(self.calls) - 1, len(self._script) - 1)]
        if isinstance(step, BaseException):
            raise step
        if callable(step):
            return step(prompt), "stop"
        return step, "stop"

    def prompts(self) -> list[str]:
        return [call["prompt"] for call in self.calls]


def _points_payload(prompt: str, per_fragment: int = 2) -> str:
    """按 prompt 里的片段数回点：每片段 `per_fragment` 个（默认正好撞上批上限）。"""
    fragments = prompt.count("[片段 ")
    points = [
        {"fragment": fragment, "point": f"考点{fragment}-{slot}"}
        for fragment in range(1, fragments + 1)
        for slot in range(1, per_fragment + 1)
    ]
    return json.dumps({"knowledge_points": points}, ensure_ascii=False)


@pytest.fixture
def chat(monkeypatch):
    """把出题服务的问答客户端换成替身（`file_points_service` 复用同一条出口）。"""

    def _install(script) -> _Chat:
        from services import quiz_generation_service as quiz_module

        stub = _Chat(script)
        monkeypatch.setattr(quiz_module, "get_chat_client", lambda: stub)
        return stub

    return _install


async def _seed_file(db, *, user_id: str, chunks=(), filename: str = "讲义.docx") -> str:
    """建一条 files + 若干 chunks，返回 file_id（不挂笔记本：知识点不靠它）。"""
    file_id = uuid.uuid4()
    async with db() as session:
        await session.execute(
            text(
                """
                INSERT INTO files
                    (id, user_id, sha256, original_filename, doc_type, category,
                     file_path, size, created_at)
                VALUES (:id, :user_id, :sha256, :filename, 'docx', 'material',
                        '/tmp/q2-file-points.docx', 1, now() AT TIME ZONE 'UTC')
                """
            ),
            {
                "id": file_id,
                "user_id": user_id,
                "sha256": uuid.uuid4().hex + uuid.uuid4().hex,
                "filename": filename,
            },
        )
        for index, chunk in enumerate(chunks):
            await session.execute(
                text(
                    """
                    INSERT INTO chunks
                        (id, file_id, chunk_index, content, embedding, page_number,
                         section_idx, heading_path, created_at)
                    VALUES (:id, :file_id, :chunk_index, :content,
                            CAST(:embedding AS vector), :page, :section, :heading,
                            now() AT TIME ZONE 'UTC')
                    """
                ),
                {
                    "id": uuid.uuid4(),
                    "file_id": file_id,
                    "chunk_index": index,
                    "content": chunk["content"],
                    "embedding": _one_hot(index),
                    "page": chunk.get("page"),
                    "section": chunk.get("section"),
                    "heading": chunk.get("heading"),
                },
            )
        await session.commit()
    return str(file_id)


async def _state(db, file_id: str):
    rows = await fetch_all(
        db,
        "SELECT status, retry_count, batch_total, batch_done, truncated, error_message"
        " FROM file_knowledge_extractions WHERE file_id = :id",
        {"id": uuid.UUID(file_id)},
    )
    return rows[0] if rows else None


async def _points(db, file_id: str):
    return await fetch_all(
        db,
        "SELECT point, chapter, page, section_idx, order_index"
        " FROM file_knowledge_points WHERE file_id = :id ORDER BY order_index",
        {"id": uuid.UUID(file_id)},
    )


# ==========================================================================
# 4. 状态机（真库 + 替身模型）
# ==========================================================================


@requires_db
@pytest.mark.asyncio
async def test_extract_writes_ok_and_full_file_order(db, chat):
    """提炼成功：`status='ok'`，条目按文档序，第二次调用不再问模型。"""
    user = unique_user("t_q2_fp")
    stub = chat([_points_payload])
    try:
        file_id = await _seed_file(
            db,
            user_id=user,
            chunks=[
                {"content": "第1块：词法分析要构造正则", "page": 3},
                {"content": "第2块：语法分析要构造预测表", "page": 9},
                {"content": "第3块：语义分析查符号表", "page": 21},
            ],
        )
        service = FilePointsService(session_factory=db)

        points = await service.ensure_file_points(
            file_id, deadline_at=__import__("time").monotonic() + 60
        )

        assert points is not None
        assert len(points) >= 6
        state = await _state(db, file_id)
        assert state["status"] == "ok"
        assert state["truncated"] is False
        assert state["batch_total"] == 1
        assert state["batch_done"] == 1

        rows = await _points(db, file_id)
        assert [row["order_index"] for row in rows] == list(range(len(rows)))
        # 页码覆盖：三块在不同页，清单里就该出现三页（不是只有第一页）
        assert {row["page"] for row in rows} == {3, 9, 21}

        calls_before = len(stub.calls)
        again = await service.ensure_file_points(
            file_id, deadline_at=__import__("time").monotonic() + 60
        )
        assert again == points
        assert len(stub.calls) == calls_before, "缓存命中时不许再问模型"

        # 第二个服务实例（另一套题的请求）同样 0 次调用
        other = FilePointsService(session_factory=db)
        assert await other.ensure_file_points(
            file_id, deadline_at=__import__("time").monotonic() + 60
        ) == points
        assert len(stub.calls) == calls_before
    finally:
        await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_cross_section_duplicates_keep_first_and_are_logged(db, chat):
    """跨节同名只保留第一次出现：第二批重复的那条被丢弃，条目里只有一份。"""
    user = unique_user("t_q2_fp")
    # 两份剧本：第一批给「死锁」，第二批再给「死锁」（同名，不同节）
    stub = chat(
        [
            json.dumps(
                {"knowledge_points": [{"fragment": 1, "point": "死锁"}]},
                ensure_ascii=False,
            ),
            json.dumps(
                {"knowledge_points": [{"fragment": 1, "point": "死锁"}]},
                ensure_ascii=False,
            ),
        ]
    )
    try:
        file_id = await _seed_file(
            db,
            user_id=user,
            chunks=[
                # 两节各自 2500 字 → 两批
                {"content": "字" * 2500, "section": 0, "heading": "第0节"},
                {"content": "字" * 2500, "section": 1, "heading": "第1节"},
            ],
        )
        service = FilePointsService(session_factory=db)

        points = await service.ensure_file_points(
            file_id, deadline_at=__import__("time").monotonic() + 60
        )

        assert len(stub.calls) == 2, "两节该分两批"
        assert points is not None
        assert [point["point"] for point in points] == ["死锁"]
        assert points[0]["section_idx"] == 0, "留的是第一次出现那条（第 0 节）"
        assert points[0]["chapter"] == "第0节"
    finally:
        await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_rerun_is_idempotent(db, chat):
    """同一份文件连跑两次，条目集合一致（单事务先 DELETE 再写）。"""
    user = unique_user("t_q2_fp")
    chat([_points_payload])
    try:
        file_id = await _seed_file(
            db,
            user_id=user,
            chunks=[{"content": f"第{index}块：考点{index}", "page": index + 1} for index in range(4)],
        )
        service = FilePointsService(session_factory=db)
        deadline = __import__("time").monotonic() + 60

        first = await service.ensure_file_points(file_id, deadline_at=deadline)
        # 抹掉缓存状态逼它重跑（模拟「再次首次提炼」）
        async with db() as session:
            await session.execute(
                text("DELETE FROM file_knowledge_extractions WHERE file_id = :id"),
                {"id": uuid.UUID(file_id)},
            )
            await session.commit()
        second = await service.ensure_file_points(file_id, deadline_at=deadline)

        strip = lambda rows: sorted(  # noqa: E731 - 用例内就地比较
            (row["point"], row["page"], row["section_idx"]) for row in rows
        )
        assert strip(first) == strip(second)
        assert len(await _points(db, file_id)) == len(first)
    finally:
        await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_no_text_layer_is_terminal_and_returns_none(db, chat):
    """扫描件：没有可用文字块 → `no_text_layer`、不调模型、返回 None（调用方退回抽样）。"""
    user = unique_user("t_q2_fp")
    stub = chat([_points_payload])
    try:
        file_id = await _seed_file(
            db,
            user_id=user,
            chunks=[
                # 只有空白正文：等价于「这一页没有文字层」
                {"content": "   ", "page": 1},
                {"content": "\n\t", "page": 2},
            ],
        )
        service = FilePointsService(session_factory=db)

        assert await service.ensure_file_points(
            file_id, deadline_at=__import__("time").monotonic() + 60
        ) is None
        assert stub.calls == [], "没有文字层就不该花模型调用"

        state = await _state(db, file_id)
        assert state["status"] == "no_text_layer"
        assert await _points(db, file_id) == []

        # 终态：第二次也不重试、不再调模型
        assert await service.ensure_file_points(
            file_id, deadline_at=__import__("time").monotonic() + 60
        ) is None
        assert stub.calls == []
        assert (await _state(db, file_id))["retry_count"] == 0
    finally:
        await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_empty_result_is_empty_not_ok_and_gives_up_on_second(db, chat):
    """7b：模型回空列表 → `empty`（不是 `ok`）+ `retry_count=1`；第二次仍空 → `gave_up`。"""
    user = unique_user("t_q2_fp")
    stub = chat([json.dumps({"knowledge_points": []})])
    try:
        file_id = await _seed_file(
            db, user_id=user, chunks=[{"content": "有正文的一块", "page": 1}]
        )
        service = FilePointsService(session_factory=db)
        deadline = lambda: __import__("time").monotonic() + 60  # noqa: E731

        assert await service.ensure_file_points(file_id, deadline_at=deadline()) is None
        state = await _state(db, file_id)
        assert state["status"] == "empty", "0 个点不是 ok"
        assert state["retry_count"] == 1
        assert await _points(db, file_id) == []

        # 第二次仍空 → gave_up
        assert await service.ensure_file_points(file_id, deadline_at=deadline()) is None
        state = await _state(db, file_id)
        assert state["status"] == "gave_up"
        assert state["retry_count"] == MAX_RETRIES
        assert stub.calls, "给了文字块就该真的问过模型"

        # gave_up 之后不再自动重试：第三次 0 次新调用
        calls = len(stub.calls)
        assert await service.ensure_file_points(file_id, deadline_at=deadline()) is None
        assert len(stub.calls) == calls
    finally:
        await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_failure_counts_then_gives_up_and_never_marks_ok(db, chat):
    """7：提炼两次都失败 → `gave_up`，`error_message` 有原因，状态从没变成 ok。"""
    user = unique_user("t_q2_fp")
    stub = chat([DeadlineExceeded("预算到点")])
    try:
        file_id = await _seed_file(
            db, user_id=user, chunks=[{"content": "有正文的一块", "page": 1}]
        )
        service = FilePointsService(session_factory=db)
        deadline = lambda: __import__("time").monotonic() + 60  # noqa: E731

        assert await service.ensure_file_points(file_id, deadline_at=deadline()) is None
        assert (await _state(db, file_id))["status"] == "failed"
        assert (await _state(db, file_id))["retry_count"] == 1

        assert await service.ensure_file_points(file_id, deadline_at=deadline()) is None
        state = await _state(db, file_id)
        assert state["status"] == "gave_up"
        assert state["retry_count"] == MAX_RETRIES
        assert "预算到点" in (state["error_message"] or "")
        assert await _points(db, file_id) == []

        calls = len(stub.calls)
        assert await service.ensure_file_points(file_id, deadline_at=deadline()) is None
        assert len(stub.calls) == calls, "gave_up 是终态，不许再烧调用"
    finally:
        await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_ok_status_with_no_rows_is_treated_as_empty(db, chat):
    """7c：`status='ok'` 但 0 行 → 按 `empty` 处理，不直接当成功。"""
    user = unique_user("t_q2_fp")
    stub = chat([_points_payload])
    try:
        file_id = await _seed_file(
            db, user_id=user, chunks=[{"content": "有正文的一块", "page": 1}]
        )
        # 造出异常残留：状态写着 ok，清单一行都没有
        async with db() as session:
            await session.execute(
                text(
                    """
                    INSERT INTO file_knowledge_extractions
                        (file_id, status, extracted_at, batch_total, batch_done,
                         truncated, retry_count, error_message)
                    VALUES (:id, 'ok', now(), 1, 1, false, 0, NULL)
                    """
                ),
                {"id": uuid.UUID(file_id)},
            )
            await session.commit()
        service = FilePointsService(session_factory=db)

        # 不许返回空列表冒充成功；也不许因为状态是 ok 就跳过提炼
        points = await service.ensure_file_points(
            file_id, deadline_at=__import__("time").monotonic() + 60
        )

        assert points, "ok 但 0 行是异常残留，应当重新提炼"
        assert stub.calls, "应当真的问过模型"
        # 只读接口也不能把 ok+0 行演成「成功、0 个点」
        assert (await service.read_points(file_id))["status"] == "ok"
    finally:
        await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_ok_residue_that_keeps_failing_gives_up(db, chat):
    """ok 但 0 行 + 次数已用尽 → 直接 `gave_up`，不再提炼。"""
    user = unique_user("t_q2_fp")
    stub = chat([_points_payload])
    try:
        file_id = await _seed_file(
            db, user_id=user, chunks=[{"content": "有正文的一块", "page": 1}]
        )
        async with db() as session:
            await session.execute(
                text(
                    """
                    INSERT INTO file_knowledge_extractions
                        (file_id, status, extracted_at, batch_total, batch_done,
                         truncated, retry_count, error_message)
                    VALUES (:id, 'ok', now(), 1, 1, false, :retry, NULL)
                    """
                ),
                {"id": uuid.UUID(file_id), "retry": MAX_RETRIES},
            )
            await session.commit()
        service = FilePointsService(session_factory=db)

        assert await service.ensure_file_points(
            file_id, deadline_at=__import__("time").monotonic() + 60
        ) is None
        assert stub.calls == []
        assert (await _state(db, file_id))["status"] == "gave_up"
    finally:
        await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_batch_timeout_marks_failed_and_keeps_progress(db, chat):
    """某一批超时：整份记 `failed`，但已完成的批数留在 `batch_done` 上（卡片能显示进度）。"""
    user = unique_user("t_q2_fp")
    chat([_points_payload, DeadlineExceeded("第二批预算到点")])
    try:
        file_id = await _seed_file(
            db,
            user_id=user,
            chunks=[
                {"content": "字" * 2500, "section": 0, "heading": "第0节"},
                {"content": "字" * 2500, "section": 1, "heading": "第1节"},
            ],
        )
        service = FilePointsService(session_factory=db)

        assert await service.ensure_file_points(
            file_id, deadline_at=__import__("time").monotonic() + 60
        ) is None

        state = await _state(db, file_id)
        assert state["status"] == "failed"
        assert state["batch_total"] == 2
        assert state["batch_done"] == 1, "第一批成功过，进度要留住"
        # 没有可用的完整清单：部分结果不许当成成功落库
        assert await _points(db, file_id) == []
    finally:
        await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_read_points_never_extracts(db, chat):
    """只读接口不触发提炼：没有记录时返回 `missing` 与空清单。"""
    user = unique_user("t_q2_fp")
    stub = chat([_points_payload])
    try:
        file_id = await _seed_file(
            db, user_id=user, chunks=[{"content": "有正文的一块", "page": 1}]
        )
        service = FilePointsService(session_factory=db)

        view = await service.read_points(file_id)

        assert view["status"] == "missing"
        assert view["points"] == []
        assert view["truncated"] is False
        assert stub.calls == []
        assert await _state(db, file_id) is None
    finally:
        await cleanup_user(db, user)


# ==========================================================================
# 5. 上限：每文件 40
# ==========================================================================


@pytest.mark.unit
def test_points_per_file_cap_is_forty():
    """每文件上限 40 是常量，且小于「10 批 × 6」的理论上限（多出来的只是行数）。"""
    assert POINTS_PER_FILE == 40
    assert POINTS_PER_FILE < MAX_BATCHES * POINTS_PER_BATCH


# ==========================================================================
# 6. 预算：逐层下传的 deadline_at（不是每层自己 wait_for）
# ==========================================================================


@requires_db
@pytest.mark.asyncio
async def test_each_batch_gets_min_of_overall_and_per_batch_budget(db, chat):
    """每批的 `deadline_at = min(整份的 deadline, now + 120)`，两个方向各验一次。

    这是「不用 `asyncio.wait_for`」那条的可观测后果：预算是一个**绝对时刻**，
    传下去的是同一个时钟，不是每层各自重新计时。用 `wait_for` 时每批都会拿到
    「从现在起 120s」，整份文件的预算就形同虚设。
    """
    import time as clock

    from services.file_points_service import BATCH_BUDGET_S

    user = unique_user("t_q2_fp")
    stub = chat([_points_payload])
    try:
        two_batches = [
            {"content": "字" * 2500, "section": 0, "heading": "第0节"},
            {"content": "字" * 2500, "section": 1, "heading": "第1节"},
        ]
        narrow = await _seed_file(db, user_id=user, chunks=two_batches)
        service = FilePointsService(session_factory=db)

        # 方向一：整份的预算比每批的 120s 更紧 → 每批必须按整份的来，不是 now+120
        overall = clock.monotonic() + 5
        await service.ensure_file_points(narrow, deadline_at=overall)
        assert [call["stage"] for call in stub.calls] == [
            module.EXTRACT_STAGE,
            module.EXTRACT_STAGE,
        ]
        for call in stub.calls:
            assert call["deadline_at"] == pytest.approx(overall, abs=1e-6)

        # 方向二：整份很宽 → 每批必须在 now+120 处收敛（不然一批能吃到整份的预算）
        stub.calls.clear()
        wide = await _seed_file(db, user_id=user, chunks=two_batches)
        started = clock.monotonic()
        await service.ensure_file_points(wide, deadline_at=started + 10_000)
        assert len(stub.calls) == 2
        for call in stub.calls:
            assert call["deadline_at"] <= started + BATCH_BUDGET_S + 1.0
            assert call["deadline_at"] >= started
    finally:
        await cleanup_user(db, user)
