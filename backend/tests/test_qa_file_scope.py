"""问答的「只在这些资料里检索」（`file_ids`）：范围、越权、试卷名单。

为什么单独一个文件：这是**一条数据边界**，不是一次检索优化。契约有三条要钉住：

1. 省略 / null / 空数组同义（= 全部已启用资料），与出题那边的 `file_ids` 同一份
   契约，所以同一个勾选结果能喂给两条链路；
2. 非空的每一份资料必须属于本笔记本、属于当前用户、且已启用，否则 404——
   前端勾选器是体验，不是安全边界；
3. 范围一路窄到底：预检索、补搜、试卷名单（`read_document` 的候选项）都用它。

测试 seam 与 tests/test_chat_stream.py 相同：LLM / 检索 / 笔记本归属 / 消息仓储
换成 tests/chat_test_utils.py 的替身，图是真的 build_graph()。真实 SQL 与真实
归属判定另用 tests/test_qa_file_scope.py 末尾的 integration 用例（真 PostgreSQL）。

运行：
    cd backend
    .venv\\Scripts\\python.exe -m pytest tests/test_qa_file_scope.py -v
"""

from __future__ import annotations

import asyncio
import json
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from agent import nodes as nodes_mod
from main import app
from notebook_test_utils import (
    cleanup_user,
    make_db,
    requires_db,
    unique_user,
)
from services.chat_service import ChatRepository, ChatTurn, prepare
from services.notebook_service import NotebookService

from chat_test_utils import (
    FakeIngestion,
    FakePreferenceStore,
    FakeRedis,
    headers_for,
    parse_sse,
)
from test_chat_stream import Deps

# 固定 UUID：可读、且与真实库里的 id 同形（真实仓储会把非 UUID 直接判成不存在）
A = "11111111-1111-4111-8111-111111111111"
B = "22222222-2222-4222-8222-222222222222"
C = "33333333-3333-4333-8333-333333333333"
MIDTERM = "44444444-4444-4444-8444-444444444444"
FINAL = "55555555-5555-4555-8555-555555555555"
STRANGER = "99999999-9999-4999-8999-999999999999"

# 每份课件一段切片：标题 + 正文都不含别的文件的名字，断言才能定位到具体文件
MATERIALS = {
    A: ("讲义 A", "A 的原文：时间片轮转让每个进程轮流使用 CPU"),
    B: ("讲义 B", "B 的原文：进程调度的目标是公平与吞吐"),
    C: ("讲义 C", "C 的原文：死锁需要四个条件同时成立"),
}


@pytest.fixture
def client() -> TestClient:
    return TestClient(app)


@pytest.fixture
def redis(monkeypatch):
    from storage import redis_client as redis_module

    fake = FakeRedis()
    monkeypatch.setattr(redis_module, "redis_client", fake)
    return fake


@pytest.fixture
def deps(monkeypatch) -> Deps:
    return Deps(monkeypatch)


# --------------------------------------------------------------------------
# 造数与断言辅助
# --------------------------------------------------------------------------


def _seed_materials(deps: Deps, notebook_id: str) -> None:
    """铺三份课件：既进「可用资料」（判归属），也进检索结果（判范围）。"""
    for file_id, (title, content) in MATERIALS.items():
        deps.repository.seed_file(notebook_id, file_id)
        deps.ingestion.seed(
            notebook_id,
            [
                {
                    "doc_title": title,
                    "chunk_index": 0,
                    "score": 0.9,
                    "content": content,
                    "file_id": file_id,
                    "page_number": 1,
                }
            ],
        )


def _seed_exam(deps: Deps, notebook_id: str, file_id: str, title: str) -> None:
    deps.repository.seed_file(notebook_id, file_id, category="exam")
    deps.ingestion.seed_exams(
        notebook_id,
        [{"file_id": file_id, "title": title, "doc_type": "pdf", "segment_count": 0}],
    )


def _ask(client: TestClient, notebook_id: str, **body):
    """发一轮流式对话。body 里的 file_ids 会**原样**进请求体（含空数组）。"""
    return client.post(
        f"/api/notebooks/{notebook_id}/chat/stream",
        json={"message": "讲讲时间片轮转", "learning_path": "C", **body},
        headers=headers_for("alice"),
    )


def _sources(frames: list[dict]) -> list[dict]:
    """最后一条 sources 帧的内容（预检索与补搜都发同一形状的帧）。"""
    for frame in reversed(frames):
        if frame.get("type") == "sources":
            return frame["sources"]
    raise AssertionError(f"这一轮没有 sources 帧：{frames}")


def _titles(frames: list[dict]) -> set[str]:
    return {source["doc_title"] for source in _sources(frames)}


def _all_prompts(deps: Deps) -> str:
    """发给模型的全部正文拼起来：越权/越界内容真正会泄露的地方就在这里。"""
    return "\n".join(deps.llm.prompts())


# --------------------------------------------------------------------------
# 1-3：省略 / 两个 id / 空数组
# --------------------------------------------------------------------------


def test_omitted_file_ids_searches_the_whole_notebook(client, redis, deps):
    """验收 1：省略 file_ids = 不限定（回归，与改动前一致）。"""
    notebook_id = deps.notebook()
    _seed_materials(deps, notebook_id)

    frames = parse_sse(_ask(client, notebook_id).text)

    assert _titles(frames) == {"讲义 A", "讲义 B", "讲义 C"}
    # 这一轮真的跑完了（不是中途 404/500 后的空帧）
    assert any(frame.get("type") == "done" for frame in frames)


def test_two_file_ids_scope_the_retrieval_and_hide_the_third(client, redis, deps):
    """验收 2：传 2 个 id，只在这两份里检索，第三份一处都不许出现。"""
    notebook_id = deps.notebook()
    _seed_materials(deps, notebook_id)

    frames = parse_sse(_ask(client, notebook_id, file_ids=[A, B]).text)

    assert {source["file_id"] for source in _sources(frames)} == {A, B}
    # 标题不在还不够：第三份的正文也不许进回答、不许进 prompt
    assert "C 的原文" not in _all_prompts(deps)
    assert _all_prompts(deps).count("A 的原文") >= 1


def test_empty_file_ids_behaves_like_omitted(client, redis, deps):
    """验收 3：空数组与 null 都等同省略（同义只留一层语义，不会读成「空范围」）。"""
    notebook_id = deps.notebook()
    _seed_materials(deps, notebook_id)

    empty = parse_sse(_ask(client, notebook_id, file_ids=[]).text)
    null = parse_sse(_ask(client, notebook_id, file_ids=None).text)

    assert _titles(empty) == {"讲义 A", "讲义 B", "讲义 C"}
    assert _titles(null) == {"讲义 A", "讲义 B", "讲义 C"}


# --------------------------------------------------------------------------
# 4：越权
# --------------------------------------------------------------------------


def test_foreign_file_id_is_404_and_leaks_nothing(client, redis, deps):
    """验收 4：别人的资料 id → 404，且内容不进模型、不回给调用方。"""
    notebook_id = deps.notebook()
    _seed_materials(deps, notebook_id)

    # 别人的笔记本里的那份资料
    other_notebook = deps.notebook("bob")
    deps.repository.seed_file(other_notebook, STRANGER)
    deps.ingestion.seed(
        other_notebook,
        [
            {
                "doc_title": "别人的机密讲义",
                "chunk_index": 0,
                "score": 0.99,
                "content": "别人的机密原文",
                "file_id": STRANGER,
                "page_number": 1,
            }
        ],
    )

    resp = _ask(client, notebook_id, file_ids=[A, STRANGER])

    assert resp.status_code == 404
    assert "机密" not in resp.text
    # 一个模型调用都没发生：拒绝发生在开流之前，不是「查完了再说没权限」
    assert deps.llm.requests == []


def test_disabled_or_unknown_file_id_is_404(client, redis, deps):
    """验收 4 的另外两种越界：自己笔记本里被停用的资料、根本不存在的 id。

    与上一条配对存在：上一条证明「别人的」被拒，这条证明拒绝不是「一律 404」。
    """
    notebook_id = deps.notebook()
    _seed_materials(deps, notebook_id)
    deps.repository.seed_file(notebook_id, STRANGER, is_enabled=False)

    disabled = _ask(client, notebook_id, file_ids=[A, STRANGER])
    unknown = _ask(client, notebook_id, file_ids=["not-a-uuid"])

    assert disabled.status_code == 404
    assert unknown.status_code == 404
    assert deps.llm.requests == []


def test_own_ids_pass_the_same_guard(client, redis, deps):
    """上两条的对照组：自己的、已启用的 id 不会被这道闸门拦住。"""
    notebook_id = deps.notebook()
    _seed_materials(deps, notebook_id)

    resp = _ask(client, notebook_id, file_ids=[A])

    assert resp.status_code == 200


# --------------------------------------------------------------------------
# 5：试卷
# --------------------------------------------------------------------------


def test_exam_id_is_accepted_but_adds_no_evidence(client, redis, deps):
    """验收 5：试卷 id 合法（不 404），但它没有切片，因此不贡献任何证据。

    与「传课件 id 会拿到证据」配对：证明这里返回空是因为范围里只有试卷，
    不是因为检索被整个跳过了。
    """
    notebook_id = deps.notebook()
    _seed_materials(deps, notebook_id)
    _seed_exam(deps, notebook_id, MIDTERM, "期中卷")

    only_exam = parse_sse(_ask(client, notebook_id, file_ids=[MIDTERM]).text)
    with_material = parse_sse(_ask(client, notebook_id, file_ids=[MIDTERM, C]).text)

    assert _sources(only_exam) == []
    assert _titles(with_material) == {"讲义 C"}


# --------------------------------------------------------------------------
# 6：试卷名单跟着范围走
# --------------------------------------------------------------------------


def test_exam_list_is_complete_without_scope(client, redis, deps):
    """不设范围时两份试卷名单都在 prompt 里（回归：改动前就是这样）。"""
    notebook_id = deps.notebook()
    _seed_materials(deps, notebook_id)
    _seed_exam(deps, notebook_id, MIDTERM, "期中卷")
    _seed_exam(deps, notebook_id, FINAL, "期末卷")

    _ask(client, notebook_id)

    prompt = deps.llm.compose_requests()[-1]["messages"][-1]["content"]
    assert "期中卷" in prompt and "期末卷" in prompt


def test_exam_list_follows_the_scope(client, redis, deps):
    """验收 6：只勾了期中卷，prompt 里就不该出现期末卷这个名字。

    「只在这些资料里问」也包括「别把别的卷子的名单塞进 prompt 让模型去读」——
    名单本身就是一次信息泄露。
    """
    notebook_id = deps.notebook()
    _seed_materials(deps, notebook_id)
    _seed_exam(deps, notebook_id, MIDTERM, "期中卷")
    _seed_exam(deps, notebook_id, FINAL, "期末卷")

    _ask(client, notebook_id, file_ids=[A, MIDTERM])

    prompt = deps.llm.compose_requests()[-1]["messages"][-1]["content"]
    assert "期中卷" in prompt
    assert "期末卷" not in prompt
    # 只勾了 A：另一份课件的正文也不在
    assert "B 的原文" not in prompt


# --------------------------------------------------------------------------
# 补搜：范围一路窄到底
# --------------------------------------------------------------------------


def _tool_state(**overrides) -> dict:
    state = {
        "user_id": "alice",
        "notebook_id": "nb-1",
        "learning_path": "C",
        "messages": [],
        "retrieved_context": [
            {"number": 1, "doc_title": "讲义 A", "page_number": 1, "content": "A 的原文"}
        ],
        "knowledge_points": [],
        "understanding_gaps": [],
        "exam_points": [],
        "selected_tools": [],
        "tool_results": [],
        "preference_snapshot": "",
        "final_response": "",
        "retry_count": 0,
        "pending_tool_calls": [
            {
                "id": "c1",
                "name": "search_evidence",
                "arguments": json.dumps({"query": "换个说法再搜"}),
            }
        ],
        "tool_messages": [],
        "search_count": 0,
        "tool_rounds": 0,
        "force_final": False,
        "draft_text": "",
        "invalid_citations": [],
    }
    state.update(overrides)
    return state


def test_extra_search_keeps_the_scope(monkeypatch):
    """模型自己再搜一次也越不过这道边界：补搜收到与预检索相同的 file_ids。

    同时证明「C 没进来」是范围挡的，不是它本来就查不到：同一批结果里 A 的新片段
    照常补进来了。
    """
    ingestion = FakeIngestion()
    ingestion.seed(
        "nb-1",
        [
            {
                "doc_title": "讲义 A",
                "chunk_index": 1,
                "score": 0.85,
                "content": "A 的第二段原文",
                "file_id": A,
                "page_number": 2,
            },
            {
                "doc_title": "讲义 C",
                "chunk_index": 0,
                "score": 0.8,
                "content": "C 的原文",
                "file_id": C,
                "page_number": 2,
            },
        ],
    )
    monkeypatch.setattr(nodes_mod, "_ingestion", ingestion)

    out = asyncio.run(nodes_mod.execute_tools_node(_tool_state(file_ids=[A])))

    assert ingestion.calls[-1]["file_ids"] == [A]
    contents = [row["content"] for row in out["retrieved_context"]]
    assert "A 的第二段原文" in contents
    assert "C 的原文" not in contents


def test_extra_search_without_scope_stays_unlimited(monkeypatch):
    """对照组：没有范围时补搜仍是 None（不限定），与改动前一致。"""
    ingestion = FakeIngestion()
    monkeypatch.setattr(nodes_mod, "_ingestion", ingestion)

    asyncio.run(nodes_mod.execute_tools_node(_tool_state()))

    assert ingestion.calls[-1]["file_ids"] is None


# --------------------------------------------------------------------------
# 重新生成：同一句话，同一份范围
# --------------------------------------------------------------------------


def test_regenerate_keeps_the_requested_scope(client, redis, deps):
    """重新生成时后端仍按请求里的 file_ids 收窄（范围由客户端带回来）。

    为什么这条必须在后端：前端记不住范围时（刷新后）后端至少要如实执行它收到的
    范围；「沿用上一条」这件事一半在前端（同一会话里记在提问上），另一半就是
    `prepare` 在 regenerate 分支之前就把 file_ids 校验好、且不被提问替换冲掉。
    """
    notebook_id = deps.notebook()
    _seed_materials(deps, notebook_id)
    deps.repository.seed_history(notebook_id, [("user", "讲讲时间片轮转")])

    resp = client.post(
        f"/api/notebooks/{notebook_id}/chat/stream",
        json={
            "message": "讲讲时间片轮转",
            "learning_path": "C",
            "regenerate": True,
            "file_ids": [A],
        },
        headers=headers_for("alice"),
    )

    frames = parse_sse(resp.text)
    assert _titles(frames) == {"讲义 A"}


def test_regenerate_rejects_a_foreign_scope(client, redis, deps):
    """重新生成不是越权的后门：校验在 regenerate 分支之前，同样 404。"""
    notebook_id = deps.notebook()
    _seed_materials(deps, notebook_id)
    deps.repository.seed_history(notebook_id, [("user", "讲讲时间片轮转")])
    deps.repository.seed_file(deps.notebook("bob"), STRANGER)

    resp = client.post(
        f"/api/notebooks/{notebook_id}/chat/stream",
        json={
            "message": "讲讲时间片轮转",
            "learning_path": "C",
            "regenerate": True,
            "file_ids": [STRANGER],
        },
        headers=headers_for("alice"),
    )

    assert resp.status_code == 404
    assert deps.llm.requests == []


# --------------------------------------------------------------------------
# 真实 SQL 与真实归属：integration
# --------------------------------------------------------------------------

DIM = 2048


def _one_hot(index: int) -> str:
    vector = [0.0] * DIM
    vector[index] = 1.0
    return "[" + ",".join(repr(value) for value in vector) + "]"


async def _seed_file(
    db,
    *,
    user_id: str,
    notebook_id: str,
    filename: str,
    category: str = "material",
    enabled: bool = True,
) -> str:
    """建一条 files + notebook_files，返回 file_id（判归属只需要这两张表）。"""
    file_id = uuid.uuid4()
    async with db() as session:
        await session.execute(
            text(
                "INSERT INTO files "
                "(id, user_id, sha256, original_filename, doc_type, category, "
                " file_path, size, created_at) "
                "VALUES (:id, :user_id, :sha256, :filename, 'pdf', :category, "
                "        '/tmp/qa-file-scope.pdf', 1, now() AT TIME ZONE 'UTC')"
            ),
            {
                "id": file_id,
                "user_id": user_id,
                "sha256": uuid.uuid4().hex + uuid.uuid4().hex,
                "filename": filename,
                "category": category,
            },
        )
        await session.execute(
            text(
                "INSERT INTO notebook_files "
                "(id, notebook_id, file_id, display_name, is_enabled, added_at) "
                "VALUES (:id, :notebook_id, :file_id, NULL, :enabled, "
                "        now() AT TIME ZONE 'UTC')"
            ),
            {
                "id": uuid.uuid4(),
                "notebook_id": uuid.UUID(str(notebook_id)),
                "file_id": file_id,
                "enabled": enabled,
            },
        )
        # 一份向量，证明「检索能查到」与「范围里有没有它」是两件事
        await session.execute(
            text(
                "INSERT INTO chunks "
                "(id, file_id, chunk_index, content, embedding, page_number, created_at) "
                "VALUES (:id, :file_id, 0, :content, CAST(:embedding AS vector), 1, "
                "        now() AT TIME ZONE 'UTC')"
            ),
            {
                "id": uuid.uuid4(),
                "file_id": file_id,
                "content": f"{filename} 的正文",
                "embedding": _one_hot(0),
            },
        )
        await session.commit()
    return str(file_id)


async def _seed_notebook(db, user_id: str, title: str) -> uuid.UUID:
    notebook_id = uuid.uuid4()
    async with db() as session:
        await session.execute(
            text(
                "INSERT INTO notebooks (id, user_id, title, created_at, updated_at) "
                "VALUES (:id, :user_id, :title, now() AT TIME ZONE 'UTC', "
                "        now() AT TIME ZONE 'UTC')"
            ),
            {"id": notebook_id, "user_id": user_id, "title": title},
        )
        await session.commit()
    return notebook_id


@requires_db
@pytest.mark.asyncio
async def test_eligible_file_ids_keeps_only_owned_enabled_files():
    """验收 4 的真实 SQL：别人的 / 停用的 / 不存在的都回不来，试卷回得来。"""
    user = unique_user("t_scope")
    other_user = unique_user("t_scope_other")
    async with make_db() as db:
        try:
            mine = await _seed_notebook(db, user, "我的本")
            theirs = await _seed_notebook(db, other_user, "别人的本")
            own = await _seed_file(db, user_id=user, notebook_id=str(mine), filename="我的课件.pdf")
            exam = await _seed_file(
                db,
                user_id=user,
                notebook_id=str(mine),
                filename="我的期中卷.pdf",
                category="exam",
            )
            off = await _seed_file(
                db,
                user_id=user,
                notebook_id=str(mine),
                filename="停用的课件.pdf",
                enabled=False,
            )
            stranger = await _seed_file(
                db, user_id=other_user, notebook_id=str(theirs), filename="别人的课件.pdf"
            )

            repo = ChatRepository(session_factory=db)
            got = await repo.eligible_file_ids(
                str(mine), user, [own, exam, off, stranger, "not-a-uuid"]
            )

            assert set(got) == {own, exam}
        finally:
            await cleanup_user(db, user)
            await cleanup_user(db, other_user)


@requires_db
@pytest.mark.asyncio
async def test_prepare_rejects_foreign_ids_and_normalizes_empty():
    """验收 1/3/4 走完整用例路径：空 → None，别人的 → 404，自己的原样保留。"""
    from exceptions import NotFoundException

    user = unique_user("t_scope_prep")
    other_user = unique_user("t_scope_prep_other")
    async with make_db() as db:
        try:
            mine = await _seed_notebook(db, user, "我的本")
            theirs = await _seed_notebook(db, other_user, "别人的本")
            own = await _seed_file(db, user_id=user, notebook_id=str(mine), filename="我的课件.pdf")
            stranger = await _seed_file(
                db, user_id=other_user, notebook_id=str(theirs), filename="别人的课件.pdf"
            )

            repo = ChatRepository(session_factory=db)
            notebooks = NotebookService(session_factory=db)
            preferences = FakePreferenceStore()

            async def prepare_with(file_ids):
                return await prepare(
                    ChatTurn(
                        user_id=user,
                        notebook_id=str(mine),
                        message="只在这份里问",
                        file_ids=file_ids,
                    ),
                    repository=repo,
                    notebooks=notebooks,
                    preferences=preferences,
                )

            assert (await prepare_with(None)).file_ids is None
            assert (await prepare_with([])).file_ids is None
            assert (await prepare_with([own])).file_ids == [own]

            with pytest.raises(NotFoundException):
                await prepare_with([stranger])
        finally:
            await cleanup_user(db, user)
            await cleanup_user(db, other_user)


@requires_db
@pytest.mark.asyncio
async def test_resolve_file_scope_does_not_leak_which_id_was_wrong():
    """404 的正文不带 id：回显哪个 id 有问题，接口就成了「这个 id 存不存在」的探测面。"""
    # 局部 import：这个函数是改动引入的，模块级导入会让整个文件在改动之前收集失败，
    # 红→绿就只剩「ImportError」一条证据
    from services.chat_service import _resolve_file_scope

    from exceptions import NotFoundException

    user = unique_user("t_scope_msg")
    other_user = unique_user("t_scope_msg_other")
    async with make_db() as db:
        try:
            mine = await _seed_notebook(db, user, "我的本")
            theirs = await _seed_notebook(db, other_user, "别人的本")
            own = await _seed_file(db, user_id=user, notebook_id=str(mine), filename="我的课件.pdf")
            stranger = await _seed_file(
                db, user_id=other_user, notebook_id=str(theirs), filename="别人的课件.pdf"
            )

            repo = ChatRepository(session_factory=db)
            with pytest.raises(NotFoundException) as caught:
                await _resolve_file_scope(repo, str(mine), user, [own, stranger])

            assert stranger not in str(caught.value)
        finally:
            await cleanup_user(db, user)
            await cleanup_user(db, other_user)
