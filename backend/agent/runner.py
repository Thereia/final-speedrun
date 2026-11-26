"""回合执行器：跑图 → 收产物 → 整轮落库 → 写运行记录 → 收尾帧（ADR-002 §二.1）。

这一层只做一件事：把「一轮对话从进图到入库」的顺序钉死，而且只认两个协议
（agent/ports.py）：一个跑图、一个落库。它不知道数据库是哪一家、不知道学习模式
是什么、也不 import 服务层——服务层把「这一轮是谁」翻成 write_turn 的关键字参数
（persist / fail 回调），执行器只负责把循环产物填进去。

成功顺序（不能换）：

    建状态 → 记开始时间 → 遍历 (mode, chunk)
        ├─ custom：累积 token / sources / stage，累计帧数，原样 yield 给传输层
        └─ 其它：记下最后一份完整状态（values）
    → 整轮跑完才落库（persist 在 async for 之后，不在 finally 里）
    → 记结束时间，写一条成功终态的运行记录（生成记录写失败不影响本轮）
    → 最后 yield done 帧

失败顺序（ADR-002 切片三 B1：失败轮留痕，重新抛出）：

    async for 抛非取消异常
        → 用失败前已收集的产物调 fail 回调
        → 回调给了参数就写消息（与成功同一形态：整轮一个事务）
        → 写一条 failed 运行记录（error_code 与消息行同一分类函数）
        → 原样重新抛出，接口层照旧发 error 帧

「重新生成失败不动 messages」由服务层的 fail 回调返回 None 表达，执行器不判断
是不是重新生成。写消息 / 写运行记录各自吞异常只记日志：失败路径的最后一步必须
是把**原始**异常抛回去，不能被「写库也失败」覆盖成另一个错误。

计时口径：首字 = 从开跑（第一次 astream 之前）到第一帧 token 的毫秒数；
整轮 = 到 write_turn 返回为止（失败轮是到异常发生的那一刻为止，不含写库耗时）。
一个 token 帧都没有时首字为 None——那一轮没有「首字」可言，不能填 0 假装测到了。

取消语义（ADR-002：取消 = 留下「已中断」痕迹）：客户端断开时生成器被 close，
成功落库那一行不会执行；finally 里把「已中断」写库甩给一个独立任务（取消语境里
await 会立刻再抛 CancelledError，直接 await 跑不到）。CancelledError 不继承
Exception，所以失败分支不会把取消误判成失败。
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import Any

import structlog

from agent import events
from agent.failures import ERROR_CODE_CANCELLED, error_code_for
from agent.ports import TurnExecutor, TurnStore
from config import get_settings
from domain import RUN_STATUS_COMPLETED, RUN_STATUS_FAILED, RUN_STATUS_INTERRUPTED

logger = structlog.get_logger()

# 图的两种输出流：custom = 节点写的事件，values = 每个节点之后的完整状态。
# 前者驱动 SSE，后者给收尾帧取 knowledge_points / selected_tools。
STREAM_MODES = ["custom", "values"]

# 运行记录的状态只有终态（ADR-002 §二.6）：成功 completed、失败 failed、
# 取消 interrupted；从不预写 running。步数来自最终状态里的工具往返轮数。


@dataclass(frozen=True)
class TurnOutcome:
    """一轮执行器跑完后（或失败时）的产物：persist / fail 回调按它拼写库参数。

    answer 是「用户实际看到的 token 序列」拼起来的正文（取不到时回落到
    final_state["final_response"]）；sources / stages 是循环中累积的展示材料；
    final_state 原样带出，供收尾帧与 selected_tools 使用。失败时 answer 是失败前
    已经流出的半截正文——服务层不会把它写进库（失败正文换文案），但排查时要看它。
    """

    answer: str
    sources: list[dict]
    stages: list[str]
    final_state: dict


# persist：产物 → store.write_turn 的关键字参数。写库这一步留在执行器里，
# 「这一轮是谁」（会话 id、标题、是否新会话、是否重新生成）由服务层在这里补上。
PersistArgs = Callable[[TurnOutcome], dict[str, Any]]

# fail：异常 + 失败前已收集的产物 → 要写的消息参数；None 表示只写运行记录。
# 「重新生成失败不动 messages」是服务层返回 None 表达的，执行器不判断 regenerate。
FailArgs = Callable[[Exception, TurnOutcome], dict[str, Any] | None]

# interrupt：被取消时已收集的产物 → 要写的消息参数；None 表示只写运行记录。
# 与 fail 同形但不带异常，因为取消不是错误。
InterruptArgs = Callable[[TurnOutcome], dict[str, Any] | None]

# 取消发生在协程被取消的上下文里，await 一进去就会被再次取消；写库只能甩给
# 独立任务。这里持有引用，避免任务被垃圾回收提前取消。
_BACKGROUND_TASKS: set[asyncio.Task[None]] = set()


async def drain_background_writes() -> None:
    """等所有「已中断」写库任务结束（进程退出前调用，测试用它替代 sleep）。"""
    # 逐个 await 并显式 discard：await 一个已完成的任务不会让出事件循环，
    # 用 gather 套 while 会在「任务已完成、done 回调还没跑」时原地空转。
    while _BACKGROUND_TASKS:
        task = next(iter(_BACKGROUND_TASKS))
        try:
            await task
        except BaseException:  # 任务内部已吞异常，这里只防取消
            pass
        _BACKGROUND_TASKS.discard(task)

# on_event：每产出一帧之后的观测点（日志 / 计数）。它只**看**帧，不改变帧。
EventListener = Callable[[dict], None]


def _elapsed_ms(started_at: float, ended_at: float | None) -> int | None:
    """两个 perf_counter 读数之间的毫秒数；没有终点时返回 None。"""
    if ended_at is None:
        return None
    # 有终点就至少记 1ms：0 与 None 的语义不同——0 会被读成「测到了但几乎为零」，
    # None 才是「没有这个测量」（例如一个 token 帧都没有的首字）。
    return max(1, int(round((ended_at - started_at) * 1000)))


class TurnRunner:
    """把一次图执行收敛成「一个事件流 + 一条终态运行记录」。

    成功：恰好一次 write_turn + 一条 completed run + done 帧。
    失败：按 fail 回调写一次 write_turn（可为 0 次）+ 一条 failed run，然后原样抛出。
    取消：按 interrupt 回调写一次 write_turn（可为 0 次）+ 一条 interrupted run。
    """

    def __init__(
        self,
        executor: TurnExecutor,
        store: TurnStore,
        *,
        clock: Callable[[], float] | None = None,
        first_token_timeout: float | None = None,
        chunk_timeout: float | None = None,
        total_timeout: float | None = None,
    ) -> None:
        """clock 是可替换的单调时钟（默认 time.perf_counter）。

        计时必须可测：注入假时钟后，首字 / 整轮耗时只取决于假时钟怎么走，
        测试不用真的等一段时间。
        """
        self._executor = executor
        self._store = store
        self._clock = clock or time.perf_counter
        # 懒取 Settings：模块导入时就固化数值会让 .env / 测试的 monkeypatch 失效
        settings = get_settings()
        self._first_token_timeout = (
            first_token_timeout
            if first_token_timeout is not None
            else settings.chat_first_token_timeout_s
        )
        self._chunk_timeout = (
            chunk_timeout if chunk_timeout is not None else settings.chat_chunk_timeout_s
        )
        self._total_timeout = (
            total_timeout if total_timeout is not None else settings.chat_total_timeout_s
        )

    async def run(
        self,
        prepared: Any,
        *,
        state_builder: Callable[[Any], dict],
        persist: PersistArgs,
        fail: FailArgs | None = None,
        interrupt: InterruptArgs | None = None,
        on_event: EventListener | None = None,
    ) -> AsyncIterator[dict]:
        """跑一轮，逐帧产出事件，最后落库并产出 done 帧；失败则留痕后重新抛出。

        ``prepared`` 是不透明的「本轮上下文」：只有 state_builder 读它，执行器
        不解释它的字段。收尾帧的笔记本 id 取自状态（``state["notebook_id"]``，
        由 _initial_state 填入），所以 done 帧与落库用的是同一个 id。

        异常只包住 ``async for`` 这一圈：成功落库、写运行记录、发 done 帧抛出的
        异常属于「收尾失败」，不是「图失败」，不能再走一遍失败写库。
        """
        state = state_builder(prepared)
        started_at = self._clock()
        # 本轮总闸写进状态，让节点能把「这次模型调用的上界」算出来。
        #
        # 为什么不直接用 started_at：它是可注入时钟（默认 perf_counter），与
        # llm.policy 的 deadline 域（time.monotonic）不是同一个基准，两个域的绝对
        # 时刻相减没有意义。这里只借 total_timeout 这个时长，时刻自己取 monotonic。
        state["turn_deadline_at"] = time.monotonic() + self._total_timeout

        final_state: dict = {}
        answer_parts: list[str] = []
        sources: list[dict] = []
        # 本轮经过的阶段（中文文案，按到达顺序去重）。落库后历史会话也能看到流程。
        stage_labels: list[str] = []
        # 首帧 token 的时刻（None = 这一轮一个 token 帧都没有，没有「首字」可言）
        first_token_at: float | None = None
        # 实际转发给传输层的帧数（done 帧在收尾时 +1）
        frame_count = 0

        terminal_claimed = False
        try:
            try:
                iterator = self._executor.astream(
                    state, stream_mode=STREAM_MODES
                ).__aiter__()
                while True:
                    # 首字与分片各有一个等待上限，整轮另有一把总闸；取最小值，
                    # 总闸先到仍报 TimeoutError（分类为上游超时）。
                    elapsed = self._clock() - started_at
                    if first_token_at is None:
                        # 首字闸从「开跑」算起，不能被前面的 stage/sources 帧重置
                        wait_for = self._first_token_timeout - elapsed
                    else:
                        wait_for = self._chunk_timeout
                    remaining = self._total_timeout - elapsed
                    if remaining <= 0 or wait_for <= 0:
                        raise TimeoutError(
                            "整轮生成超时" if remaining <= 0 else "首字等待超时"
                        )
                    try:
                        mode, chunk = await asyncio.wait_for(
                            iterator.__anext__(), timeout=min(wait_for, remaining)
                        )
                    except StopAsyncIteration:
                        break
                    if mode == "custom":
                        # 节点写的帧原样转发：这里只做累积，不重排、不改写
                        if isinstance(chunk, dict) and "type" in chunk:
                            if chunk["type"] == "token":
                                if first_token_at is None:
                                    first_token_at = self._clock()
                                answer_parts.append(chunk.get("text", ""))
                            elif chunk["type"] == "sources":
                                sources = chunk.get("sources", [])
                            elif chunk["type"] == "stage":
                                # 阶段文案 + 该步拿到的真实数据，拼成一行存库。
                                # 只存节点名的话，历史会话里的「本轮流程」永远只有六个固定词。
                                label = chunk.get("label")
                                if label:
                                    detail = chunk.get("detail")
                                    text = f"{label} · {detail}" if detail else label
                                    if text not in stage_labels:
                                        stage_labels.append(text)
                            frame_count += 1
                            self._notify(on_event, chunk)
                            yield chunk
                    else:
                        final_state = chunk
            except Exception as exc:
                # CancelledError 不继承 Exception：取消仍走「生成器被 close」那条路。
                # 失败路径必须先写库再抛，否则接口层发出 error 帧、用户点重试时库里
                # 没有那条提问（重新生成则会把上一题再跑一遍）。
                terminal_claimed = True
                await self._write_failure(
                    state["notebook_id"],
                    exc,
                    self._outcome(answer_parts, sources, stage_labels, final_state),
                    fail=fail,
                    started_at=started_at,
                    first_token_at=first_token_at,
                    finished_at=self._clock(),
                    frame_count=frame_count,
                )
                raise

            # 作答正文以「用户实际看到的 token 序列」为准；两者本应一致，取不到时回落到状态
            outcome = self._outcome(answer_parts, sources, stage_labels, final_state)

            # 先认领终态再写库：写库这两个 await 期间若被取消或抛错，finally
            # 不能再补一条「已中断」——同一轮会变成两条 assistant。
            terminal_claimed = True
            try:
                # 这一行必须在 async for 之后：客户端断开时生成器 close，循环之后
                # 的代码不会执行，由 finally 的独立任务写「已中断」。
                await self._store.write_turn(**persist(outcome))
            except asyncio.CancelledError:
                # 写库事务被取消会回滚（storage/database.py 里显式 rollback），
                # 这一轮此时没有任何终态；交回 finally 写「已中断」。
                terminal_claimed = False
                raise
            except Exception as write_exc:
                # 写库失败属于「这一轮失败」，不是取消：走失败留痕，再原样上抛。
                await self._write_failure(
                    state["notebook_id"],
                    write_exc,
                    outcome,
                    fail=fail,
                    started_at=started_at,
                    first_token_at=first_token_at,
                    finished_at=self._clock(),
                    frame_count=frame_count,
                )
                raise

            # 消息写完再记一条终态运行记录：它是度量（首字 / 整轮 / 帧数），不是回答的
            # 一部分。整轮耗时到这里为止，不把写记录自己的耗时算进去。
            await self._record_run(
                state["notebook_id"],
                status=RUN_STATUS_COMPLETED,
                started_at=started_at,
                first_token_at=first_token_at,
                finished_at=self._clock(),
                frame_count=frame_count + 1,  # done 帧也在收尾时发出去
                # 步数 = 工具往返轮数 + 首轮生成；工具循环落地后不再是常数 1
                step_count=max(1, int(outcome.final_state.get("tool_rounds", 0)) + 1),
            )

            frame = events.done(
                notebook_id=state["notebook_id"],
                knowledge_points=final_state.get("knowledge_points", []),
                selected_tools=final_state.get("selected_tools", []),
                invalid_citations=final_state.get("invalid_citations", []),
            )
            self._notify(on_event, frame)
            yield frame
        finally:
            # 生成器被 close（客户端断开 / 任务取消）时，走到这里说明终态还没被
            # 认领：成功、失败路径都在第一个 await 之前把 terminal_claimed 置真。
            # 取消语境里 await 会立刻再抛 CancelledError，所以只能把写库甩给独立
            # 任务；进程退出前由 drain_background_writes 等它跑完。
            if not terminal_claimed:
                self._schedule_interrupt(
                    state["notebook_id"],
                    self._outcome(answer_parts, sources, stage_labels, final_state),
                    interrupt=interrupt,
                    started_at=started_at,
                    first_token_at=first_token_at,
                    finished_at=self._clock(),
                    frame_count=frame_count,
                )

    def _schedule_interrupt(
        self,
        notebook_id: str,
        outcome: TurnOutcome,
        *,
        interrupt: InterruptArgs | None,
        started_at: float,
        first_token_at: float | None,
        finished_at: float,
        frame_count: int,
    ) -> None:
        """把「已中断」写库甩给独立任务（取消上下文里不能 await）。"""
        task = asyncio.create_task(
            self._write_interrupted(
                notebook_id,
                outcome,
                interrupt=interrupt,
                started_at=started_at,
                first_token_at=first_token_at,
                finished_at=finished_at,
                frame_count=frame_count,
            )
        )
        _BACKGROUND_TASKS.add(task)
        task.add_done_callback(_BACKGROUND_TASKS.discard)

    async def _write_interrupted(
        self,
        notebook_id: str,
        outcome: TurnOutcome,
        *,
        interrupt: InterruptArgs | None,
        started_at: float,
        first_token_at: float | None,
        finished_at: float,
        frame_count: int,
    ) -> None:
        """写「已中断」：消息（回调给了参数时）+ 一条 interrupted 运行记录。

        与失败路径同一套纪律：两次写入各自吞异常只记日志；取消不是错误，不需要
        向外抛任何东西。半截正文照写——用户已经看到了它，历史里应当一致。
        """
        try:
            if interrupt is not None:
                # 回调自己抛错也要继续写运行记录（与失败路径同一纪律）
                try:
                    args = interrupt(outcome)
                except Exception as e:
                    logger.error(
                        "interrupt_args_failed",
                        notebook_id=notebook_id,
                        error=str(e),
                    )
                    args = None
                if args is not None:
                    try:
                        await self._store.write_turn(**args)
                    except Exception as e:
                        logger.error(
                            "interrupted_turn_write_failed",
                            notebook_id=notebook_id,
                            error=str(e),
                        )
            await self._record_run(
                notebook_id,
                status=RUN_STATUS_INTERRUPTED,
                error_code=ERROR_CODE_CANCELLED,
                started_at=started_at,
                first_token_at=first_token_at,
                finished_at=finished_at,
                frame_count=frame_count,
            )
        except Exception as e:  # 回调本身抛错也不能让任务炸掉
            logger.error(
                "interrupted_turn_failed",
                notebook_id=notebook_id,
                error=str(e),
            )

    @staticmethod
    def _outcome(
        answer_parts: list[str],
        sources: list[dict],
        stage_labels: list[str],
        final_state: dict,
    ) -> TurnOutcome:
        """把循环里累积的东西装成一份产物（成功与失败共用同一口径）。"""
        return TurnOutcome(
            answer="".join(answer_parts) or final_state.get("final_response", ""),
            sources=sources,
            stages=stage_labels,
            final_state=final_state,
        )

    async def _write_failure(
        self,
        notebook_id: str,
        exc: Exception,
        outcome: TurnOutcome,
        *,
        fail: FailArgs | None,
        started_at: float,
        first_token_at: float | None,
        finished_at: float,
        frame_count: int,
    ) -> None:
        """失败路径唯一的写库点：消息（回调给了参数时）→ failed 运行记录。

        两次写入各自吞异常只记日志：调用方随后会把**原始**异常重新抛出，接口层
        照旧发 error 帧。若让写库异常覆盖它，用户看到的文案会变成数据库报错，
        真正的失败原因反而丢了（原始异常仍在日志里）。
        """
        code = error_code_for(exc)
        if fail is not None:
            # 回调本身也可能抛（拼标题、取文案）。它一旦把原始异常盖掉，用户看到的
            # 错误码就会变成「回调失败」的分类——失败路径的最后一步必须是抛出原始
            # 异常，所以这里连同回调一起吞掉、只记日志。
            try:
                args = fail(exc, outcome)
            except Exception as e:
                logger.error(
                    "failure_args_failed",
                    notebook_id=notebook_id,
                    error_code=code,
                    error=str(e),
                )
                args = None
            if args is not None:
                try:
                    await self._store.write_turn(**args)
                except Exception as e:
                    logger.error(
                        "failed_turn_write_failed",
                        notebook_id=notebook_id,
                        error_code=code,
                        error=str(e),
                    )
        await self._record_run(
            notebook_id,
            status=RUN_STATUS_FAILED,
            error_code=code,
            started_at=started_at,
            first_token_at=first_token_at,
            finished_at=finished_at,
            frame_count=frame_count,
            step_count=max(1, int(outcome.final_state.get("tool_rounds", 0)) + 1),
        )

    async def _record_run(
        self,
        notebook_id: str,
        *,
        status: str,
        error_code: str | None = None,
        started_at: float,
        first_token_at: float | None,
        finished_at: float,
        frame_count: int,
        step_count: int = 1,
    ) -> None:
        """写一条终态运行记录（completed / failed / interrupted，从不写 running）。

        写失败只记日志、不上抛：这时回答已经落库（或失败已被处理）、用户也快看到
        done / error 帧了，运行记录只是一张度量表——不能让度量写失败把一轮已经
        定性的对话变成另一个错误。（CancelledError 不继承 Exception，取消仍会
        正常传播。）
        """
        try:
            await self._store.write_run(
                notebook_id=notebook_id,
                status=status,
                error_code=error_code,
                attempt_no=1,  # 重试会新起一行 run，attempt_no 递增留给运行内部的自动重试
                step_count=step_count,
                first_token_ms=_elapsed_ms(started_at, first_token_at),
                total_ms=_elapsed_ms(started_at, finished_at),
                frame_count=frame_count,
            )
        except Exception as e:
            logger.error(
                "generation_run_write_failed",
                notebook_id=notebook_id,
                status=status,
                error=str(e),
            )

    @staticmethod
    def _notify(on_event: EventListener | None, frame: dict) -> None:
        """把帧递给观测点。没有观测点就什么都不做（默认路径零开销、零改变）。"""
        if on_event is not None:
            on_event(frame)
