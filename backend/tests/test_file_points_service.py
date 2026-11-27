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

import asyncio
import json
import time
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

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
def test_normalize_dedupes_same_section_but_keeps_other_sections():
    """同一节里说两遍是重复；不同节里同名各留一条（同形不同义不能合并）。

    「LL(1) 判定条件」与「ll1 判定条件」归一化后同键，同节 → 只留第一条（写法留原始的）；
    而 3 节的「React」和 5 节的「ReAct」归一化后也同键，但节不同 → 两条都要留。
    """
    same_section = [_chunk(0, page=1, section=2), _chunk(1, page=1, section=2)]
    points = module._normalize_file_points(
        _payload((1, "LL(1) 判定条件"), (2, "ll1 判定条件")), same_section
    )
    assert len(points) == 1
    assert points[0]["point"] == "LL(1) 判定条件"
    assert points[0]["page"] == 1

    two_sections = [_chunk(0, section=3), _chunk(1, section=5)]
    points = module._normalize_file_points(
        _payload((1, "React"), (2, "ReAct")), two_sections
    )
    assert [point["point"] for point in points] == ["React", "ReAct"]


@pytest.mark.unit
def test_point_key_normalizes_width_case_and_punctuation():
    assert module._point_key("LL(1) 判定条件") == module._point_key("ll1判定条件")
    assert module._point_key("ＬＬ（１）判定条件") == module._point_key("LL(1) 判定条件")
    assert module._point_key("  死锁 的 四个必要条件 ") == "死锁的四个必要条件"


# ==========================================================================
# 3. 跨批合并：同名只留第一次出现
# ==========================================================================


@pytest.mark.unit
def test_merge_across_batches_keeps_same_name_in_different_sections():
    """跨批：同一归一化名在不同节各留一条；同一节重复的才收敛。"""
    rows = [
        {"point_key": "死锁", "point": "死锁", "section_idx": 1, "page": None},
        {"point_key": "活锁", "point": "活锁", "section_idx": 1, "page": None},
        {"point_key": "死锁", "point": "死锁", "section_idx": 4, "page": None},
        {"point_key": "死锁", "point": "死锁", "section_idx": 4, "page": None},
    ]

    kept = module._merge_across_batches(rows)

    assert [(row["point"], row["section_idx"]) for row in kept] == [
        ("死锁", 1),
        ("活锁", 1),
        ("死锁", 4),
    ]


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
async def test_two_concurrent_first_extractions_do_not_duplicate_rows(db, monkeypatch):
    """5：两个请求同时首次用同一文件 → 不报错、无重复行。

    允许两边都提炼（多花一次调用，plan §2.3 明说接受），但落库必须一致：唯一键
    `(file_id, section_key, point_key)` 挡住重复，`ON CONFLICT DO NOTHING` 让第二个人
    静默跳过。这里同时验「没有死锁/没有异常穿出来」——两个事务都 DELETE 同一份文件的
    行再 INSERT，顺序不同就会互相等；真的等了会在这里超时。
    """
    user = unique_user("t_q2_race")

    class _SlowChat(_Chat):
        """每次调用睡一下：不睡的话两个协程可能刚好错开，测不到「同时」。"""

        def text_with_finish_reason(self, messages, **kwargs):
            time.sleep(0.05)
            return super().text_with_finish_reason(messages, **kwargs)

    stub = _SlowChat([_points_payload])
    from services import quiz_generation_service as quiz_module

    # 这条用例自己装替身（不走 `chat` fixture）：它要的是「带延迟」的那一个。
    # 忘了这一句就会打到真网关——测试里永远不许发生。
    monkeypatch.setattr(quiz_module, "get_chat_client", lambda: stub)
    try:
        file_id = await _seed_file(
            db,
            user_id=user,
            chunks=[{"content": f"第{index}块：考点{index}", "page": index + 1} for index in range(3)],
        )
        service = FilePointsService(session_factory=db)
        deadline = time.monotonic() + 60

        results = await asyncio.gather(
            service.ensure_file_points(file_id, deadline_at=deadline),
            service.ensure_file_points(file_id, deadline_at=deadline),
            return_exceptions=True,
        )

        for result in results:
            assert not isinstance(result, BaseException), result
        assert all(result for result in results), "两边都该拿到清单"

        rows = await fetch_all(
            db,
            "SELECT point_key, section_key FROM file_knowledge_points WHERE file_id = :id",
            {"id": uuid.UUID(file_id)},
        )
        keys = [(row["section_key"], row["point_key"]) for row in rows]
        assert len(keys) == len(set(keys)), f"出现重复行：{keys}"
        assert len(keys) >= 6
        assert (await _state(db, file_id))["status"] == "ok"
    finally:
        await cleanup_user(db, user)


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
async def test_same_name_in_two_sections_keeps_both(db, chat):
    """跨节同名**各留一条**：两节里的同名概念不合并（同形不同义不许静默消失）。"""
    user = unique_user("t_q2_fp")
    # 两份剧本：第一批给「React」（第 0 节），第二批给「ReAct」（第 1 节）
    stub = chat(
        [
            json.dumps(
                {"knowledge_points": [{"fragment": 1, "point": "React"}]},
                ensure_ascii=False,
            ),
            json.dumps(
                {"knowledge_points": [{"fragment": 1, "point": "ReAct"}]},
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
                {"content": "字" * 2500, "section": 0, "heading": "第0节 前端"},
                {"content": "字" * 2500, "section": 1, "heading": "第1节 agent"},
            ],
        )
        service = FilePointsService(session_factory=db)

        points = await service.ensure_file_points(
            file_id, deadline_at=__import__("time").monotonic() + 60
        )

        assert len(stub.calls) == 2, "两节该分两批"
        assert points is not None
        # 归一化后两个名字同键（react），但节不同 → 两条都在，各带自己的节与章
        assert [(point["point"], point["section_idx"]) for point in points] == [
            ("React", 0),
            ("ReAct", 1),
        ]
        assert points[0]["chapter"] == "第0节 前端"
        assert points[1]["chapter"] == "第1节 agent"
    finally:
        await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_rerun_is_idempotent(db, chat):
    """同一份文件连跑两次，条目集合一致（单事务先 DELETE 再写）。

    **两次的提炼结果必须不同**，否则这条用例测不到 DELETE：模型两次回同一批点时，
    `ON CONFLICT DO NOTHING` 自己就把重复挡住了，去掉 DELETE 也照样绿。所以这里让
    替身按调用次数造不一样的点名（`考点1-…` / `考点2-…`）：只有「先 DELETE 再写」
    才能让第二次的结果**替换**第一次，而不是并集。
    """
    user = unique_user("t_q2_fp")
    calls = {"n": 0}

    def _varying(prompt: str) -> str:
        calls["n"] += 1
        fragments = prompt.count("[片段 ")
        points = [
            {"fragment": fragment, "point": f"第{calls['n']}批-考点{fragment}-{slot}"}
            for fragment in range(1, fragments + 1)
            for slot in (1, 2)
        ]
        return json.dumps({"knowledge_points": points}, ensure_ascii=False)

    chat([_varying])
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

        assert first and second
        assert {point["point"] for point in first} != {point["point"] for point in second}, (
            "两次提炼结果应当不同，否则这条用例测不到 DELETE"
        )
        # 落库的只能是第二次那批：条数一致、集合等于第二次的，**第一次的一条都不剩**
        stored = await _points(db, file_id)
        assert len(stored) == len(second)
        assert {row["point"] for row in stored} == {point["point"] for point in second}
        leftovers = {point["point"] for point in first} & {row["point"] for row in stored}
        assert leftovers == set(), f"第一次的条目还在库里（没有 DELETE）：{leftovers}"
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
async def test_empty_result_is_empty_and_terminal_not_retried(db, chat):
    """7b：模型回空列表 → `empty`（不是 `ok`）；**不重试**，第二次 0 次新调用。"""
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
        # 空清单不是失败，不能算进「连续失败次数」
        assert state["retry_count"] == 0
        assert await _points(db, file_id) == []
        calls = len(stub.calls)
        assert calls == 1

        # 终态：第二次不再提炼（同样输入同样温度，第二次大概率还是空数组）
        assert await service.ensure_file_points(file_id, deadline_at=deadline()) is None
        assert len(stub.calls) == calls, "empty 不该重试"
        assert (await _state(db, file_id))["status"] == "empty"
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
async def test_ok_status_with_no_rows_is_corrected_to_empty(db, chat):
    """7c：`status='ok'` 但 0 行 → 按 `empty` 处理：返回 None、状态改正、不重试。"""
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

        # 不许返回空列表冒充成功；也不许把它当缓存命中（empty 是终态，不是成功）
        points = await service.ensure_file_points(
            file_id, deadline_at=__import__("time").monotonic() + 60
        )

        assert points is None
        assert stub.calls == [], "empty 是终态，不该再花一次调用"
        # 状态被改正：以后不再走「ok 但没行」这条分支
        assert (await _state(db, file_id))["status"] == "empty"
        # 只读接口同样报 empty（不把残留演成成功）
        assert (await service.read_points(file_id))["status"] == "empty"
    finally:
        await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_ok_residue_with_used_up_retries_stays_empty(db, chat):
    """ok 但 0 行、且次数已用尽 → 仍是 `empty`（不是 gave_up：空清单不算失败）。"""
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
        assert (await _state(db, file_id))["status"] == "empty"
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
def test_normalize_spreads_the_cap_across_fragments_not_the_tail():
    """超上限时**轮流取**，不是砍尾巴：6 个片段 × 2 个点、上限 6 → 每个片段各 1 条。

    按顺序取前 6 条的话，6 条全来自前 3 个片段；真实语料上量出来的后果是「6 块的 PDF
    只覆盖第 1..3 页」（全文 1..6 页），正是施工单 §6-2 要修的「只有前几页」。
    上限本身不变，变的只是留下哪几条。
    """
    chunks = [_chunk(index, page=index + 1) for index in range(6)]
    payload = _payload(*[(index + 1, f"考点{index}-{slot}") for index in range(6) for slot in (1, 2)])

    points = module._normalize_file_points(payload, chunks, limit=6)

    assert len(points) == POINTS_PER_BATCH
    # 六个片段各留下第一条：页码就是 1..6，一条都不少
    assert [point["page"] for point in points] == [1, 2, 3, 4, 5, 6]
    assert [point["point"] for point in points] == [f"考点{index}-1" for index in range(6)]


@pytest.mark.unit
def test_spread_gives_second_points_when_there_is_room():
    """上限比片段数宽时，回头发第二条；顺序仍是文档序。"""
    chunks = [_chunk(index, page=index + 1) for index in range(2)]
    payload = _payload((1, "甲"), (2, "乙"), (1, "甲二"), (2, "乙二"))

    points = module._normalize_file_points(payload, chunks, limit=3)

    assert [point["point"] for point in points] == ["甲", "乙", "甲二"]


@pytest.mark.unit
def test_points_per_file_cap_is_forty():
    """每文件上限 40 是常量，且小于「10 批 × 6」的理论上限（多出来的只是行数）。"""
    assert POINTS_PER_FILE == 40
    assert POINTS_PER_FILE < MAX_BATCHES * POINTS_PER_BATCH


# ==========================================================================
# 7. 唯一键：`(file_id, section_key, point_key)`
# ==========================================================================


@requires_db
@pytest.mark.asyncio
async def test_unique_key_allows_same_normalized_name_in_different_sections(db):
    """**库层的判据**：同一个归一化名在不同节各存一条，在同一节第二条撞唯一键。

    「React（前端框架）」与「ReAct（agent 范式）」归一化后同键：`(file_id, point_key)`
    会把后一条静默吃掉，带上节号才留得住。这条用例直接打表，不经服务——它钉的是
    约束本身，将来谁改了唯一键，这里第一个红。
    """
    user = unique_user("t_q2_uq")
    try:

        async def insert(point_key: str, section_idx: int | None) -> None:
            async with db() as session:
                await session.execute(
                    text(
                        """
                        INSERT INTO file_knowledge_points
                            (id, file_id, point_key, point, chapter, section_idx, page,
                             order_index, created_at)
                        VALUES (:id, :file_id, :key, :key, '未标注', :section, NULL,
                                :order, now())
                        """
                    ),
                    {
                        "id": uuid.uuid4(),
                        "file_id": uuid.UUID(file_id),
                        "key": point_key,
                        "section": section_idx,
                        "order": 0,
                    },
                )
                await session.commit()

        file_id = str(
            await _seed_file(db, user_id=user, chunks=[{"content": "有正文", "page": 1}])
        )

        # 不同节：两条都在（section_idx 一个是 NULL 一个是 0，也要算不同）
        await insert("react", None)
        await insert("react", 5)
        await insert("react", 6)
        rows = await fetch_all(
            db,
            "SELECT section_idx, section_key FROM file_knowledge_points"
            " WHERE file_id = :id ORDER BY section_key",
            {"id": uuid.UUID(file_id)},
        )
        assert [(row["section_idx"], row["section_key"]) for row in rows] == [
            (None, -1),
            (5, 5),
            (6, 6),
        ]

        # 同一节再来一次：撞唯一键
        with pytest.raises(IntegrityError):
            await insert("react", 5)
    finally:
        await cleanup_user(db, user)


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
