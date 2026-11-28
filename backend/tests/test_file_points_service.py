"""笔记本级知识点这一层（`services/file_points_service.py`）的行为。

分两组：

- **纯函数**（分批 / 归一化 / 跨批合并 / 按点收敛）：不连库、不连模型。这一组钉的是
  几条「改一行就静默变坏」的规则——上限按批不按单元、切点落在节边界、跨节同名在
  这一层各留一条（合并发生在落库那一层）。
- **替身模型 + 真库**：`ensure_file_points` 的状态机（ok / empty / failed /
  gave_up / no_text_layer）与落库幂等。模型全部在进程里替掉，一条网络请求都不发。

P1 起知识点是**笔记本级**的（`notebook_knowledge_points` + `knowledge_point_evidence`），
所以造数要建一本笔记本并把文件挂上去（`notebook_files`）：没有那行关系，一份文件
在 026 搬家时就不知道该展开到哪本笔记本。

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
    POINTS_PER_BATCH_MAX,
    POINTS_PER_FRAGMENT,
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
    """7 个片段各 1 个点 → 7 个全留，不是 2 个，也不是被批级上限腰斩。

    两件事一起钉：

    1. 不能直接调 `_normalize_points`：它的 `POINTS_PER_EXCERPT = 2` 按单元（节 / 页）
       封顶，而文件级的一批跨多页、甚至没有页码，套用会把整批压到 2 个点。
    2. 批级上限按**片段数**算（`每片段 × 片段数`，再与 `POINTS_PER_BATCH_MAX` 取小）：
       这里是 7 个片段 → 上限 14 > 7，一条都不砍。写死 6 的话会砍掉 1 条。
    """
    from services.quiz_generation_service import _normalize_points

    chunks = [_chunk(index, page=7) for index in range(7)]
    payload = _payload(*[(index + 1, f"考点{index}") for index in range(7)])

    points = module._normalize_file_points(payload, chunks)

    assert len(points) == len(chunks)
    assert [point["point"] for point in points] == [f"考点{index}" for index in range(7)]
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
# 3. 跨批合并与按点收敛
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


@pytest.mark.unit
def test_group_by_point_keeps_every_spelling_and_every_chunk():
    """`_group_by_point`：一个归一化键 → 一组，两种拼法都留、每个块都留。

    施工单 §7.1：合并被接受，但 `aliases` 要记下被合并的写法。如果这一步就把第二种
    拼法丢掉，落库那一步永远见不到它，`aliases` 会永远是空数组。
    """
    a, b, c = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    rows = [
        {"point_key": "react", "point": "React", "chunk_id": c, "chunk_index": 9},
        {"point_key": "react", "point": "ReAct", "chunk_id": b, "chunk_index": 3},
        {"point_key": "死锁", "point": "死锁", "chunk_id": a, "chunk_index": 5},
        {"point_key": "react", "point": "React", "chunk_id": b, "chunk_index": 3},
    ]

    groups = module._group_by_point(rows)
    by_key = {group.point_key: group for group in groups}

    # 主名 = 第一次出现的写法；另一种拼法排在后面（它不是别名以外的信息）
    assert by_key["react"].names == ["React", "ReAct"]
    assert by_key["react"].chunk_ids == [c, b]
    assert by_key["react"].first_index == 3
    assert by_key["死锁"].names == ["死锁"]
    # 文档序：react 的第 3 块在死锁的第 5 块之前
    assert [group.point_key for group in groups] == ["react", "死锁"]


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


async def _seed_notebook(db, user_id: str, title: str = "编译原理") -> str:
    notebook_id = uuid.uuid4()
    async with db() as session:
        await session.execute(
            text(
                """
                INSERT INTO notebooks (id, user_id, title, created_at, updated_at)
                VALUES (:id, :user_id, :title, now() AT TIME ZONE 'UTC',
                        now() AT TIME ZONE 'UTC')
                """
            ),
            {"id": notebook_id, "user_id": user_id, "title": title},
        )
        await session.commit()
    return str(notebook_id)


async def _seed_file(
    db,
    *,
    user_id: str,
    chunks=(),
    filename: str = "讲义.docx",
    notebook_id: str | None = None,
) -> tuple[str, str]:
    """建一条 files + 若干 chunks，挂进一本笔记本，返回 `(file_id, notebook_id)`。

    P1 起知识点按**笔记本**存，`notebook_files` 那一行不只是「归属」：026 搬家时
    「这份文件的点要展开到哪几本笔记本」就是按它算的，所以造数必须真的写出来。
    """
    file_id = uuid.uuid4()
    if notebook_id is None:
        notebook_id = await _seed_notebook(db, user_id)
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
        await session.execute(
            text(
                """
                INSERT INTO notebook_files (id, notebook_id, file_id, display_name, added_at)
                VALUES (:id, :notebook_id, :file_id, :name,
                        now() AT TIME ZONE 'UTC')
                """
            ),
            {
                "id": uuid.uuid4(),
                "notebook_id": uuid.UUID(notebook_id),
                "file_id": file_id,
                "name": filename,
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
    return str(file_id), str(notebook_id)


async def _state(db, file_id: str, notebook_id: str):
    rows = await fetch_all(
        db,
        "SELECT status, retry_count, batch_total, batch_done, truncated,"
        "       chunks_fingerprint, error_message"
        "  FROM notebook_knowledge_extractions"
        " WHERE notebook_id = :notebook_id AND file_id = :file_id",
        {"notebook_id": uuid.UUID(notebook_id), "file_id": uuid.UUID(file_id)},
    )
    return rows[0] if rows else None


async def _points(db, file_id: str, notebook_id: str):
    """这份文件在这本笔记本里贡献的点（一条证据一行，按块号排）。

    形状与 `contributions` 对齐：`chapter` 由 `heading_path` 兜底成 `未标注`。
    """
    rows = await fetch_all(
        db,
        """
        SELECT p.name AS point, p.point_key, c.heading_path, c.page_number,
               c.section_idx, c.chunk_index
          FROM notebook_knowledge_points p
          JOIN knowledge_point_evidence e ON e.point_id = p.id
          JOIN chunks c ON c.id = e.chunk_id
         WHERE p.notebook_id = :notebook_id AND c.file_id = :file_id
         ORDER BY c.chunk_index
        """,
        {"notebook_id": uuid.UUID(notebook_id), "file_id": uuid.UUID(file_id)},
    )
    return [
        {
            "point": row["point"],
            "point_key": row["point_key"],
            "chapter": (row["heading_path"] or "").strip() or "未标注",
            "page": row["page_number"],
            "section_idx": row["section_idx"],
            "chunk_index": row["chunk_index"],
        }
        for row in rows
    ]


def _deadline(seconds: float = 60) -> float:
    return time.monotonic() + seconds


# ==========================================================================
# 4. 状态机（真库 + 替身模型）
# ==========================================================================


@requires_db
@pytest.mark.asyncio
async def test_two_concurrent_first_extractions_do_not_duplicate_rows(db, monkeypatch):
    """5：两个请求同时首次用同一文件 → 不报错、无重复行。

    允许两边都提炼（多花一次调用，plan §2.3 明说接受），但落库必须一致：唯一键
    `(notebook_id, point_key)` 挡住重复，advisory lock 让「换证据 + GC」那一段串起来。
    这里同时验「没有死锁/没有异常穿出来」——两个事务都删同一批证据再插，顺序不同
    就会互相等；真的等了会在这里超时。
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
        file_id, notebook_id = await _seed_file(
            db,
            user_id=user,
            chunks=[{"content": f"第{index}块：考点{index}", "page": index + 1} for index in range(3)],
        )
        service = FilePointsService(session_factory=db)
        deadline = time.monotonic() + 60

        results = await asyncio.gather(
            service.ensure_file_points(file_id, notebook_id, deadline_at=deadline),
            service.ensure_file_points(file_id, notebook_id, deadline_at=deadline),
            return_exceptions=True,
        )

        for result in results:
            assert not isinstance(result, BaseException), result
            assert result[0] == "ok", result

        rows = await fetch_all(
            db,
            "SELECT p.point_key AS point_key, count(*) AS n"
            "  FROM notebook_knowledge_points p"
            "  JOIN knowledge_point_evidence e ON e.point_id = p.id"
            "  JOIN chunks c ON c.id = e.chunk_id"
            " WHERE p.notebook_id = :notebook_id AND c.file_id = :file_id"
            " GROUP BY p.point_key",
            {"notebook_id": uuid.UUID(notebook_id), "file_id": uuid.UUID(file_id)},
        )
        assert len(rows) >= 3
        assert (await _state(db, file_id, notebook_id))["status"] == "ok"
    finally:
        await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_extract_writes_ok_and_full_file_order(db, chat):
    """提炼成功：`status='ok'`，条目按文档序，第二次调用不再问模型。"""
    user = unique_user("t_q2_fp")
    stub = chat([_points_payload])
    try:
        file_id, notebook_id = await _seed_file(
            db,
            user_id=user,
            chunks=[
                {"content": "第1块：词法分析要构造正则", "page": 3},
                {"content": "第2块：语法分析要构造预测表", "page": 9},
                {"content": "第3块：语义分析查符号表", "page": 21},
            ],
        )
        service = FilePointsService(session_factory=db)

        status, point_ids = await service.ensure_file_points(
            file_id, notebook_id, deadline_at=_deadline()
        )

        assert status == "ok"
        assert len(point_ids) >= 6
        state = await _state(db, file_id, notebook_id)
        assert state["status"] == "ok"
        assert state["truncated"] is False
        assert state["batch_total"] == 1
        assert state["batch_done"] == 1

        rows = await _points(db, file_id, notebook_id)
        # 页码覆盖：三块在不同页，清单里就该出现三页（不是只有第一页）
        assert {row["page"] for row in rows} == {3, 9, 21}
        # 文档序：块号列必须单调不减
        assert [row["chunk_index"] for row in rows] == sorted(
            row["chunk_index"] for row in rows
        )

        calls_before = len(stub.calls)
        again = await service.ensure_file_points(
            file_id, notebook_id, deadline_at=_deadline()
        )
        assert again == (status, point_ids)
        assert len(stub.calls) == calls_before, "缓存命中时不许再问模型"

        # 第二个服务实例（另一套题的请求）同样 0 次调用
        other = FilePointsService(session_factory=db)
        assert await other.ensure_file_points(
            file_id, notebook_id, deadline_at=_deadline()
        ) == (status, point_ids)
        assert len(stub.calls) == calls_before
    finally:
        await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_same_name_in_two_sections_merges_into_one_point(db, chat):
    """跨节同名**合并成一条点、两条证据**（P1 的裁决，替换 Q2 的「各留一条」）。

    Q2 那一版钉的是「跨节不合并」：`file_knowledge_points` 的唯一键带节号，
    「React（前端框架）」与「ReAct（agent 范式）」归一化后同键也不同节，于是各留一行。
    P1 把归属升到笔记本、唯一键是 `(notebook_id, point_key)`，同一本笔记本里同名就是
    同一概念——**合并被接受，但必须留痕**（施工单 §7.1）：主名留第一次进来的写法，
    另一种写法进 `aliases`，并记一条 `knowledge_point_merged`。

    所以这里断言的是「1 条点 + 2 条证据 + aliases 有记录」，不是「两条点」。
    """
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
        file_id, notebook_id = await _seed_file(
            db,
            user_id=user,
            chunks=[
                # 两节各自 2500 字 → 两批
                {"content": "字" * 2500, "section": 0, "heading": "第0节 前端"},
                {"content": "字" * 2500, "section": 1, "heading": "第1节 agent"},
            ],
        )
        service = FilePointsService(session_factory=db)

        status, point_ids = await service.ensure_file_points(
            file_id, notebook_id, deadline_at=_deadline()
        )

        assert len(stub.calls) == 2, "两节该分两批"
        assert status == "ok"
        assert len(point_ids) == 1, "归一化同名在笔记本内是一个点"

        rows = await fetch_all(
            db,
            "SELECT name, aliases FROM notebook_knowledge_points"
            " WHERE notebook_id = :notebook_id",
            {"notebook_id": uuid.UUID(notebook_id)},
        )
        assert len(rows) == 1
        # 主名 = 第一次进来的写法；另一种写法进别名（jsonb 由驱动直接解成 list）
        assert rows[0]["name"] == "React"
        assert rows[0]["aliases"] == ["ReAct"]

        # 两条证据：两节的块各一条，节号也各是 0 与 1
        evidence = await _points(db, file_id, notebook_id)
        assert sorted(row["section_idx"] for row in evidence) == [0, 1]
    finally:
        await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_rerun_is_idempotent(db, chat):
    """同一份文件连跑两次，条目集合一致（单事务先删证据再写）。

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
        file_id, notebook_id = await _seed_file(
            db,
            user_id=user,
            chunks=[{"content": f"第{index}块：考点{index}", "page": index + 1} for index in range(4)],
        )
        service = FilePointsService(session_factory=db)
        deadline = _deadline()

        first_status, first_ids = await service.ensure_file_points(
            file_id, notebook_id, deadline_at=deadline
        )
        # 抹掉状态行逼它重跑（模拟「再次首次提炼」）
        async with db() as session:
            await session.execute(
                text(
                    "DELETE FROM notebook_knowledge_extractions"
                    " WHERE notebook_id = :notebook_id AND file_id = :file_id"
                ),
                {"notebook_id": uuid.UUID(notebook_id), "file_id": uuid.UUID(file_id)},
            )
            await session.commit()
        second_status, second_ids = await service.ensure_file_points(
            file_id, notebook_id, deadline_at=deadline
        )

        assert first_status == second_status == "ok"
        assert first_ids and second_ids
        stored = await _points(db, file_id, notebook_id)
        # 落库的只能是第二次那批：条数一致、集合等于第二次的，**第一次的一条都不剩**
        assert len(stored) == len(second_ids)
        names = {row["point"] for row in stored}
        assert not any(name.startswith("第1批") for name in names), (
            f"第一次的条目还在库里（没有 DELETE）：{sorted(names)}"
        )
        assert all(name.startswith("第2批") for name in names), sorted(names)
    finally:
        await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_no_text_layer_is_terminal_and_returns_status(db, chat):
    """扫描件：没有可用文字块 → `no_text_layer`、不调模型，调用方据此退回抽样。"""
    user = unique_user("t_q2_fp")
    stub = chat([_points_payload])
    try:
        file_id, notebook_id = await _seed_file(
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
            file_id, notebook_id, deadline_at=_deadline()
        ) == ("no_text_layer", [])
        assert stub.calls == [], "没有文字层就不该花模型调用"

        state = await _state(db, file_id, notebook_id)
        assert state["status"] == "no_text_layer"
        assert await _points(db, file_id, notebook_id) == []

        # 终态：指纹没变，第二次也不重试、不再调模型
        assert await service.ensure_file_points(
            file_id, notebook_id, deadline_at=_deadline()
        ) == ("no_text_layer", [])
        assert stub.calls == []
        assert (await _state(db, file_id, notebook_id))["retry_count"] == 0
    finally:
        await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_empty_result_is_empty_and_terminal_not_retried(db, chat):
    """7b：模型回空列表 → `empty`（不是 `ok`）；**不重试**，第二次 0 次新调用。"""
    user = unique_user("t_q2_fp")
    stub = chat([json.dumps({"knowledge_points": []})])
    try:
        file_id, notebook_id = await _seed_file(
            db, user_id=user, chunks=[{"content": "有正文的一块", "page": 1}]
        )
        service = FilePointsService(session_factory=db)

        assert await service.ensure_file_points(
            file_id, notebook_id, deadline_at=_deadline()
        ) == ("empty", [])
        state = await _state(db, file_id, notebook_id)
        assert state["status"] == "empty", "0 个点不是 ok"
        # 空清单不是失败，不能算进「连续失败次数」
        assert state["retry_count"] == 0
        assert await _points(db, file_id, notebook_id) == []
        calls = len(stub.calls)
        assert calls == 1

        # 终态：第二次不再提炼（同样输入同样温度，第二次大概率还是空数组）
        assert await service.ensure_file_points(
            file_id, notebook_id, deadline_at=_deadline()
        ) == ("empty", [])
        assert len(stub.calls) == calls, "empty 不该重试"
        assert (await _state(db, file_id, notebook_id))["status"] == "empty"
    finally:
        await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_failure_counts_then_gives_up_and_never_marks_ok(db, chat):
    """7：提炼两次都失败 → `gave_up`，`error_message` 有原因，状态从没变成 ok。"""
    user = unique_user("t_q2_fp")
    stub = chat([DeadlineExceeded("预算到点")])
    try:
        file_id, notebook_id = await _seed_file(
            db, user_id=user, chunks=[{"content": "有正文的一块", "page": 1}]
        )
        service = FilePointsService(session_factory=db)

        assert await service.ensure_file_points(
            file_id, notebook_id, deadline_at=_deadline()
        ) == ("failed", [])
        assert (await _state(db, file_id, notebook_id))["status"] == "failed"
        assert (await _state(db, file_id, notebook_id))["retry_count"] == 1

        assert await service.ensure_file_points(
            file_id, notebook_id, deadline_at=_deadline()
        ) == ("gave_up", [])
        state = await _state(db, file_id, notebook_id)
        assert state["status"] == "gave_up"
        assert state["retry_count"] == MAX_RETRIES
        assert "预算到点" in (state["error_message"] or "")
        assert await _points(db, file_id, notebook_id) == []

        calls = len(stub.calls)
        assert await service.ensure_file_points(
            file_id, notebook_id, deadline_at=_deadline()
        ) == ("gave_up", [])
        assert len(stub.calls) == calls, "gave_up 是终态，不许再烧调用"
    finally:
        await cleanup_user(db, user)


async def _fingerprint(db, file_id: str) -> str:
    """当前分块指纹——**调服务层那个函数**，不在这里另写一段 SQL。

    手造状态行时指纹必须与文件现状一致，否则读侧按施工单 §3.4 判「文件变了」并重提，
    造出来的那个态根本进不去判定分支。
    """
    async with db() as session:
        return await module._chunk_fingerprint(session, uuid.UUID(file_id))


async def _insert_state(db, file_id: str, notebook_id: str, **fields) -> None:
    """直接写一行状态（造「异常残留」这种服务自己造不出来的态）。"""
    payload = {
        "notebook_id": uuid.UUID(notebook_id),
        "file_id": uuid.UUID(file_id),
        "status": fields.pop("status", "ok"),
        "extracted_at": fields.pop("extracted_at", None),
        "batch_total": fields.pop("batch_total", 1),
        "batch_done": fields.pop("batch_done", 1),
        "truncated": fields.pop("truncated", False),
        "retry_count": fields.pop("retry_count", 0),
        "fingerprint": fields.pop("fingerprint", None),
        "error_message": fields.pop("error_message", None),
    }
    async with db() as session:
        await session.execute(
            text(
                """
                INSERT INTO notebook_knowledge_extractions
                    (notebook_id, file_id, status, extracted_at, batch_total,
                     batch_done, truncated, retry_count, chunks_fingerprint,
                     error_message)
                VALUES (:notebook_id, :file_id, :status, :extracted_at, :batch_total,
                        :batch_done, :truncated, :retry_count, :fingerprint,
                        :error_message)
                ON CONFLICT (notebook_id, file_id) DO UPDATE SET
                    status = EXCLUDED.status,
                    retry_count = EXCLUDED.retry_count,
                    chunks_fingerprint = EXCLUDED.chunks_fingerprint,
                    error_message = EXCLUDED.error_message
                """
            ),
            payload,
        )
        await session.commit()


@requires_db
@pytest.mark.asyncio
async def test_ok_status_with_no_rows_is_corrected_to_empty(db, chat):
    """7c：`status='ok'` 但 0 行 → 按 `empty` 处理：返回 empty、状态改正、不重试。"""
    user = unique_user("t_q2_fp")
    stub = chat([_points_payload])
    try:
        file_id, notebook_id = await _seed_file(
            db, user_id=user, chunks=[{"content": "有正文的一块", "page": 1}]
        )
        # 造出异常残留：状态写着 ok，清单一行都没有
        await _insert_state(
            db,
            file_id,
            notebook_id,
            status="ok",
            fingerprint=await _fingerprint(db, file_id),
        )
        service = FilePointsService(session_factory=db)

        # 不许返回空列表冒充成功；也不许把它当缓存命中（empty 是终态，不是成功）
        assert await service.ensure_file_points(
            file_id, notebook_id, deadline_at=_deadline()
        ) == ("empty", [])
        assert stub.calls == [], "empty 是终态，不该再花一次调用"
        # 状态被改正：以后不再走「ok 但没行」这条分支
        assert (await _state(db, file_id, notebook_id))["status"] == "empty"
        # 只读接口同样报 empty（不把残留演成成功）
        assert (await service.read_points(file_id, notebook_id))["status"] == "empty"
    finally:
        await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_ok_residue_with_used_up_retries_stays_empty(db, chat):
    """ok 但 0 行、且次数已用尽 → 仍是 `empty`（不是 gave_up：空清单不算失败）。"""
    user = unique_user("t_q2_fp")
    stub = chat([_points_payload])
    try:
        file_id, notebook_id = await _seed_file(
            db, user_id=user, chunks=[{"content": "有正文的一块", "page": 1}]
        )
        await _insert_state(
            db,
            file_id,
            notebook_id,
            status="ok",
            retry_count=MAX_RETRIES,
            fingerprint=await _fingerprint(db, file_id),
        )
        service = FilePointsService(session_factory=db)

        assert await service.ensure_file_points(
            file_id, notebook_id, deadline_at=_deadline()
        ) == ("empty", [])
        assert stub.calls == []
        assert (await _state(db, file_id, notebook_id))["status"] == "empty"
    finally:
        await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_batch_timeout_marks_failed_and_keeps_progress(db, chat):
    """某一批超时：整份记 `failed`，但已完成的批数留在 `batch_done` 上（卡片能显示进度）。"""
    user = unique_user("t_q2_fp")
    chat([_points_payload, DeadlineExceeded("第二批预算到点")])
    try:
        file_id, notebook_id = await _seed_file(
            db,
            user_id=user,
            chunks=[
                {"content": "字" * 2500, "section": 0, "heading": "第0节"},
                {"content": "字" * 2500, "section": 1, "heading": "第1节"},
            ],
        )
        service = FilePointsService(session_factory=db)

        assert await service.ensure_file_points(
            file_id, notebook_id, deadline_at=_deadline()
        ) == ("failed", [])

        state = await _state(db, file_id, notebook_id)
        assert state["status"] == "failed"
        assert state["batch_total"] == 2
        assert state["batch_done"] == 1, "第一批成功过，进度要留住"
        # 没有可用的完整清单：部分结果不许当成成功落库
        assert await _points(db, file_id, notebook_id) == []
    finally:
        await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_read_points_never_extracts(db, chat):
    """只读接口不触发提炼：没有记录时返回 `missing` 与空清单。"""
    user = unique_user("t_q2_fp")
    stub = chat([_points_payload])
    try:
        file_id, notebook_id = await _seed_file(
            db, user_id=user, chunks=[{"content": "有正文的一块", "page": 1}]
        )
        service = FilePointsService(session_factory=db)

        view = await service.read_points(file_id, notebook_id)

        assert view["status"] == "missing"
        assert view["points"] == []
        assert view["truncated"] is False
        assert stub.calls == []
        assert await _state(db, file_id, notebook_id) is None
    finally:
        await cleanup_user(db, user)


async def _replace_chunks(db, file_id: str, chunks) -> None:
    """S4 的形状：删掉旧块、换上一批新块（分块版本号也会跟着变）。"""
    async with db() as session:
        await session.execute(
            text("DELETE FROM chunks WHERE file_id = :file_id"),
            {"file_id": uuid.UUID(file_id)},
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
                    "file_id": uuid.UUID(file_id),
                    "chunk_index": index,
                    "content": chunk["content"],
                    "embedding": _one_hot(index),
                    "page": chunk.get("page"),
                    "section": chunk.get("section"),
                    "heading": chunk.get("heading"),
                },
            )
        await session.commit()


@requires_db
@pytest.mark.asyncio
async def test_zero_chunks_terminal_only_while_the_fingerprint_holds(db, chat):
    """7：0 块的终态是「这一版分块没有文字」，不是「这份文件永远没有文字」。

    判据就是指纹：0 块时它恒为 `{版本}:0:-1`，所以「确实一直是 0 块」这件事可判断。
    指纹一致 → 直接返回 `no_text_layer`、0 次模型调用；块补回来 → 指纹变了 →
    终态作废、重新提炼（下一步那条用例）。
    """
    user = unique_user("t_q2_zero")
    stub = chat(
        [
            json.dumps(
                {"knowledge_points": [{"fragment": 1, "point": "词法分析"}]},
                ensure_ascii=False,
            )
        ]
    )
    try:
        file_id, notebook_id = await _seed_file(
            db, user_id=user, chunks=[{"content": "   ", "page": 1}]
        )
        service = FilePointsService(session_factory=db)

        assert await service.ensure_file_points(
            file_id, notebook_id, deadline_at=_deadline()
        ) == ("no_text_layer", [])
        state = await _state(db, file_id, notebook_id)
        assert state["status"] == "no_text_layer"
        # 指纹照写：没有它，这条终态以后无法被证伪
        assert state["chunks_fingerprint"] == f"1:0:-1", state["chunks_fingerprint"]

        # 指纹没变：第二次 0 次模型调用、状态不动
        assert await service.ensure_file_points(
            file_id, notebook_id, deadline_at=_deadline()
        ) == ("no_text_layer", [])
        assert stub.calls == [], "0 块且指纹一致时不该花模型调用"
    finally:
        await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_new_chunks_after_no_text_layer_are_extracted_again(db, chat):
    """6（S4）：`no_text_layer` 之后块重新出现 → 点会被重新提炼出来。

    这是「读侧指纹优先于终态」唯一的可观测后果。反过来（终态优先）的话，S4 删块
    那一次写完 `no_text_layer` 就永久不再提炼——补回块也没用，而状态行看起来一切正常。
    """
    user = unique_user("t_q2_s4")
    stub = chat(
        [
            json.dumps(
                {"knowledge_points": [{"fragment": 1, "point": "词法分析"}]},
                ensure_ascii=False,
            )
        ]
    )
    try:
        file_id, notebook_id = await _seed_file(
            db, user_id=user, chunks=[{"content": "\n\t", "page": 1}]
        )
        service = FilePointsService(session_factory=db)
        assert await service.ensure_file_points(
            file_id, notebook_id, deadline_at=_deadline()
        ) == ("no_text_layer", [])
        assert stub.calls == []

        # S4：旧块整批换掉，块数从 0 变成 1（指纹 `1:0:-1` → `1:1:0`）
        await _replace_chunks(
            db, file_id, [{"content": "重构后的第1块：词法分析要构造正则", "page": 3}]
        )

        status, point_ids = await service.ensure_file_points(
            file_id, notebook_id, deadline_at=_deadline()
        )
        assert status == "ok", "指纹变了就该重提，哪怕上一次是 no_text_layer"
        assert len(point_ids) == 1
        assert len(stub.calls) == 1
        assert [row["point"] for row in await _points(db, file_id, notebook_id)] == [
            "词法分析"
        ]
        assert (await _state(db, file_id, notebook_id))["status"] == "ok"
    finally:
        await cleanup_user(db, user)


@requires_db
@pytest.mark.asyncio
async def test_rewritten_chunks_force_a_re_extraction(db, chat):
    """指纹变了就重提：`ok` 也不是免死金牌（内容重切之后旧的证据块已经不在）。

    块数不变、只有块号区间或版本号变的情形同样要能认出来——这正是指纹里带
    `chunker_version` 与 `max(chunk_index)` 的理由。
    """
    user = unique_user("t_q2_rewrite")
    first = json.dumps(
        {"knowledge_points": [{"fragment": 1, "point": "第1批的点"}]},
        ensure_ascii=False,
    )
    second = json.dumps(
        {"knowledge_points": [{"fragment": 2, "point": "第2批的点"}]},
        ensure_ascii=False,
    )
    stub = chat([first, second])
    try:
        file_id, notebook_id = await _seed_file(
            db,
            user_id=user,
            chunks=[
                {"content": "第一块：A", "page": 1},
                {"content": "第二块：B", "page": 2},
            ],
        )
        service = FilePointsService(session_factory=db)
        assert (
            await service.ensure_file_points(
                file_id, notebook_id, deadline_at=_deadline()
            )
        )[0] == "ok"
        assert len(stub.calls) == 1

        # 内容重切：块数从 2 变成 3（同一个文件不可能改内容，换块等于换了一版切法）
        await _replace_chunks(
            db,
            file_id,
            [
                {"content": "第一块：A", "page": 1},
                {"content": "第二块：B", "page": 2},
                {"content": "第三块：C", "page": 3},
            ],
        )

        assert (
            await service.ensure_file_points(
                file_id, notebook_id, deadline_at=_deadline()
            )
        )[0] == "ok"
        assert len(stub.calls) == 2, "指纹变了必须重提，不能拿旧清单当缓存命中"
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

    assert len(points) == 6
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
def test_batch_limit_counts_answered_fragments_not_batch_chunks():
    """上限的分子是「模型答到的片段数」，不是「本批块数」。

    10 块的批里模型只答了 3 个片段、每片段 4 条候选 → 上限按 **3** 算（2×3=6），
    不是按 10 算（2×10=20）。按块数算会让「只答了 3 个片段却留 20 个点」成立，
    每片段 6.7 个，与 prompt 的「每片段最多 2 个」直接冲突。

    这条钉的是实现与注释的分叉：注释曾经写「本批实际片段数」，读起来像块数。
    """
    chunks = [_chunk(index, page=index + 1) for index in range(10)]
    # 只答 3 个片段（fragment 1..3），每片段 4 条候选
    payload = _payload(
        *[(fragment, f"考点{fragment}-{slot}") for fragment in (1, 2, 3) for slot in range(4)]
    )

    points = module._normalize_file_points(payload, chunks)

    assert len(points) == 6, "按答到的 3 个片段算，不是按 10 块算"
    # 每片段各留 2 条（轮流取），证实「每片段 2 个」这条约束真的生效
    assert [point["point"] for point in points] == [
        "考点1-0", "考点2-0", "考点3-0", "考点1-1", "考点2-1", "考点3-1",
    ]


@pytest.mark.unit
def test_single_fragment_batch_caps_at_two():
    """单片段批的上限是 2（不是旧的 6）——这是本改动唯一会让点数下降的形状。"""
    chunks = [_chunk(0, page=1)]
    payload = _payload(*[(1, f"考点{slot}") for slot in range(4)])

    points = module._normalize_file_points(payload, chunks)

    assert len(points) == 2


@pytest.mark.unit
def test_points_per_file_cap_is_forty():
    """每文件上限 40 是常量，且小于「10 批 × 每批上限」的理论上限（多出来的只是行数）。"""
    assert POINTS_PER_FILE == 40
    assert POINTS_PER_FILE < MAX_BATCHES * POINTS_PER_BATCH_MAX


@pytest.mark.unit
def test_batch_limit_scales_with_fragments():
    """批级上限按片段数算：3 个片段 → 6；10 个片段 → 20（封顶），不是两种都写死 6。"""
    # 3 个片段、每片段 4 条候选（模型超额）→ 上限 2×3=6
    small = [_chunk(index, page=index + 1) for index in range(3)]
    many = _payload(*[(index + 1, f"考点{index}-{slot}") for index in range(3) for slot in range(4)])
    assert len(module._normalize_file_points(many, small)) == 6

    # 10 个片段、每片段 4 条候选 → 上限 2×10=20（正是 POINTS_PER_BATCH_MAX）
    big = [_chunk(index, page=index + 1) for index in range(10)]
    huge = _payload(*[(index + 1, f"考点{index}-{slot}") for index in range(10) for slot in range(4)])
    assert len(module._normalize_file_points(huge, big)) == POINTS_PER_BATCH_MAX
    assert POINTS_PER_FRAGMENT * 10 == POINTS_PER_BATCH_MAX


# ==========================================================================
# 7. 唯一键：`(notebook_id, point_key)` —— 库层判据
# ==========================================================================


@requires_db
@pytest.mark.asyncio
async def test_unique_key_merges_same_normalized_name_in_one_notebook(db):
    """**库层的判据**：同一本笔记本里归一化同名只允许一行，跨笔记本各留一行。

    P1 之前这里是 `(file_id, section_key, point_key)`（带节号，跨节不合并）。升到
    笔记本级之后，唯一键变成 `(notebook_id, point_key)`：同名就是同一概念，
    「React」与「ReAct」合并成一行并由 `aliases` 留痕。这条用例直接打表，不经服务——
    它钉的是约束本身，将来谁改了唯一键，这里第一个红。
    """
    user = unique_user("t_q2_uq")
    try:
        _, notebook_id = await _seed_file(
            db, user_id=user, chunks=[{"content": "有正文", "page": 1}]
        )
        other_notebook = await _seed_notebook(db, user, title="另一门课")

        async def insert(notebook: str, name: str) -> None:
            async with db() as session:
                await session.execute(
                    text(
                        """
                        INSERT INTO notebook_knowledge_points
                            (id, notebook_id, point_key, name, aliases, created_at)
                        VALUES (:id, :notebook_id, :key, :name, '[]'::jsonb, now())
                        """
                    ),
                    {
                        "id": uuid.uuid4(),
                        "notebook_id": uuid.UUID(notebook),
                        "key": module._point_key(name),
                        "name": name,
                    },
                )
                await session.commit()

        await insert(notebook_id, "React")
        # `ReAct` 归一化后同键 → 撞唯一键（同一本笔记本里只许有一个「React」）
        with pytest.raises(IntegrityError):
            await insert(notebook_id, "ReAct")
        rows = await fetch_all(
            db,
            "SELECT name FROM notebook_knowledge_points WHERE notebook_id = :notebook_id",
            {"notebook_id": uuid.UUID(notebook_id)},
        )
        assert [row["name"] for row in rows] == ["React"]

        # 另一本笔记本：同一个概念各有一条，互不相认
        await insert(other_notebook, "React")
        assert (
            len(
                await fetch_all(
                    db,
                    "SELECT 1 FROM notebook_knowledge_points WHERE notebook_id = :n",
                    {"n": uuid.UUID(other_notebook)},
                )
            )
            == 1
        )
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
        narrow, narrow_notebook = await _seed_file(
            db, user_id=user, chunks=two_batches
        )
        service = FilePointsService(session_factory=db)

        # 方向一：整份的预算比每批的 120s 更紧 → 每批必须按整份的来，不是 now+120
        overall = clock.monotonic() + 5
        await service.ensure_file_points(narrow, narrow_notebook, deadline_at=overall)
        assert [call["stage"] for call in stub.calls] == [
            module.EXTRACT_STAGE,
            module.EXTRACT_STAGE,
        ]
        for call in stub.calls:
            assert call["deadline_at"] == pytest.approx(overall, abs=1e-6)

        # 方向二：整份很宽 → 每批必须在 now+120 处收敛（不然一批能吃到整份的预算）
        stub.calls.clear()
        wide, wide_notebook = await _seed_file(db, user_id=user, chunks=two_batches)
        started = clock.monotonic()
        await service.ensure_file_points(
            wide, wide_notebook, deadline_at=started + 10_000
        )
        assert len(stub.calls) == 2
        for call in stub.calls:
            assert call["deadline_at"] <= started + BATCH_BUDGET_S + 1.0
            assert call["deadline_at"] >= started
    finally:
        await cleanup_user(db, user)
