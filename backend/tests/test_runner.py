"""回合执行器（agent/runner.py）的单元用例。

执行器是 ADR-002 里「回合执行器」这一层的第一刀：它只认两个协议（跑图、落库）——
Postgres 与学习模式都留在服务层。这里用假执行器 + 假存储把这一层的契约钉死：

1. 帧顺序：custom 帧原样转发、done 在最后，一个不少一个不多；
2. 正文口径：``"".join(token) or final_state["final_response"]``；
3. 落库恰好一次，参数齐全（answer / sources / stages / selected_tools）；
4. 取消 = 不留痕：生成器被 close 时落库那一步根本不执行；
5. 执行器抛异常：异常向上抛，且不落库（失败写库是下一刀）；
6. 成功轮写一条 completed 运行记录（首字 / 整轮 / 帧数，时钟注入不 sleep）；
   运行记录写失败只记日志，不影响本轮成功。

这些都是**行为不变**的守卫：本切片只搬代码，不改任何一条口径。
"""

from __future__ import annotations

import inspect
from dataclasses import dataclass, field
from types import SimpleNamespace

import pytest

from agent import events
from agent.runner import STREAM_MODES, TurnOutcome, TurnRunner

pytestmark = pytest.mark.unit


# --------------------------------------------------------------------------
# 替身：假执行器按脚本发帧，假存储记录写库调用
# --------------------------------------------------------------------------


@dataclass
class ScriptedExecutor:
    """按脚本顺序吐 ``(mode, chunk)``；顺便记下执行器喂进来的 state 与 stream_mode。"""

    steps: list[tuple[str, dict]] = field(default_factory=list)
    calls: list[dict] = field(default_factory=list)

    async def astream(self, state, stream_mode=None):
        self.calls.append({"state": state, "stream_mode": stream_mode})
        for mode, chunk in self.steps:
            yield mode, chunk


class ExplodingExecutor:
    """发一帧之后炸：验证异常向上抛、且不落库。"""

    async def astream(self, state, stream_mode=None):
        yield "custom", events.token("前半句")
        raise RuntimeError("provider 挂了")


class RecordingStore:
    """TurnStore 的内存替身：只记录 write_turn / write_run 的调用参数。"""

    def __init__(self) -> None:
        self.write_calls: list[dict] = []
        self.runs: list[dict] = []

    async def write_turn(self, **kwargs) -> None:
        self.write_calls.append(kwargs)

    async def write_run(self, **kwargs) -> None:
        self.runs.append(kwargs)


def _state(prepared) -> dict:
    """本轮状态的最小版本：执行器只读其中的 conversation_id（收尾帧用）。"""
    return {"conversation_id": prepared.conversation_id, "final_response": ""}


def _persist_spy(persisted: list[TurnOutcome]):
    """服务层那一侧的 persist：记录产物，并拼成 write_turn 的关键字参数。"""

    def persist(outcome: TurnOutcome) -> dict:
        persisted.append(outcome)
        return {
            "conversation_id": "conv-1",
            "notebook_id": "nb-1",
            "is_new": True,
            "title": "第一问",
            "user_message": "第一问",
            "answer": outcome.answer,
            "sources": outcome.sources,
            "stages": outcome.stages,
            "selected_tools": outcome.final_state.get("selected_tools", []),
        }

    return persist


def _prepared(conversation_id: str = "conv-1"):
    """本轮上下文：执行器不解释它的字段，只有 state_builder 读它。"""
    return SimpleNamespace(conversation_id=conversation_id)


# --------------------------------------------------------------------------
# 帧顺序 / 正文 / 落库 / done
# --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_forwards_frames_in_order_and_persists_exactly_once():
    """stage → sources → token×2 → done；正文由 token 拼成，落库恰好一次。"""
    prepared = _prepared()
    stage_frame = events.stage("retrieve", "基于 2 段检索结果")
    sources_frame = events.sources(
        [
            {
                "doc_title": "操作系统",
                "chunk_index": 0,
                "score": 0.91,
                "content": "时间片轮转让每个进程轮流使用 CPU",
            }
        ]
    )
    final_state = {
        "conversation_id": "conv-1",
        "knowledge_points": ["时间片轮转"],
        "selected_tools": ["knowledge_explainer"],
    }
    executor = ScriptedExecutor(
        [
            ("custom", stage_frame),
            ("custom", sources_frame),
            ("custom", events.token("时间片是")),
            ("custom", events.token("调度单位。")),
            ("values", final_state),
        ]
    )
    store = RecordingStore()
    persisted: list[TurnOutcome] = []

    frames = [
        frame
        async for frame in TurnRunner(executor, store).run(
            prepared, state_builder=_state, persist=_persist_spy(persisted)
        )
    ]

    # 1) 事件顺序：帧数、类型顺序都不能变（前端按这个顺序渲染）
    assert [frame["type"] for frame in frames] == [
        "stage",
        "sources",
        "token",
        "token",
        "done",
    ]
    # 原样转发，不是复制重建：节点写的帧对象就是流里那一帧
    assert frames[0] is stage_frame
    assert frames[1] is sources_frame
    assert [frame["text"] for frame in frames[2:4]] == ["时间片是", "调度单位。"]

    # 2) 正文口径：用户实际看到的 token 序列
    assert len(persisted) == 1
    outcome = persisted[0]
    assert outcome.answer == "时间片是调度单位。"

    # 3) 四项产物都在，且没有被重新映射（sources 用的就是帧里那一份）
    assert outcome.sources is sources_frame["sources"]
    assert outcome.stages == ["检索文档 · 基于 2 段检索结果"]
    assert outcome.final_state is final_state

    # 4) 落库恰好一次，参数 = persist 补的「这一轮是谁」+ 执行器产物
    assert len(store.write_calls) == 1
    call = store.write_calls[0]
    assert call["answer"] == "时间片是调度单位。"
    assert call["sources"] is sources_frame["sources"]
    assert call["stages"] == ["检索文档 · 基于 2 段检索结果"]
    assert call["selected_tools"] == ["knowledge_explainer"]
    assert call["user_message"] == "第一问"

    # 5) done 在最后，取的是本轮状态里的会话 id
    assert frames[-1] == events.done(
        conversation_id="conv-1",
        knowledge_points=["时间片轮转"],
        selected_tools=["knowledge_explainer"],
    )

    # 6) 执行器拿到 state_builder 建的状态 + 两种流（custom / values）
    assert executor.calls == [
        {"state": _state(prepared), "stream_mode": STREAM_MODES}
    ]


@pytest.mark.asyncio
async def test_stage_labels_are_deduped_and_joined_with_detail():
    """「本轮流程」的落库口径：label · detail 拼一行，重复的只留第一次。"""
    executor = ScriptedExecutor(
        [
            ("custom", events.stage("retrieve", "基于 2 段检索结果")),
            ("custom", events.stage("retrieve", "基于 2 段检索结果")),
            ("custom", events.stage("compose")),
            ("values", {}),
        ]
    )
    store = RecordingStore()

    async for _ in TurnRunner(executor, store).run(
        _prepared(), state_builder=_state, persist=_persist_spy([])
    ):
        pass

    assert store.write_calls[0]["stages"] == ["检索文档 · 基于 2 段检索结果", "组织回答"]


@pytest.mark.asyncio
async def test_answer_falls_back_to_final_response_without_tokens():
    """一个 token 帧都没有时，正文回落到状态里的 final_response（现状如此）。"""
    executor = ScriptedExecutor(
        [("custom", events.stage("compose")), ("values", {"final_response": "回落正文"})]
    )
    store = RecordingStore()
    persisted: list[TurnOutcome] = []

    async for _ in TurnRunner(executor, store).run(
        _prepared(), state_builder=_state, persist=_persist_spy(persisted)
    ):
        pass

    assert persisted[0].answer == "回落正文"
    assert store.write_calls[0]["answer"] == "回落正文"


@pytest.mark.asyncio
async def test_on_event_sees_every_frame_without_changing_them():
    """观测点拿到的是同一批帧（按顺序），帧本身不受影响。"""
    executor = ScriptedExecutor(
        [
            ("custom", events.stage("compose")),
            ("custom", events.token("正文")),
            ("values", {"knowledge_points": [], "selected_tools": []}),
        ]
    )
    seen: list[dict] = []
    store = RecordingStore()

    streamed = [
        frame
        async for frame in TurnRunner(executor, store).run(
            _prepared(),
            state_builder=_state,
            persist=_persist_spy([]),
            on_event=seen.append,
        )
    ]

    assert seen == streamed
    assert [frame["type"] for frame in seen] == ["stage", "token", "done"]


# --------------------------------------------------------------------------
# 运行记录：成功轮一条 completed，计时可注入（不在测试里等真实时间）
# --------------------------------------------------------------------------


class FakeClock:
    """每次读表推进 50ms：计时只取决于调用次数，与真实时间无关。"""

    def __init__(self, step: float = 0.05) -> None:
        self._now = 0.0
        self._step = step

    def __call__(self) -> float:
        self._now += self._step
        return self._now


@pytest.mark.asyncio
async def test_successful_turn_records_completed_run_with_positive_timings():
    """成功一轮只写一条 run（completed），首字 / 整轮 / 帧数三个数字都 > 0。

    时钟由假时钟注入：断言的是「测到了正数」，不是某个墙钟阈值，测试不 sleep。
    """
    executor = ScriptedExecutor(
        [
            ("custom", events.stage("compose")),
            ("custom", events.token("时间片")),
            ("custom", events.token("轮转")),
            ("values", {"knowledge_points": [], "selected_tools": []}),
        ]
    )
    store = RecordingStore()

    frames = [
        frame
        async for frame in TurnRunner(executor, store, clock=FakeClock()).run(
            _prepared(), state_builder=_state, persist=_persist_spy([])
        )
    ]

    assert len(store.runs) == 1, f"成功一轮应当只写一条 run：{store.runs}"
    run = store.runs[0]
    assert run["conversation_id"] == "conv-1"
    assert run["status"] == "completed"
    # 三个数字都测到了；首字不可能晚于整轮结束
    assert run["first_token_ms"] > 0
    assert run["total_ms"] > 0
    assert run["total_ms"] >= run["first_token_ms"]
    # 帧数 = 客户端实际收到的帧（stage + token×2 + done），不是只数 token
    assert run["frame_count"] == len(frames) == 4
    # write_turn 不动消息 id，本切片不建立 run 与消息的关联
    assert run.get("message_id") is None


class ExplodingRunStore(RecordingStore):
    """消息写成功、运行记录写失败：模拟 generation_runs 表写挂。"""

    async def write_run(self, **kwargs) -> None:
        raise RuntimeError("generation_runs 写挂了")


@pytest.mark.asyncio
async def test_run_write_failure_does_not_break_the_successful_turn():
    """运行记录写失败只记日志：回答已经落库，done 帧照发。

    口径来自 ADR-002 §二.6：runs 是可查询的度量，不是回答的一部分——度量写失败
    不能让用户看到的一轮成功对话变成错误。
    """
    executor = ScriptedExecutor(
        [("custom", events.token("正文")), ("values", {"final_response": "正文"})]
    )
    store = ExplodingRunStore()

    frames = [
        frame
        async for frame in TurnRunner(executor, store).run(
            _prepared(), state_builder=_state, persist=_persist_spy([])
        )
    ]

    # 消息照常写、回答照常收尾（帧序列一个不少）
    assert len(store.write_calls) == 1
    assert [frame["type"] for frame in frames] == ["token", "done"]


# --------------------------------------------------------------------------
# 取消 / 失败：落库那一步都不执行
# --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_closing_early_persists_nothing():
    """取消 = 不留痕：只消费两帧就 aclose，persist 与写库都不发生。

    这正是「客户端断开」在服务端的样子（异步生成器被 close）。落库若被挪进
    finally，这条用例就会先红——它是那一行的守门人。
    """
    executor = ScriptedExecutor(
        [
            ("custom", events.stage("retrieve", None)),
            ("custom", events.token("第一段")),
            ("custom", events.token("第二段")),
            ("values", {"final_response": "不该被写进去"}),
        ]
    )
    store = RecordingStore()
    persisted: list[TurnOutcome] = []

    stream = TurnRunner(executor, store).run(
        _prepared(), state_builder=_state, persist=_persist_spy(persisted)
    )
    first = await stream.__anext__()
    second = await stream.__anext__()
    assert (first["type"], second["type"]) == ("stage", "token")

    await stream.aclose()

    assert persisted == []
    assert store.write_calls == []
    # 关闭之后不会再有 done 帧
    with pytest.raises(StopAsyncIteration):
        await stream.__anext__()


@pytest.mark.asyncio
async def test_executor_error_propagates_without_persisting():
    """执行器抛异常：异常原样向上抛、且不落库（失败写库是下一刀，不在本切片）。"""
    store = RecordingStore()
    persisted: list[TurnOutcome] = []

    with pytest.raises(RuntimeError, match="provider 挂了"):
        async for _ in TurnRunner(ExplodingExecutor(), store).run(
            _prepared(), state_builder=_state, persist=_persist_spy(persisted)
        ):
            pass

    assert persisted == []
    assert store.write_calls == []


# --------------------------------------------------------------------------
# 协议与真实仓储同形（防止两处签名悄悄漂移）
# --------------------------------------------------------------------------


def _param_shape(func) -> list[tuple[str, object, object]]:
    """参数名 / 种类 / 默认值三元组，忽略类型注解（两处文件一个延迟求值一个不延迟）。"""
    return [
        (name, param.kind, param.default)
        for name, param in inspect.signature(func).parameters.items()
    ]


def test_store_port_matches_repository_write_turn_signature():
    """TurnStore 是 ChatRepository.write_turn 的镜像：参数一变就得两边一起改。"""
    from agent.ports import TurnStore
    from services.chat_service import ChatRepository

    assert _param_shape(TurnStore.write_turn) == _param_shape(
        ChatRepository.write_turn
    )


def test_store_port_matches_repository_write_run_signature():
    """运行记录的写入形状同样只有一处定义：端口与真实仓储逐字一致。"""
    from agent.ports import TurnStore
    from services.chat_service import ChatRepository

    assert _param_shape(TurnStore.write_run) == _param_shape(
        ChatRepository.write_run
    )
