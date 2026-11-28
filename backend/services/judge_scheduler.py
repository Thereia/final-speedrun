"""判卷后台任务：在途互斥、强引用、关停前 drain（Q5c）。

## 为什么要有这个模块

Q5c 起提交不再等判卷：`services/quiz_submission_service.submit_answer` 落一行
`judge_status='pending'` 就返回，模型调用跑在 `asyncio.create_task` 里。三件事因此
需要一个统一的地方管，而不是散在调用点：

1. **同一行不许判两次。** 重判（`regrade`）仍是同步的（要等结论才回响应），后台任务
   与它可能同时盯上同一行。`_claim_for_regrade` 那条 UPDATE 对**滞留 pending** 是彻底
   no-op（行本来就是 pending、`judge_reason` / `judge_verdict` 都已是 NULL），靠它互斥
   两个并发请求会双双拿到 claim、各买一次模型调用。所以互斥物是**进程内在途集合**
   `_inflight`：先占住，再改状态，再调模型。
2. **强引用。** `asyncio` 对任务只保留弱引用，没人引用它的任务可能在跑完之前被回收
   （官方文档原话：Save a reference to the result of this function）。`_pending` 就是
   那个引用，别删。
3. **关停要等它真的停下。** `cancel()` 只是「请求取消」，不 await 的话任务会带着未
   提交事务活到 `close_db()` 之后，日志一片 `Event loop is closed`。`drain_judge_tasks`
   由 lifespan 和测试共用同一个函数。

## 这份锁只在单进程下成立

当前是 `uvicorn main:app`（没有 `--workers`），一个进程一份 `_inflight`，锁是真的。
**多进程部署时这份进程内锁失效**：每个 worker 各有一份集合，两个 worker 会同时判
同一行。那时要给 `user_quiz_history` 加一列 `judge_claim_at`，用带过期时间的 CAS
代替它——列名现在就写在这里，免得下一个人重新设计一遍。

## 为什么 `stale` 的判据也在这里

「滞留」是判卷这个概念自己的状态（`pending` 但没有人在判），三处都要它：详情的
`latest_attempt.stale`（前端据此停轮询、给重判按钮）、`regrade` 的准入、统计里
`judging` / `unjudged` 的拆分。常数与判据只写一份，别在每一处各算一次。
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from functools import partial

import structlog

logger = structlog.get_logger()

# 判卷状态字面量。定义在这里是因为「判卷」这件事的状态机就是这一份；写入方仍是
# `services/quiz_submission_service.py`（它把这三个词写进库）。
JUDGE_DONE = "done"
JUDGE_PENDING = "pending"
JUDGE_FAILED = "failed"

# 滞留门槛：`pending` 超过这么久还没结论，就当「那一轮已经死了」（进程被 kill、
# 任务被取消、模型调用挂住）。60 秒 > 一次判卷的 10s 预算（含坏返回重试），
# 所以正常情况下不会把「正在判」误判成「卡住了」。
JUDGE_STALE_SECONDS = 60

# 「早于这一刻 = 滞留」的 SQL 表达式，三处查询共用（详情 / 重判准入 / claim CAS），
# 参数由 `JUDGE_STALE_PARAMS` 传，参数名固定 `judge_stale_seconds`。
#
# **必须用 DB 时钟（now()）**：拿应用进程的 `datetime.now()` 去比库里的 `created_at`
# 是两台机器的时钟相减。这台开发机上实测过应用与 VM 里的 PG 差 10 小时——那样一比，
# 刚写进去的 pending 一行出生就算「滞留」，界面上每次提交都喊「判卷卡住了」。数据库
# 自己的 `now()` 与那一行是同一个时钟，永远自洽。
#
# 滞留的**策略**也一样只有一份（写在这里，三个 SQL 都按它）：
# - `done`：有结论了，永远不滞留；
# - `failed`：判卷已经失败退出，没有人在接着判它 —— 天然滞留（界面给「重判」）；
# - `pending`：只有早于这一刻才算滞留，刚提交的一定是正在飞。
STALE_BEFORE_SQL = "now() - make_interval(secs => :judge_stale_seconds)"
JUDGE_STALE_PARAMS = {"judge_stale_seconds": JUDGE_STALE_SECONDS}

# 在途判卷的 history_id（str）。互斥物就是这个集合，见模块头的第 1 条。
_inflight: set[str] = set()

# 在途任务：强引用持有者（见模块头第 2 条）。drain 也按它收。
_pending: set[asyncio.Task] = set()


def in_flight(history_id) -> bool:
    """这一行现在是不是有人在判（后台任务或同步重判都算）。"""
    return str(history_id) in _inflight


def try_claim(history_id) -> bool:
    """占住在途位；已经被占了返回 False，调用方**不调模型**。

    `regrade` 用它在改状态之前先抢位：抢不到直接 409，比等 10s 模型再发现撞车好。
    """
    key = str(history_id)
    if key in _inflight:
        return False
    _inflight.add(key)
    return True


def release(history_id) -> None:
    """放掉在途位。重判的 `finally` 里调，任何异常路径都不能把位子留死。"""
    _inflight.discard(str(history_id))


def schedule_judge(*, history_id, run: Callable[[], Awaitable[object]]) -> bool:
    """把一次判卷排进后台；这一行已经在判就返回 False（不排第二个）。

    `run` 是**工厂**（闭包），不是事先建好的协程：位子被占时直接返回 False，协程
    从未被创建，也就不会留下 `coroutine was never awaited` 的告警。

    返回值是「这次有没有排上」，调用方不必等它——提交立刻回响应是这一步的全部意义。
    """
    key = str(history_id)
    if key in _inflight:
        logger.info("judge_schedule_skipped", history_id=key, reason="in_flight")
        return False
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        # 没有事件循环（同步调用方误用）：不排期，让行停在 pending 等滞留重判，
        # 总比抛异常把提交打成 500 好
        logger.warning("judge_schedule_no_loop", history_id=key)
        return False

    _inflight.add(key)
    task = loop.create_task(run(), name=f"quiz-judge:{key}")
    _pending.add(task)
    task.add_done_callback(partial(_on_task_done, key))
    return True


def _on_task_done(key: str, task: asyncio.Task) -> None:
    """任务收尾：放开在途位、从强引用集合里摘掉、把异常捞出来记一次（契约 6）。

    被取消的任务不取 `exception()`（那会抛 `CancelledError`）；判卷自身已经接住了
    `JudgeUnavailable` 与其余异常，能走到这里的异常是「落库也失败了」那一类——
    它不该静默消失，否则库里那行 pending 没人知道为什么没等到结论。
    """
    _inflight.discard(key)
    _pending.discard(task)
    if task.cancelled():
        logger.info("judge_task_cancelled", history_id=key)
        return
    exc = task.exception()
    if exc is not None:
        logger.error(
            "judge_task_crashed",
            history_id=key,
            stage="write_back",
            error=f"{type(exc).__name__}: {exc}",
        )


async def drain_judge_tasks(timeout: float = 5.0) -> None:
    """**关停**用：取消在途判卷并等到它们真的退出。

    不 await 的后果实测就是这样：任务带着未提交事务活到 `close_db()` 之后，日志里
    一批 `Event loop is closed`。仓库已有 `agent.runner.drain_background_writes` 这个
    先例，形状照它写。

    `timeout` 是硬上限：到点只记一条 `judge_drain_forced` 就走，不二次取消、不挂死。
    卡住的模型调用在别的线程里（`asyncio.to_thread`），取消只是把等待中的任务结束掉。

    **取消 = 这一行留在 `pending`**，那是 `AGENTS.md` 第 7 条那个具名豁免：一次性短
    任务不写终态，滞留 60s 后用户可重判。想等它们跑完（测试里断言「判完之后的库」）
    用 `wait_judge_tasks()`——那是另一件事，别拿这个函数当等待器。
    """
    tasks = [task for task in _pending if not task.done()]
    for task in tasks:
        task.cancel()
    if not tasks:
        return
    try:
        await asyncio.wait_for(
            asyncio.gather(*tasks, return_exceptions=True), timeout=timeout
        )
    except asyncio.TimeoutError:  # pragma: no cover - 任务真的不响应取消才走到
        logger.warning("judge_drain_forced", count=len(tasks), timeout=timeout)


async def wait_judge_tasks(timeout: float = 30.0) -> int:
    """**等**在途判卷跑完（不取消），返回等完之后还剩几个没结束。

    为什么与 `drain_judge_tasks` 分开：drain 会 `cancel()`，取消一个还没被调度的任务
    等于**一次都没判**，那一行就停在 pending。要断言「判完之后的库」（测试，或将来
    某个「提交后同步确认」的入口）必须等它跑完，而不是取消它。两个函数共用一个
    `_pending`，所以都只认这一份在途集合。

    返回值让调用方能说清「等到了没有」（>0 就是还有任务在被卡住的模型调用里）。
    """
    deadline = asyncio.get_running_loop().time() + timeout
    while True:
        tasks = [task for task in _pending if not task.done()]
        if not tasks:
            return 0
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            return len(tasks)
        await asyncio.wait(tasks, timeout=remaining, return_when=asyncio.FIRST_COMPLETED)


def pending_tasks() -> tuple[asyncio.Task, ...]:
    """当前在途任务的快照（测试用）：证明 `_pending` 是强引用持有者。"""
    return tuple(_pending)
