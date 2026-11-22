"""回合执行器：跑图 → 收产物 → 整轮落库 → 收尾帧（ADR-002 §二.1）。

这一层只做一件事：把「一轮对话从进图到入库」的顺序钉死，而且只认两个协议
（agent/ports.py）：一个跑图、一个落库。它不知道数据库是哪一家、不知道学习模式
是什么、也不 import 服务层——服务层把「这一轮是谁」翻成 write_turn 的关键字参数
（persist 回调），执行器只负责把循环产物填进去。

顺序（不能换）：

    建状态 → 遍历 (mode, chunk)
        ├─ custom：累积 token / sources / stage，原样 yield 给传输层
        └─ 其它：记下最后一份完整状态（values）
    → 整轮跑完才落库（persist 在 async for 之后，不在 finally 里）
    → 最后 yield done 帧

取消语义：落库这一行**不在 finally 里**。客户端断开时这个异步生成器被 close，
循环之后的代码根本不会执行，于是取消 = 本轮不留痕；挪进 finally 就会写一半。
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import Any

from agent import events
from agent.ports import TurnExecutor, TurnStore

# 图的两种输出流：custom = 节点写的事件，values = 每个节点之后的完整状态。
# 前者驱动 SSE，后者给收尾帧取 knowledge_points / selected_tools。
STREAM_MODES = ["custom", "values"]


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


class TurnRunner:
    """把一次图执行收敛成「一个事件流 + 恰好一次落库」。"""

    def __init__(self, executor: TurnExecutor, store: TurnStore) -> None:
        self._executor = executor
        self._store = store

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

        final_state: dict = {}
        answer_parts: list[str] = []
        sources: list[dict] = []
        # 本轮经过的阶段（中文文案，按到达顺序去重）。落库后历史会话也能看到流程。
        stage_labels: list[str] = []

        async for mode, chunk in self._executor.astream(
            state, stream_mode=STREAM_MODES
        ):
            if mode == "custom":
                # 节点写的帧原样转发：这里只做累积，不重排、不改写
                if isinstance(chunk, dict) and "type" in chunk:
                    if chunk["type"] == "token":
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

        frame = events.done(
            conversation_id=state["conversation_id"],
            knowledge_points=final_state.get("knowledge_points", []),
            selected_tools=final_state.get("selected_tools", []),
        )
        self._notify(on_event, frame)
        yield frame

    @staticmethod
    def _notify(on_event: EventListener | None, frame: dict) -> None:
        """把帧递给观测点。没有观测点就什么都不做（默认路径零开销、零改变）。"""
        if on_event is not None:
            on_event(frame)
