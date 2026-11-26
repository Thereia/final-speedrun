"""回合执行器（agent/runner.py）的单元用例。

执行器是 ADR-002 里「回合执行器」这一层的第一刀：它只认两个协议（跑图、落库）——
Postgres 与学习模式都留在服务层。这里用假执行器 + 假存储把这一层的契约钉死：

1. 帧顺序：custom 帧原样转发、done 在最后，一个不少一个不多；
2. 正文口径：``"".join(token) or final_state["final_response"]``；
3. 落库恰好一次，参数齐全（answer / sources / stages / selected_tools）；
4. 取消 = 留「已中断」痕迹：生成器被 close 时，独立任务写一条 interrupted 记录；
5. 执行器抛异常：异常向上抛，且不落库（失败写库是下一刀）；
6. 成功轮写一条 completed 运行记录（首字 / 整轮 / 帧数，时钟注入不 sleep）；
   运行记录写失败只记日志，不影响本轮成功。

这些都是**行为不变**的守卫：本切片只搬代码，不改任何一条口径。
"""

from __future__ import annotations

import asyncio
import inspect
import time
from dataclasses import dataclass, field
from types import SimpleNamespace

import pytest

from agent import events
from agent.runner import STREAM_MODES, TurnOutcome, TurnRunner
from config import get_settings

pytestmark = pytest.mark.unit


async def _drain_background() -> None:
    """等执行器甩出去的「已中断」写库任务跑完（取消语境里不能 await，只能事后等）。"""
    from agent.runner import drain_background_writes

    await drain_background_writes()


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
    """本轮状态的最小版本：执行器只读其中的 notebook_id（收尾帧用）。"""
    return {"notebook_id": prepared.notebook_id, "final_response": ""}


def _persist_spy(persisted: list[TurnOutcome]):
    """服务层那一侧的 persist：记录产物，并拼成 write_turn 的关键字参数。"""

    def persist(outcome: TurnOutcome) -> dict:
        persisted.append(outcome)
        return {
            "notebook_id": "nb-1",
            "user_message": "第一问",
            "answer": outcome.answer,
            "sources": outcome.sources,
            "stages": outcome.stages,
            "selected_tools": outcome.final_state.get("selected_tools", []),
        }

    return persist


def _prepared(notebook_id: str = "nb-1"):
    """本轮上下文：执行器不解释它的字段，只有 state_builder 读它。"""
    return SimpleNamespace(notebook_id=notebook_id)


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
        "notebook_id": "nb-1",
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
        notebook_id="nb-1",
        knowledge_points=["时间片轮转"],
        selected_tools=["knowledge_explainer"],
    )

    # 6) 执行器拿到 state_builder 建的状态 + 两种流（custom / values）
    #    本轮总闸是执行器写进状态的（`time.monotonic()` 域），单独断言：它是
    #    节点的模型调用预算的上界，且必须与 Runner 的计时域分开。
    passed = executor.calls[0]
    assert passed["stream_mode"] == STREAM_MODES
    deadline = passed["state"].pop("turn_deadline_at")
    assert passed["state"] == _state(prepared)
    remaining = deadline - time.monotonic()
    assert 0 < remaining <= get_settings().chat_total_timeout_s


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
    assert run["notebook_id"] == "nb-1"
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
async def test_closing_early_persists_interrupted():
    """取消 = 留下「已中断」：只消费两帧就 aclose，独立任务写一条记录。

    写库放在 finally 里、甩给独立任务：取消语境里 await 会立刻再抛
    CancelledError，直接 await 写库根本跑不到。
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

    def interrupt(outcome: TurnOutcome) -> dict:
        return {
            "notebook_id": "nb-1",
            "answer": outcome.answer or "生成已中断",
            "status": "interrupted",
            "error_code": "cancelled",
        }

    stream = TurnRunner(executor, store).run(
        _prepared(),
        state_builder=_state,
        persist=_persist_spy(persisted),
        interrupt=interrupt,
    )
    first = await stream.__anext__()
    second = await stream.__anext__()
    assert (first["type"], second["type"]) == ("stage", "token")

    await stream.aclose()
    await _drain_background()

    # 成功路径的落库没有执行，中断路径的写库执行了一次
    assert persisted == []
    assert [call["status"] for call in store.write_calls] == ["interrupted"]
    assert store.write_calls[0]["answer"] == "第一段"  # 只消费到第一个 token
    assert [run["status"] for run in store.runs] == ["interrupted"]
    assert store.runs[0]["error_code"] == "cancelled"


@pytest.mark.asyncio
async def test_executor_error_without_fail_callback_still_records_failed_run():
    """没给 fail 回调时只写运行记录：失败度量与「有没有消息可写」是两件事。

    服务层总会给回调；没有回调是防御性默认值。但失败率是执行器这一层的观测，
    不该因为调用方没提供消息参数就漏记。
    """
    store = RecordingStore()
    persisted: list[TurnOutcome] = []

    with pytest.raises(RuntimeError, match="provider 挂了"):
        async for _ in TurnRunner(ExplodingExecutor(), store).run(
            _prepared(), state_builder=_state, persist=_persist_spy(persisted)
        ):
            pass

    assert persisted == []
    assert store.write_calls == []
    assert [run["status"] for run in store.runs] == ["failed"]


# --------------------------------------------------------------------------
# 失败轮留痕：写消息（回调给参数时）→ 写 failed 运行记录 → 重新抛出
# --------------------------------------------------------------------------


def _fail_spy(returned: dict | None):
    """服务层那一侧的 fail：记录入参，返回要写的消息参数（None = 只写运行记录）。"""

    def seen(exc, outcome):
        calls.append((exc, outcome))
        return returned

    calls: list[tuple[Exception, TurnOutcome]] = []
    return seen, calls


@pytest.mark.asyncio
async def test_failure_writes_the_turn_then_records_failed_run_and_rethrows():
    """异常顺序钉死：先写失败消息（同一形态），再写 failed 运行记录，最后原样抛。

    写库参数由服务层拼（这一层不知道「这一轮是谁」），执行器只负责时机：写消息
    必须发生在抛之前，否则接口层发出 error 帧、用户点重试时库里没有那条提问。
    """
    store = RecordingStore()
    turn_args = {
        "notebook_id": "nb-1",
        "notebook_id": "nb-1",
        "is_new": True,
        "title": "第一问",
        "user_message": "第一问",
        "answer": "生成失败：provider 挂了，请稍后重试",
        "sources": [],
        "stages": [],
        "status": "failed",
        "error_code": "internal",
    }
    fail, fail_calls = _fail_spy(turn_args)

    with pytest.raises(RuntimeError, match="provider 挂了"):
        async for _ in TurnRunner(ExplodingExecutor(), store).run(
            _prepared(), state_builder=_state, persist=_persist_spy([]), fail=fail
        ):
            pass

    # 回调拿到的是「异常 + 失败前已收集的产物」，不是空壳
    assert len(fail_calls) == 1
    exc, outcome = fail_calls[0]
    assert isinstance(exc, RuntimeError) and "provider 挂了" in str(exc)
    assert outcome.answer == "前半句", "失败前已经流出的正文要交给服务层"
    # 消息恰好写一次，参数原样传下去
    assert store.write_calls == [turn_args]
    # 运行记录一条 failed，error_code 与消息同一口径（来自同一个分类函数）
    assert len(store.runs) == 1
    run = store.runs[0]
    assert run["status"] == "failed"
    assert run["error_code"] == "internal"
    assert run["attempt_no"] == 1
    assert run["step_count"] == 1
    # 失败前已发出的 token 帧计入；没发出的 done 帧不算
    assert run["frame_count"] == 1
    # 出过 token 就有首字可测；整轮耗时到失败点为止
    assert run["first_token_ms"] is not None
    assert run["total_ms"] is not None


@pytest.mark.asyncio
async def test_failure_callback_returning_none_writes_run_only():
    """重新生成失败：消息一行不动（旧回答原样保留），只补一条 failed 运行记录。"""
    store = RecordingStore()
    fail, fail_calls = _fail_spy(None)

    with pytest.raises(RuntimeError, match="provider 挂了"):
        async for _ in TurnRunner(ExplodingExecutor(), store).run(
            _prepared(), state_builder=_state, persist=_persist_spy([]), fail=fail
        ):
            pass

    assert len(fail_calls) == 1
    assert store.write_calls == [], "重新生成失败不许动 messages"
    assert [run["status"] for run in store.runs] == ["failed"]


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

@pytest.mark.asyncio
async def test_failure_callback_error_does_not_replace_original_exception():
    """失败回调自己炸了，抛给接口层的仍必须是原始异常。

    否则用户看到的错误码会变成「回调失败」的分类（internal），真正的上游错误
    被盖掉；运行记录也应当按原始异常分类。
    """
    store = RecordingStore()

    def broken_fail(exc, outcome):
        raise ValueError("拼失败参数时炸了")

    with pytest.raises(RuntimeError, match="provider 挂了"):
        async for _frame in TurnRunner(ExplodingExecutor(), store).run(
            _prepared(),
            state_builder=_state,
            persist=_persist_spy([]),
            fail=broken_fail,
        ):
            pass

    assert store.runs[-1]["status"] == "failed"
    assert store.runs[-1]["error_code"] == "internal"

class _ExplodingWriteStore(RecordingStore):
    """write_turn 抛错：模拟「消息写库失败」。"""

    async def write_turn(self, **kwargs):
        self.write_calls.append(kwargs)
        raise RuntimeError("db down")


class _SlowWriteStore(RecordingStore):
    """write_turn 开始后挂住：模拟「写库事务被取消、回滚」。"""

    def __init__(self) -> None:
        super().__init__()
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def write_turn(self, **kwargs):
        self.write_calls.append(kwargs)
        self.started.set()
        await self.release.wait()


class _BlockingRunStore(RecordingStore):
    """消息已写完、运行记录挂住：模拟「成功落库后、收尾前被取消」。"""

    def __init__(self) -> None:
        super().__init__()
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def write_run(self, **kwargs):
        self.started.set()
        await self.release.wait()
        await super().write_run(**kwargs)


@pytest.mark.asyncio
async def test_success_write_failure_is_recorded_as_failure_not_interrupt():
    """消息写库失败属于「这一轮失败」，不能落成「已中断」。"""
    executor = ScriptedExecutor(
        [("custom", events.token("正文")), ("values", {"final_response": "正文"})]
    )
    store = _ExplodingWriteStore()

    def fail(exc, outcome):
        return {"notebook_id": "nb-1", "answer": "失败说明", "status": "failed"}

    with pytest.raises(RuntimeError, match="db down"):
        async for _frame in TurnRunner(executor, store).run(
            _prepared(),
            state_builder=_state,
            persist=_persist_spy([]),
            fail=fail,
        ):
            pass
    await _drain_background()

    assert [run["status"] for run in store.runs] == ["failed"]
    # 成功写库失败一次（没带 status，默认 ok）+ 失败路径补写一次 failed
    assert [call.get("status", "ok") for call in store.write_calls] == ["ok", "failed"]


@pytest.mark.asyncio
async def test_cancel_during_success_write_falls_back_to_interrupted():
    """写库事务被取消会回滚：这一轮没有终态，必须补一条「已中断」。"""
    executor = ScriptedExecutor(
        [("custom", events.token("正文")), ("values", {"final_response": "正文"})]
    )
    store = _SlowWriteStore()

    async def consume():
        async for _frame in TurnRunner(executor, store).run(
            _prepared(), state_builder=_state, persist=_persist_spy([])
        ):
            pass

    task = asyncio.create_task(consume())
    await store.started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    store.release.set()
    await _drain_background()

    assert [run["status"] for run in store.runs] == ["interrupted"]
    # 没有 interrupt 回调时只写运行记录；消息写入这一次被取消（真实库会回滚）
    assert [call.get("status", "ok") for call in store.write_calls] == ["ok"]


@pytest.mark.asyncio
async def test_cancel_after_write_succeeded_does_not_add_interrupted_row():
    """消息已写好、收尾阶段取消：终态已认领，不能再补一条「已中断」。"""
    executor = ScriptedExecutor(
        [("custom", events.token("正文")), ("values", {"final_response": "正文"})]
    )
    store = _BlockingRunStore()

    async def consume():
        async for _frame in TurnRunner(executor, store).run(
            _prepared(), state_builder=_state, persist=_persist_spy([])
        ):
            pass

    task = asyncio.create_task(consume())
    await store.started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    store.release.set()
    await _drain_background()

    assert len(store.write_calls) == 1
    assert store.write_calls[0].get("status", "ok") == "ok"
    assert all(run["status"] != "interrupted" for run in store.runs)

class _StallingExecutor:
    """按给定延迟逐帧产出：用来触发首字 / 分片 / 整轮超时。"""

    def __init__(self, delays: list[float]) -> None:
        self._delays = delays

    async def astream(self, state, stream_mode=None):
        for delay in self._delays:
            await asyncio.sleep(delay)
            yield "custom", events.token("片")


@pytest.mark.asyncio
async def test_first_token_timeout_is_recorded_as_failed_run():
    """首字超过上限：抛 TimeoutError，运行记录记 failed + upstream_timeout。"""
    store = RecordingStore()
    runner = TurnRunner(
        _StallingExecutor([0.2]), store, first_token_timeout=0.01, chunk_timeout=1, total_timeout=5
    )

    with pytest.raises(TimeoutError):
        async for _frame in runner.run(
            _prepared(), state_builder=_state, persist=_persist_spy([])
        ):
            pass
    await _drain_background()

    assert [run["status"] for run in store.runs] == ["failed"]
    assert store.runs[0]["error_code"] == "upstream_timeout"


@pytest.mark.asyncio
async def test_total_timeout_cuts_a_slow_trickle():
    """整轮总闸先到：即使每片都没超时，也不许无限拖下去。"""
    store = RecordingStore()
    runner = TurnRunner(
        _StallingExecutor([0.02] * 6), store, first_token_timeout=1, chunk_timeout=1, total_timeout=0.05
    )

    with pytest.raises(TimeoutError):
        async for _frame in runner.run(
            _prepared(), state_builder=_state, persist=_persist_spy([])
        ):
            pass
    await _drain_background()

    assert [run["status"] for run in store.runs] == ["failed"]
    assert store.runs[0]["error_code"] == "upstream_timeout"

@pytest.mark.asyncio
async def test_first_token_deadline_is_not_reset_by_progress_frames():
    """首字闸从开跑算起：前面的 stage 帧不能把 60s（这里 0.05s）重新充满。"""
    class StageThenToken:
        async def astream(self, state, stream_mode=None):
            await asyncio.sleep(0.03)
            yield "custom", events.stage("retrieve", None)
            await asyncio.sleep(0.03)
            yield "custom", events.token("迟到的首字")

    store = RecordingStore()
    runner = TurnRunner(
        StageThenToken(), store, first_token_timeout=0.05, chunk_timeout=5, total_timeout=5
    )

    with pytest.raises(TimeoutError):
        async for _frame in runner.run(
            _prepared(), state_builder=_state, persist=_persist_spy([])
        ):
            pass
    await _drain_background()

    assert store.runs[0]["error_code"] == "upstream_timeout"


@pytest.mark.asyncio
async def test_chunk_gap_timeout_after_first_token():
    """首字到了之后，相邻分片之间也不能无限等。"""
    class TokenThenStall:
        async def astream(self, state, stream_mode=None):
            yield "custom", events.token("首字")
            await asyncio.sleep(0.05)
            yield "custom", events.token("迟到的分片")

    store = RecordingStore()
    runner = TurnRunner(
        TokenThenStall(), store, first_token_timeout=1, chunk_timeout=0.02, total_timeout=5
    )

    with pytest.raises(TimeoutError):
        async for _frame in runner.run(
            _prepared(), state_builder=_state, persist=_persist_spy([])
        ):
            pass
    await _drain_background()

    assert store.runs[0]["error_code"] == "upstream_timeout"


@pytest.mark.asyncio
async def test_timeout_writes_failed_message_with_code():
    """超时不仅记运行记录，也要写 failed 消息行（用户能点重试）。"""
    store = RecordingStore()

    def fail(exc, outcome):
        return {
            "notebook_id": "nb-1",
            "answer": "生成失败：上游响应超时，请稍后重试",
            "status": "failed",
            "error_code": "upstream_timeout",
        }

    runner = TurnRunner(
        _StallingExecutor([0.2]), store, first_token_timeout=0.01, chunk_timeout=1, total_timeout=5
    )
    with pytest.raises(TimeoutError):
        async for _frame in runner.run(
            _prepared(), state_builder=_state, persist=_persist_spy([]), fail=fail
        ):
            pass
    await _drain_background()

    assert [call["status"] for call in store.write_calls] == ["failed"]
    assert store.write_calls[0]["error_code"] == "upstream_timeout"
