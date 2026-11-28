"""回合执行器认识的两个外部依赖（ADR-002 §二.1 的依赖方向）。

执行器（agent/runner.py）只知道三样东西：本轮上下文、一个产出事件的处理器、
一个存储接口。这里的两个 Protocol 就是后两样的形状：

    TurnExecutor    跑图：产出 (mode, chunk)，与 LangGraph 的 astream 同形
    TurnStore       落库：只声明执行器用到的两个写方法，与真实仓储同形

为什么是 Protocol 而不是 import 具体实现：依赖只能向下，执行器在业务层，
LangGraph 与 Postgres 在适配层。执行器 import 它们，等于把适配层钉进回合逻辑里，
换成本地存储就得改执行器。两边各自满足形状即可，执行器一行不用动。

TurnStore 的两个方法都是 ChatRepository 的镜像：改一边必须改另一边。
tests/test_runner.py 里有两条签名比对用例守着这个漂移。
"""

from __future__ import annotations

from typing import Any, AsyncIterator, Protocol

from domain import MESSAGE_STATUS_OK


class TurnExecutor(Protocol):
    """图执行器：按 stream_mode 产出 ``(mode, chunk)`` 的异步流。

    两种 mode 与 events.py 的分工一致：

    - ``custom``：节点写的帧（stage / sources / token），原样转发给前端；
    - ``values``：该步之后的完整状态，收尾时取 knowledge_points / selected_tools。

    默认值写 ``...``（"不传"），因为 LangGraph 自己的 stream_mode 默认是
    ``"updates"``：执行器总是显式传 STREAM_MODES，这里不替它猜默认值。
    """

    def astream(
        self,
        state: dict[str, Any],
        *,
        stream_mode: list[str] | str | None = ...,
    ) -> AsyncIterator[tuple[str, Any]]:
        ...


class TurnStore(Protocol):
    """回合存储：把整轮问答一次写进库。

    关键字、顺序、默认值都与 ChatRepository.write_turn 逐字一致，所以真实仓储
    与测试里的内存替身都能直接填进来；执行器因此不需要认识"仓储"这个概念，
    只要一个能收下这一轮产物的方法。
    """

    async def write_turn(
        self,
        *,
        notebook_id: str,
        answer: str,
        user_message: str | None = None,
        user_file_ids: list[str] | None = None,
        sources: list[dict] | None = None,
        stages: list[str] | None = None,
        selected_tools: list[str] | None = None,
        replace_last_assistant: bool = False,
        status: str = MESSAGE_STATUS_OK,
        error_code: str | None = None,
    ) -> None:
        """写一轮问答。失败轮也走这里：status=failed + error_code，正文是失败说明。

        失败与成功必须同一形态（同一个事务写完提问 + 回答），否则「重试替换该行」
        与「历史里看到失败行」两件事都失去依据。

        `user_file_ids` 是这一轮的检索范围（None = 全部资料），落在提问行上。
        """
        ...

    async def write_run(
        self,
        *,
        notebook_id: str,
        status: str,
        attempt_no: int = 1,
        step_count: int = 1,
        message_id: str | None = None,
        error_code: str | None = None,
        first_token_ms: int | None = None,
        total_ms: int | None = None,
        frame_count: int | None = None,
    ) -> None:
        """写一条生成终态记录：只写 completed / failed，从不写 running。

        参数形状与 ChatRepository.write_run 逐字一致。执行器在成功轮里只用
        notebook_id + status + 三个数字（首字耗时、整轮耗时、帧数）。
        """
        ...
