"""对话上下文与消息持久化（ADR-001 方案 B）：纯内存那批。

只依赖内存替身：假 LLM、内存仓储、假笔记本服务，**不连 PostgreSQL / Redis**。
真库那批（重启后历史仍在、检索按笔记本隔离、迁移幂等）在
tests/test_chat_history_db.py，由 `pytest -m integration` 单独跑；两边共享的
装配在 tests/chat_history_fixtures.py，通用夹具在 tests/conftest.py。

三组断言，从便宜到贵（这一文件覆盖前两组）：

1. **多轮上下文**：第二轮请求里必须能看到上一轮的 user 与 assistant 各一条——
   用假 LLM 断言它实际收到的 messages，而不是断言我们自己拼的列表。
2. **token 预算**：历史超预算时截断，但至少保留最近 4 条；单条超长也不能被
   切成 0 条。

运行：
    cd backend
    .venv\\Scripts\\python.exe -m pytest tests/test_chat_history_unit.py -v
"""

import asyncio
from datetime import datetime

import pytest

from agent.graph import build_graph, graph as default_graph
from chat_history_fixtures import (
    ExplodingGraph,
    RecordingGraph,
    chat_once,
    deps,
)
from chat_test_utils import FIXED_ANSWER, headers_for, parse_sse
from modules.chat import service as chat_service


async def _drain_background() -> None:
    """等中断写库的后台任务跑完（取消语境里只能事后等）。"""
    from agent.runner import drain_background_writes

    await drain_background_writes()


# 纯内存用例：不碰真库，默认 `pytest` 就会跑
pytestmark = pytest.mark.unit


# --------------------------------------------------------------------------
# 1. 验收 1：第二轮能看到上一轮的 user 与 assistant
# --------------------------------------------------------------------------


def test_second_round_sees_previous_user_and_assistant(api_client, deps):
    """同一笔记本追问：给模型的 messages 里要有上一轮两个角色各一条。"""
    notebook_id = deps.notebook()
    first_question = "第一问：时间片轮转是什么？"
    second_question = "第二问：那它和优先级调度怎么选？"

    first = api_client.post(
        f"/api/notebooks/{notebook_id}/chat",
        json={"message": first_question},
        headers=headers_for("alice"),
    )
    assert first.status_code == 200, first.text
    # 会话层已合并：响应 / done 帧里的 id 就是笔记本 id，没有第二个 id
    assert first.json()["notebook_id"] == notebook_id

    second = api_client.post(
        f"/api/notebooks/{notebook_id}/chat",
        json={"message": second_question},
        headers=headers_for("alice"),
    )
    assert second.status_code == 200, second.text
    assert second.json()["notebook_id"] == notebook_id

    # 断言的是假 LLM 在第二轮真的收到了什么
    compose_request = deps.llm.compose_requests()[-1]
    messages = compose_request["messages"]

    assert [m["role"] for m in messages] == ["user", "assistant", "user"]
    assert first_question in messages[0]["content"]
    assert messages[1]["content"] == FIXED_ANSWER
    # 本轮问题在最后一条里（compose 把它包进整合提示词，历史消息则原样透传）
    assert second_question in messages[2]["content"]


def test_messages_are_persisted_with_role_and_sources(api_client, deps):
    """一轮对话两行 messages；assistant 行带 sources；last_message_at 跟着推进。"""
    notebook_id = deps.notebook()
    deps.ingestion.seed(
        notebook_id,
        [
            {
                "number": 1,
                "doc_title": "操作系统",
                "chunk_index": 0,
                "score": 0.9,
                "content": "时间片轮转",
                "file_id": "file-op-sys",
                "page_number": 3,
            }
        ],
    )

    resp = api_client.post(
        f"/api/notebooks/{notebook_id}/chat",
        json={"message": "时间片"},
        headers=headers_for("alice"),
    )
    assert resp.status_code == 200, resp.text
    rows = deps.repository.rows(notebook_id)

    assert [(row["role"], row["content"]) for row in rows] == [
        ("user", "时间片"),
        ("assistant", FIXED_ANSWER),
    ]
    assert rows[1]["sources"] == [
        {
            "number": 1,
            "doc_title": "操作系统",
            "chunk_index": 0,
            "score": 0.9,
            "content": "时间片轮转",
            # 原文定位字段随帧落库：回看历史会话也能点回原文件的那一页
            "file_id": "file-op-sys",
            "page_number": 3,
        }
    ]
    assert rows[0]["sources"] is None
    # 聊天只推进 last_message_at（不建会话行、不动 updated_at）
    assert deps.repository.last_message_at[notebook_id] >= rows[1]["created_at"]


# --------------------------------------------------------------------------
# 2. 验收 2：token 预算截断，但至少保留最近 4 条
# --------------------------------------------------------------------------


def test_select_recent_keeps_floor_when_budget_is_tight():
    history = [
        {"role": "user" if index % 2 == 0 else "assistant", "content": f"第{index}条" * 50}
        for index in range(10)
    ]

    selected = chat_service.select_recent(history, max_tokens=10, min_messages=4)

    assert len(selected) == 4
    assert selected == history[-4:]


def test_select_recent_keeps_everything_within_budget():
    history = [{"role": "user", "content": "短"} for _ in range(6)]

    selected = chat_service.select_recent(history, max_tokens=100_000, min_messages=4)

    assert selected == history


def test_single_huge_message_never_truncates_to_zero():
    """单条就超预算时仍保留最近 4 条：否则模型当场失忆。"""
    history = [
        {"role": "user", "content": "长" * 20_000},
        {"role": "assistant", "content": "也长" * 10_000},
        {"role": "user", "content": "还是长" * 10_000},
        {"role": "assistant", "content": "继续长" * 10_000},
    ]

    selected = chat_service.select_recent(history, max_tokens=100, min_messages=4)

    assert selected == history


def test_request_uses_truncated_history(api_client, deps, monkeypatch):
    """真打一次请求：漫出预算的历史只把最近 4 条喂进图。"""
    notebook_id = deps.notebook()
    recorder = RecordingGraph()
    import modules.chat.api as chat_module

    # 铺 10 条长历史（直接写仓储，省掉 10 轮跑图的成本）
    deps.repository.seed_history(
        notebook_id,
        [
            ("user" if index % 2 == 0 else "assistant", f"第{index}条" * 900)
            for index in range(10)
        ],
    )

    monkeypatch.setattr(chat_module, "graph", recorder)
    resp = api_client.post(
        f"/api/notebooks/{notebook_id}/chat",
        json={"message": "最新一问"},
        headers=headers_for("alice"),
    )

    assert resp.status_code == 200, resp.text
    state_messages = recorder.states[0]["messages"]
    # 4 条历史 + 本轮提问
    assert len(state_messages) == 5
    assert state_messages[0].content.startswith("第6条")
    assert state_messages[-1].content == "最新一问"


def test_estimate_tokens_counts_cjk_and_ascii_differently():
    # 中文按 1 token/字，英文按 4 字符/token，两者都加上固定开销
    assert chat_service.estimate_tokens("中文五个字") == 5 + chat_service.MESSAGE_TOKEN_OVERHEAD
    assert chat_service.estimate_tokens("abcdefgh") == 2 + chat_service.MESSAGE_TOKEN_OVERHEAD
    assert chat_service.estimate_tokens("") == 0


# --------------------------------------------------------------------------
# 历史会话读取（左侧栏 + 切换会话回填）
# --------------------------------------------------------------------------


def test_notebook_messages_include_sources(api_client, deps):
    """GET /notebooks/{id}/messages：assistant 行带回 sources（原文定位要靠它）。"""
    notebook_id = deps.notebook()
    deps.ingestion.seed(
        notebook_id,
        [{"doc_title": "操作系统", "chunk_index": 0, "score": 0.9, "content": "时间片轮转"}],
    )
    headers = headers_for("alice")

    api_client.post(
        f"/api/notebooks/{notebook_id}/chat", json={"message": "时间片"}, headers=headers
    )

    resp = api_client.get(
        f"/api/notebooks/{notebook_id}/messages",
        headers=headers,
    )

    assert resp.status_code == 200, resp.text
    messages = resp.json()["messages"]
    assert [row["role"] for row in messages] == ["user", "assistant"]
    assert messages[0]["content"] == "时间片"
    assert messages[0]["sources"] is None
    assert messages[1]["content"] == FIXED_ANSWER
    assert messages[1]["sources"][0]["doc_title"] == "操作系统"


def test_messages_of_foreign_notebook_are_404(api_client, deps):
    """别人的笔记本：读历史与别人的笔记本同形——都是 404，不给 403 分叉。"""
    other = deps.notebook("bob")

    resp = api_client.get(
        f"/api/notebooks/{other}/messages", headers=headers_for("alice")
    )

    assert resp.status_code == 404
    assert resp.json()["code"] == 404


# --------------------------------------------------------------------------
# 整轮一次入库：会话与两条消息只在流正常结束后写（A1）
# --------------------------------------------------------------------------


def test_turn_is_written_only_after_stream_ends(api_client, deps):
    """流跑完才有 messages 2 行，且 user 在前；done 帧只回 notebook_id。"""
    notebook_id = deps.notebook()

    resp = api_client.post(
        f"/api/notebooks/{notebook_id}/chat/stream",
        json={"message": "第一问"},
        headers=headers_for("alice"),
    )
    assert resp.status_code == 200, resp.text

    done = [frame for frame in parse_sse(resp.text) if frame["type"] == "done"]
    assert len(done) == 1
    # 契约：done 帧只带 notebook_id，conversation_id 不许再出现
    assert done[0]["notebook_id"] == notebook_id
    assert "conversation_id" not in done[0]

    rows = deps.repository.rows(notebook_id)
    assert [row["role"] for row in rows] == ["user", "assistant"]
    assert rows[0]["content"] == "第一问"
    assert rows[1]["content"] == FIXED_ANSWER
    # 提问必须排在回答前面：同一时间戳下顺序由随机 UUID 决定
    assert rows[0]["created_at"] < rows[1]["created_at"]
    # write_turn 不再建任何「会话行」：参数里既没有 is_new 也没有 title
    assert "is_new" not in deps.repository.write_calls[0]
    assert "title" not in deps.repository.write_calls[0]


@pytest.mark.asyncio
async def test_prepare_loads_history_from_the_notebook(deps):
    """prepare 只做两件事：判归属 + 读本笔记本历史（没有第二层 id 要定位）。"""
    notebook_id = deps.notebook()
    deps.repository.seed_history(
        notebook_id, [("user", "上一问"), ("assistant", "上一答")]
    )

    prepared = await chat_service.prepare(
        chat_service.ChatTurn(
            user_id="alice",
            notebook_id=notebook_id,
            message="追问",
        ),
        repository=deps.repository,
        notebooks=deps.notebooks,
        preferences=deps.preferences,
    )

    assert prepared.notebook_id == notebook_id
    assert [row["content"] for row in prepared.history] == ["上一问", "上一答"]


def test_graph_failure_writes_a_failed_turn_instead_of_nothing(api_client, deps, monkeypatch):
    """图抛异常：写「提问 + failed 回答」两行，而不是什么都不留。

    这条用例原来是「图失败一条都不写」，被 ADR-002 切片三 B1 的失败留痕取代：
    不写的话，用户点重试时库里最后一条 user 是**上一题**，会重跑上一题并删掉一条
    正确回答（原 agent 计划 §1.6（已并入实现））。取消仍然是零残留——见下面两条用例，
    它们的断言一个字都没动：取消走生成器 close，失败走异常分支，两条路天然分流。
    """
    import modules.chat.api as chat_module

    notebook_id = deps.notebook()
    monkeypatch.setattr(chat_module, "graph", ExplodingGraph())

    resp = api_client.post(
        f"/api/notebooks/{notebook_id}/chat/stream",
        json={"message": "第一问"},
        headers=headers_for("alice"),
    )

    assert resp.status_code == 200
    assert [frame["type"] for frame in parse_sse(resp.text)][-1] == "error"

    # 失败写库恰好一次（执行器是唯一调用点）
    assert len(deps.repository.write_calls) == 1
    call = deps.repository.write_calls[0]
    assert call["notebook_id"] == notebook_id
    assert call["status"] == "failed"
    rows = deps.repository.rows(notebook_id)
    assert [row["role"] for row in rows] == ["user", "assistant"]
    assert rows[1]["status"] == "failed"
    assert rows[1]["content"].startswith("生成失败：")
    assert [run["status"] for run in deps.repository.runs] == ["failed"]


@pytest.mark.asyncio
async def test_closing_stream_early_writes_interrupted(deps):
    """消费方提前 aclose：本轮留下「已中断」记录，而不是整轮消失。

    这是 ADR-002 对旧「取消零残留」的取代：提问与半截回答都保留，状态是
    interrupted，用户可以重试。
    """
    notebook_id = deps.notebook()
    prepared = await chat_service.prepare(
        chat_service.ChatTurn(user_id="alice", notebook_id=notebook_id, message="第一问"),
        repository=deps.repository,
        notebooks=deps.notebooks,
        preferences=deps.preferences,
    )
    agen = chat_service.stream_events(
        prepared,
        graph=deps.graph,
        repository=deps.repository,
        scheduler=deps.scheduler,
    )

    first = await agen.__anext__()
    assert first["type"] == "stage"
    await agen.aclose()
    await _drain_background()

    rows = deps.repository.rows(prepared.notebook_id)
    assert [row["role"] for row in rows] == ["user", "assistant"]
    assert rows[1]["status"] == "interrupted"
    assert rows[1]["error_code"] == "cancelled"
    assert [run["status"] for run in deps.repository.runs] == ["interrupted"]


@pytest.mark.asyncio
async def test_breaking_out_of_stream_writes_interrupted(deps):
    """看到一部分 token 就 break（用户中途取消）：半截正文随记录保留。"""
    notebook_id = deps.notebook()
    prepared = await chat_service.prepare(
        chat_service.ChatTurn(user_id="alice", notebook_id=notebook_id, message="第一问"),
        repository=deps.repository,
        notebooks=deps.notebooks,
        preferences=deps.preferences,
    )
    agen = chat_service.stream_events(
        prepared,
        graph=deps.graph,
        repository=deps.repository,
        scheduler=deps.scheduler,
    )
    seen = []
    try:
        async for event in agen:
            if event["type"] == "token":
                seen.append(event["text"])
                break
    finally:
        await agen.aclose()
    await _drain_background()

    rows = deps.repository.rows(prepared.notebook_id)
    assert rows[1]["status"] == "interrupted"
    assert rows[1]["content"] == "".join(seen)
    assert [run["status"] for run in deps.repository.runs] == ["interrupted"]


def test_second_round_appends_two_messages_in_place(api_client, deps):
    """同一笔记本的第二轮：行数 +2，不新建任何容器（笔记本本来就只有一个）。"""
    notebook_id = deps.notebook()
    headers = headers_for("alice")

    api_client.post(
        f"/api/notebooks/{notebook_id}/chat",
        json={"message": "第一问"},
        headers=headers,
    )
    second = api_client.post(
        f"/api/notebooks/{notebook_id}/chat",
        json={"message": "第二问"},
        headers=headers,
    )
    assert second.status_code == 200, second.text

    rows = deps.repository.rows(notebook_id)
    assert [row["role"] for row in rows] == ["user", "assistant", "user", "assistant"]
    # 两次都写同一个 notebook_id（没有第二个 id 可以出现）
    assert [call["notebook_id"] for call in deps.repository.write_calls] == [
        notebook_id,
        notebook_id,
    ]


# --------------------------------------------------------------------------
# 会话管理：重命名 / 置顶 / 删除（B3）
# --------------------------------------------------------------------------


# --------------------------------------------------------------------------
# 重新生成上一条回答
# --------------------------------------------------------------------------


def test_regenerate_replaces_last_answer_without_duplicating_question(api_client, deps):
    """单轮对话重新生成：user 行还是 1 条，assistant 还是 1 条，内容换新。"""
    notebook_id = deps.notebook()
    headers = headers_for("alice")
    chat_once(api_client, notebook_id, "第一问")

    deps.llm.answer_pieces = ["重新生成的回答。"]
    resp = api_client.post(
        f"/api/notebooks/{notebook_id}/chat/stream",
        json={
            "message": "请求体里的这句必须被忽略",
            "regenerate": True,
        },
        headers=headers,
    )

    assert resp.status_code == 200, resp.text
    frames = parse_sse(resp.text)
    done = [frame for frame in frames if frame["type"] == "done"]
    assert len(done) == 1
    assert done[0]["notebook_id"] == notebook_id
    assert "conversation_id" not in done[0]

    rows = deps.repository.rows(notebook_id)
    # 提问没有重复、回答被原地替换（不是又追加一条）
    assert [row["role"] for row in rows] == ["user", "assistant"]
    assert [row["content"] for row in rows] == ["第一问", "重新生成的回答。"]
    assert deps.repository.write_calls[-1]["replace_last_assistant"] is True
    assert deps.repository.write_calls[-1]["user_message"] is None


def test_regenerate_prompt_excludes_previous_answer(api_client, deps):
    """两轮对话重新生成：prompt 里不能出现上一版回答，提问只能出现一次。"""
    notebook_id = deps.notebook()
    headers = headers_for("alice")
    chat_once(api_client, notebook_id, "第一问")

    deps.llm.answer_pieces = ["第二轮的旧回答。"]
    api_client.post(
        f"/api/notebooks/{notebook_id}/chat",
        json={"message": "第二问"},
        headers=headers,
    )

    deps.llm.answer_pieces = ["第二问的新回答。"]
    api_client.post(
        f"/api/notebooks/{notebook_id}/chat/stream",
        json={
            "message": "忽略我",
            "regenerate": True,
        },
        headers=headers,
    )

    # 图实际收到的消息：第一轮的一问一答 + 第二轮提问（末尾旧回答不进 prompt）
    request = deps.llm.compose_requests()[-1]
    messages = request["messages"]
    assert [message["role"] for message in messages] == ["user", "assistant", "user"]
    joined = " ".join(message["content"] for message in messages)
    assert "第二轮的旧回答。" not in joined
    assert "忽略我" not in joined
    # 提问只出现一次：历史里没有、只有末尾这次
    assert sum("第二问" in message["content"] for message in messages) == 1

    # 库里：上一轮回答保留，末尾旧回答被换成新的
    rows = deps.repository.rows(notebook_id)
    assert [row["role"] for row in rows] == ["user", "assistant", "user", "assistant"]
    assert [row["content"] for row in rows] == [
        "第一问",
        FIXED_ANSWER,
        "第二问",
        "第二问的新回答。",
    ]


def test_regenerate_without_question_is_422(api_client, deps):
    """空笔记本（一条 user 消息都没有）：没有可重新生成的提问，开流前 422。"""
    notebook_id = deps.notebook()

    resp = api_client.post(
        f"/api/notebooks/{notebook_id}/chat/stream",
        json={"message": "随便", "regenerate": True},
        headers=headers_for("alice"),
    )

    assert resp.status_code == 422, resp.text
    assert resp.json()["code"] == 422


def test_regenerate_requires_ownership(api_client, deps):
    """别人的笔记本：重新生成同样是 404（与 chat / 读历史 / 改删同一口径）。"""
    alice = headers_for("alice")

    bob_notebook = deps.notebook("bob")
    chat_once(api_client, bob_notebook, "bob 的提问", user="bob")
    cross_account = api_client.post(
        f"/api/notebooks/{bob_notebook}/chat/stream",
        json={"message": "重跑", "regenerate": True},
        headers=alice,
    )
    assert cross_account.status_code == 404
    assert cross_account.json()["code"] == 404


def test_regenerate_without_trailing_answer_appends_one(api_client, deps):
    """历史遗留「有提问没回答」：只补写回答，绝不能删上一轮的回答。"""
    notebook_id = deps.notebook()
    headers = headers_for("alice")
    chat_once(api_client, notebook_id, "第一问")

    # 造一条没有回答的提问（正常链路不会出现；取消语义是不留痕，这里模拟旧数据）
    deps.repository.rows(notebook_id).append(
        {
            "role": "user",
            "content": "第二问",
            "created_at": datetime.utcnow(),
            "sources": None,
            "stages": None,
            "selected_tools": None,
        }
    )

    deps.llm.answer_pieces = ["补写的回答。"]
    resp = api_client.post(
        f"/api/notebooks/{notebook_id}/chat/stream",
        json={"message": "重跑", "regenerate": True},
        headers=headers,
    )

    assert resp.status_code == 200, resp.text
    rows = deps.repository.rows(notebook_id)
    assert [row["role"] for row in rows] == ["user", "assistant", "user", "assistant"]
    assert rows[1]["content"] == FIXED_ANSWER  # 上一轮回答没被误删
    assert rows[-1]["content"] == "补写的回答。"
    assert deps.repository.write_calls[-1]["replace_last_assistant"] is False


def test_failed_regenerate_keeps_the_old_answer_and_only_writes_run(
    api_client, deps, monkeypatch
):
    """重新生成失败：消息一行不动，只多一条 failed 运行记录（ADR-002 切片三 B1）。

    旧回答原样保留是硬要求：前端失败时会 restore 回旧回答，后端若用 failed 行
    覆盖，界面与库就互相打脸（原 agent 计划 §1.3（已并入实现））。所以 regenerate 的
    fail 回调返回 None，执行器只写 run、一次 write_turn 都不调。
    """
    import modules.chat.api as chat_module

    notebook_id = deps.notebook()
    chat_once(api_client, notebook_id, "第一问")

    rows_before = [dict(row) for row in deps.repository.rows(notebook_id)]
    calls_before = list(deps.repository.write_calls)
    runs_before = len(deps.repository.runs)
    assert [row["status"] for row in rows_before] == ["ok", "ok"]

    monkeypatch.setattr(chat_module, "graph", ExplodingGraph())
    resp = api_client.post(
        f"/api/notebooks/{notebook_id}/chat/stream",
        json={
            "message": "请求体里的这句必须被忽略",
            "regenerate": True,
        },
        headers=headers_for("alice"),
    )

    assert resp.status_code == 200
    frames = parse_sse(resp.text)
    assert [frame["type"] for frame in frames] == ["error"]
    assert frames[0]["code"] == "internal"

    # 消息行数与内容全不变：旧回答还在，没有被失败文案替换
    assert deps.repository.rows(notebook_id) == rows_before
    # 没有任何消息写入（失败写库的唯一调用点在执行器，而回调这里返回了 None）
    assert deps.repository.write_calls == calls_before
    # 只多一条 failed 运行记录，仍挂在同一个笔记本上
    assert len(deps.repository.runs) == runs_before + 1
    run = deps.repository.runs[-1]
    assert run["notebook_id"] == notebook_id
    assert run["status"] == "failed"
    assert run["error_code"] == "internal"
    assert run["attempt_no"] == 1
    assert run["step_count"] == 1


def test_retry_after_failure_replaces_the_failed_answer_in_place(
    api_client, deps, monkeypatch
):
    """失败后点重试：提问不新增、failed 回答被新回答原地替换，行数不变。

    失败轮留痕的全部意义在这里兑现：`_regenerate_context` 取库里最后一条 user
    （就是失败那一问），`write_turn(replace_last_assistant=True)` 删末尾 assistant
    （就是那条 failed 行）。行数多一条或少一条都说明提问来源被写了两处。
    """
    import modules.chat.api as chat_module

    notebook_id = deps.notebook()

    # 第一次：新提问失败，留下 user + failed 回答
    monkeypatch.setattr(chat_module, "graph", ExplodingGraph())
    failed = api_client.post(
        f"/api/notebooks/{notebook_id}/chat/stream",
        json={"message": "第一问"},
        headers=headers_for("alice"),
    )
    assert failed.status_code == 200
    assert [row["status"] for row in deps.repository.rows(notebook_id)] == [
        "ok",
        "failed",
    ]

    # 第二次：点重试（换回真实的图 + 假 LLM），提问取库里那条，回答替换 failed 行
    monkeypatch.setattr(chat_module, "graph", deps.graph)
    retry = api_client.post(
        f"/api/notebooks/{notebook_id}/chat/stream",
        json={
            "message": "请求体里的这句必须被忽略",
            "regenerate": True,
        },
        headers=headers_for("alice"),
    )
    assert retry.status_code == 200
    assert [frame["type"] for frame in parse_sse(retry.text)][-1] == "done"

    rows = deps.repository.rows(notebook_id)
    assert [row["role"] for row in rows] == ["user", "assistant"], "重试新增了提问行"
    assert rows[0]["content"] == "第一问"
    assert rows[1]["status"] == "ok"
    assert rows[1]["content"] == FIXED_ANSWER
    assert deps.repository.write_calls[-1]["replace_last_assistant"] is True
    assert deps.repository.write_calls[-1]["user_message"] is None


@pytest.mark.asyncio
async def test_cancelled_regenerate_keeps_old_answer(deps):
    """重新生成跑到一半断开：库里的旧回答原样保留，也不多写新回答。"""
    notebook_id = deps.notebook()
    await deps.repository.write_turn(
        notebook_id=notebook_id,
        user_message="第一问",
        answer="旧回答",
        sources=[],
        stages=[],
        selected_tools=[],
    )
    calls_before = list(deps.repository.write_calls)

    prepared = await chat_service.prepare(
        chat_service.ChatTurn(
            user_id="alice",
            notebook_id=notebook_id,
            message="请求体里的这句必须被忽略",
            regenerate=True,
        ),
        repository=deps.repository,
        notebooks=deps.notebooks,
        preferences=deps.preferences,
    )
    # 提问取的是库里的那一句，末尾回答会被替换
    assert prepared.turn.message == "第一问"
    assert prepared.replace_last_assistant is True
    assert prepared.history == []

    agen = chat_service.stream_events(
        prepared,
        graph=deps.graph,
        repository=deps.repository,
        scheduler=deps.scheduler,
    )
    first = await agen.__anext__()
    assert first["type"] == "stage"
    await agen.aclose()
    await _drain_background()

    rows = deps.repository.rows(notebook_id)
    assert [row["content"] for row in rows] == ["第一问", "旧回答"]
    assert deps.repository.write_calls == calls_before


# --------------------------------------------------------------------------
# 图配置：不带 checkpointer
#
# 挂上 checkpointer 的话，表里的历史会被 add_messages 二次追加——
# 所以这条断言单独留着，改了图配置就会先红。
# --------------------------------------------------------------------------


def test_graph_has_no_checkpointer():
    """图必须不带 checkpointer：否则表里的历史会被 add_messages 二次追加。"""
    assert getattr(build_graph(), "checkpointer", None) is None
    assert getattr(default_graph, "checkpointer", None) is None


# --------------------------------------------------------------------------
# 历史读取：stages / selected_tools 必须随消息落库
# --------------------------------------------------------------------------


def test_assistant_message_persists_stages(api_client, deps):
    """「本轮流程」必须随消息落库。

    原先 stages 只在流式过程中存在前端内存里，点开历史会话就从数据库重建消息——
    没有 stages，流程框直接消失（用户实测到「原本有，点一下左侧会话就没了」）。
    """
    notebook_id = deps.notebook()
    deps.ingestion.seed(
        notebook_id,
        [{"doc_title": "操作系统", "chunk_index": 0, "score": 0.9, "content": "时间片轮转"}],
    )

    resp = api_client.post(
        f"/api/notebooks/{notebook_id}/chat",
        json={"message": "时间片"},
        headers=headers_for("alice"),
    )
    assert resp.status_code == 200, resp.text


    assistant = deps.repository.rows(notebook_id)[1]

    assert assistant["role"] == "assistant"
    stages = assistant.get("stages")
    assert stages, f"assistant 消息没有持久化 stages：{assistant}"
    assert all(isinstance(x, str) and x for x in stages), stages
    assert len(stages) == len(set(stages)), f"阶段有重复：{stages}"


def test_user_message_has_no_stages(api_client, deps):
    """用户提问不经过图，stages 必须为空。"""
    notebook_id = deps.notebook()
    deps.ingestion.seed(notebook_id, [])

    resp = api_client.post(
        f"/api/notebooks/{notebook_id}/chat",
        json={"message": "随便问问"},
        headers=headers_for("alice"),
    )
    rows = deps.repository.rows(notebook_id)

    assert rows[0]["role"] == "user"
    assert not rows[0].get("stages"), f"用户消息不该有 stages：{rows[0]}"


def test_assistant_message_persists_selected_tools(api_client, deps):
    """本轮选中的工具必须随消息落库，否则历史会话回看时工具列表就丢了。"""
    notebook_id = deps.notebook()
    deps.ingestion.seed(
        notebook_id,
        [{"doc_title": "操作系统", "chunk_index": 0, "score": 0.9, "content": "时间片轮转"}],
    )

    resp = api_client.post(
        f"/api/notebooks/{notebook_id}/chat",
        json={"message": "时间片"},
        headers=headers_for("alice"),
    )
    assert resp.status_code == 200, resp.text


    rows = deps.repository.rows(notebook_id)
    assert rows[0]["selected_tools"] is None, "用户提问不该带工具列表"
    assert rows[1]["selected_tools"] == []


def test_history_endpoint_returns_selected_tools(api_client, deps):
    """读历史消息的接口要带 selected_tools：Pydantic 模型少字段会**静默**丢掉。"""
    notebook_id = deps.notebook()
    deps.ingestion.seed(notebook_id, [])

    resp = api_client.post(
        f"/api/notebooks/{notebook_id}/chat",
        json={"message": "问一句"},
        headers=headers_for("alice"),
    )
    

    hist = api_client.get(
        f"/api/notebooks/{notebook_id}/messages",
        headers=headers_for("alice"),
    )
    assert hist.status_code == 200, hist.text
    messages = hist.json()["messages"]
    assert messages[0]["selected_tools"] is None
    assert messages[1]["selected_tools"] == []


def test_message_model_and_api_item_declare_selected_tools():
    """列、读取链路、Pydantic 响应模型三处都要有，漏一处就静默丢字段。"""
    from modules.chat.api import MessageItem
    from storage.models import Message

    assert "selected_tools" in Message.__table__.columns
    assert "selected_tools" in MessageItem.model_fields


def test_history_endpoint_returns_stages(api_client, deps):
    """读历史消息的接口也要带 stages，否则前端仍旧渲染不出流程框。"""
    notebook_id = deps.notebook()
    deps.ingestion.seed(notebook_id, [])

    resp = api_client.post(
        f"/api/notebooks/{notebook_id}/chat",
        json={"message": "问一句"},
        headers=headers_for("alice"),
    )
    

    hist = api_client.get(
        f"/api/notebooks/{notebook_id}/messages",
        headers=headers_for("alice"),
    )
    assert hist.status_code == 200, hist.text
    assistant = [m for m in hist.json()["messages"] if m["role"] == "assistant"][0]
    assert assistant.get("stages"), f"历史接口没返回 stages：{assistant}"


def test_stage_records_carry_real_data(api_client, deps):
    """阶段记录不能只有节点名，要带上该步拿到的真实数据。

    只存「检索文档」「提取知识点」这类固定词的话，界面上的「本轮流程」等于什么
    都没说；用户也分不清 agent 是查到了东西还是空手而归。
    """
    notebook_id = deps.notebook()
    deps.ingestion.seed(
        notebook_id,
        [
            {"doc_title": "操作系统", "chunk_index": 0, "score": 0.9, "content": "时间片轮转"},
            {"doc_title": "操作系统", "chunk_index": 1, "score": 0.7, "content": "调度算法"},
        ],
    )

    resp = api_client.post(
        f"/api/notebooks/{notebook_id}/chat",
        json={"message": "时间片"},
        headers=headers_for("alice"),
    )
    rows = deps.repository.rows(notebook_id)
    stages = rows[1]["stages"]

    joined = " | ".join(stages)
    # 至少有一处带上了数字（检索到几段 / 几个知识点 / 几个工具）
    assert any(ch.isdigit() for stage in stages for ch in stage), f"阶段记录里没有任何真实数据：{joined}"
    # 并且保留了「标签 · 数据」的格式，前端与历史渲染才一致
    assert any(" · " in stage for stage in stages), f"阶段记录缺少「标签 · 数据」格式：{joined}"

# --------------------------------------------------------------------------
# 偏好快照与复盘触发（接线）
# --------------------------------------------------------------------------


def test_chat_injects_frozen_preference_snapshot(api_client, deps):
    """每轮读一次偏好，作为 system 消息冻结进本轮 prompt。"""
    deps.preferences.snapshot = "- 先给结论"
    notebook_id = deps.notebook()

    resp = api_client.post(
        f"/api/notebooks/{notebook_id}/chat",
        json={"message": "讲一下 FIRST 集"},
        headers=headers_for("alice"),
    )

    assert resp.status_code == 200, resp.text
    assert deps.preferences.loads == ["alice"], "一轮应只读一次偏好"
    compose = deps.llm.compose_requests()[-1]
    assert compose["messages"][0]["role"] == "system"
    assert "- 先给结论" in compose["messages"][0]["content"]


def test_preference_load_failure_does_not_break_chat(api_client, deps):
    """偏好读失败只降级成「本轮没有偏好」，不能把对话打成错误。"""
    class _BrokenStore:
        async def load(self, user_id):
            raise RuntimeError("preference db down")

    import modules.chat.api as chat_module

    chat_module.preferences = _BrokenStore()
    notebook_id = deps.notebook()

    resp = api_client.post(
        f"/api/notebooks/{notebook_id}/chat",
        json={"message": "讲一下 FIRST 集"},
        headers=headers_for("alice"),
    )

    assert resp.status_code == 200, resp.text
    compose = deps.llm.compose_requests()[-1]
    assert all(m["role"] != "system" for m in compose["messages"])


def test_successful_turn_notifies_review_scheduler(api_client, deps):
    """回答落库之后叫一声复盘（非阻塞），参数是 JWT 身份 + 本轮笔记本。"""
    notebook_id = deps.notebook()

    resp = api_client.post(
        f"/api/notebooks/{notebook_id}/chat",
        json={"message": "讲一下 FIRST 集"},
        headers=headers_for("alice"),
    )

    assert resp.status_code == 200, resp.text
    assert deps.scheduler.turns == [("alice", notebook_id)]


def test_failed_turn_does_not_notify_review_scheduler(api_client, deps, monkeypatch):
    """失败轮没有「回答落库」，不该触发复盘。"""
    import modules.chat.api as chat_module

    notebook_id = deps.notebook()
    monkeypatch.setattr(chat_module, "graph", ExplodingGraph())

    api_client.post(
        f"/api/notebooks/{notebook_id}/chat/stream",
        json={"message": "讲一下 FIRST 集"},
        headers=headers_for("alice"),
    )

    assert deps.scheduler.turns == []
