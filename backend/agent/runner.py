"""回合执行器：跑图 → 收产物 → 整轮落库 → 写运行记录 → 收尾帧（ADR-002 §二.1）。

这一层只做一件事：把「一轮对话从进图到入库」的顺序钉死，而且只认两个协议
（agent/ports.py）：一个跑图、一个落库。它不知道数据库是哪一家、不知道学习模式
是什么、也不 import 服务层——服务层把「这一轮是谁」翻成 write_turn 的关键字参数
（persist 回调），执行器只负责把循环产物填进去。

顺序（不能换）：

    建状态 → 记开始时间 → 遍历 (mode, chunk)
        ├─ custom：累积 token / sources / stage，累计帧数，原样 yield 给传输层
        └─ 其它：记下最后一份完整状态（values）
    → 整轮跑完才落库（persist 在 async for 之后，不在 finally 里）
    → 记结束时间，写一条成功终态的运行记录（生成记录写失败不影响本轮）
    → 最后 yield done 帧

计时口径：首字 = 从开跑（第一次 astream 之前）到第一帧 token 的毫秒数；
整轮 = 到 write_turn 返回为止（不含写运行记录自己的耗时）。一个 token 帧都
没有时首字为 None——那一轮没有「首字」可言，不能填 0 假装测到了。

取消语义：落库这一行**不在 finally 里**。客户端断开时这个异步生成器被 close，
循环之后的代码根本不会执行，于是取消 = 本轮不留痕（消息与运行记录都不写）；
挪进 finally 就会写一半。
"""

from __future__ import annotations

import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import Any

import structlog

from agent import events
from agent.ports import TurnExecutor, TurnStore
from domain import RUN_STATUS_COMPLETED

logger = structlog.get_logger()

# 图的两种输出流：custom = 节点写的事件，values = 每个节点之后的完整状态。
# 前者驱动 SSE，后者给收尾帧取 knowledge_points / selected_tools。
STREAM_MODES = ["custom", "values"]

# 运行记录的状态只有终态（ADR-002 §二.6）。failed 的写入不在本切片：失败写库
# 是另一条路径，这里只登记成功轮；词表在 domain.py。


@dataclass(frozen=True)
class TurnOutcome:
    """一轮执行器跑完之后的产物。persist 回调按它拼 write_turn 的参数。

    answer 是「用户实际看到的 token 序列」拼起来的正文（取不到时回落到
    final_state["final_response"]）；sources / stages 是循环中累积的展示材料；
    final_state 原样带出，供收尾帧与 selected_tools 使用。
    """

    answer: str
    sources: list[dict]
    stages: list[str]
    final_state: dict


# persist：产物 → store.write_turn 的关键字参数。写库这一步留在执行器里，
# 「这一轮是谁」（会话 id、标题、是否新会话、是否重新生成）由服务层在这里补上。
PersistArgs = Callable[[TurnOutcome], dict[str, Any]]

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
    """把一次图执行收敛成「一个事件流 + 恰好一次落库 + 一条成功运行记录」。"""

    def __init__(
        self,
        executor: TurnExecutor,
        store: TurnStore,
        *,
        clock: Callable[[], float] | None = None,
    ) -> None:
        """clock 是可替换的单调时钟（默认 time.perf_counter）。

        计时必须可测：注入假时钟后，首字 / 整轮耗时只取决于假时钟怎么走，
        测试不用真的等一段时间。
        """
        self._executor = executor
        self._store = store
        self._clock = clock or time.perf_counter

    async def run(
        self,
        prepared: Any,
        *,
        state_builder: Callable[[Any], dict],
        persist: PersistArgs,
        on_event: EventListener | None = None,
    ) -> AsyncIterator[dict]:
        """跑一轮，逐帧产出事件，最后落库并产出 done 帧。

        ``prepared`` 是不透明的「本轮上下文」：只有 state_builder 读它，执行器
        不解释它的字段。收尾帧的会话 id 取自状态（``state["conversation_id"]``，
        由 _initial_state 填入），所以 done 帧与落库用的是同一个 id。
        """
        state = state_builder(prepared)
        started_at = self._clock()

        final_state: dict = {}
        answer_parts: list[str] = []
        sources: list[dict] = []
        # 本轮经过的阶段（中文文案，按到达顺序去重）。落库后历史会话也能看到流程。
        stage_labels: list[str] = []
        # 首帧 token 的时刻（None = 这一轮一个 token 帧都没有，没有「首字」可言）
        first_token_at: float | None = None
        # 实际转发给传输层的帧数（done 帧在收尾时 +1）
        frame_count = 0

        async for mode, chunk in self._executor.astream(
            state, stream_mode=STREAM_MODES
        ):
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

        # 作答正文以「用户实际看到的 token 序列」为准；两者本应一致，取不到时回落到状态
        outcome = TurnOutcome(
            answer="".join(answer_parts) or final_state.get("final_response", ""),
            sources=sources,
            stages=stage_labels,
            final_state=final_state,
        )

        # 整轮成功才落库。这一行必须在 async for 之后、**不能**挪进 finally：
        # 客户端断开时异步生成器被 close，这里的代码根本不会执行，取消因此等于
        # 「本轮不留痕」；放进 finally 就会写一半，用户刷新看到半截回答。
        await self._store.write_turn(**persist(outcome))

        # 消息写完再记一条终态运行记录：它是度量（首字 / 整轮 / 帧数），不是回答的
        # 一部分。整轮耗时到这里为止，不把写记录自己的耗时算进去。
        await self._record_run(
            state["conversation_id"],
            started_at=started_at,
            first_token_at=first_token_at,
            finished_at=self._clock(),
            frame_count=frame_count + 1,  # done 帧也在收尾时发出去
        )

        frame = events.done(
            conversation_id=state["conversation_id"],
            knowledge_points=final_state.get("knowledge_points", []),
            selected_tools=final_state.get("selected_tools", []),
        )
        self._notify(on_event, frame)
        yield frame

    async def _record_run(
        self,
        conversation_id: str,
        *,
        started_at: float,
        first_token_at: float | None,
        finished_at: float,
        frame_count: int,
    ) -> None:
        """写成功轮的终态运行记录（只写 completed）。

        写失败只记日志、不上抛：这时回答已经落库、用户也快看到 done 帧了，
        运行记录只是一张度量表——不能让度量写失败把一轮成功对话变成错误。
        （CancelledError 不继承 Exception，取消仍会正常传播。）
        """
        try:
            await self._store.write_run(
                conversation_id=conversation_id,
                status=RUN_STATUS_COMPLETED,
                step_count=1,  # 工具循环落地前，一轮只有一次生成
                first_token_ms=_elapsed_ms(started_at, first_token_at),
                total_ms=_elapsed_ms(started_at, finished_at),
                frame_count=frame_count,
            )
        except Exception as e:
            logger.error(
                "generation_run_write_failed",
                conversation_id=conversation_id,
                error=str(e),
            )

    @staticmethod
    def _notify(on_event: EventListener | None, frame: dict) -> None:
        """把帧递给观测点。没有观测点就什么都不做（默认路径零开销、零改变）。"""
        if on_event is not None:
            on_event(frame)
