"""试题集生成 Worker：把 pending / 可重试的套卡跑成题。

## 状态怎么流动（规格 §3）

worker 是唯一把套卡推成 `running` 的角色：认领时用**一条**条件 UPDATE
（`quiz_set_service.claim()` / `claim_next()`）抢卡，抢不到就直接返回。所以
「接口排期两次」「收敛派发与接口同时动手」都不会跑出两个生成。认领那条 SQL 顺带
把令牌 `lease_token` 加一，之后持有者的每一次写都带这个令牌。

收尾时按**产物行数**判定三态（completed / partial / failed）。**某一题失败不中止
整批**：规格 §1 要的正是「部分失败」，继续跑剩下的题，最后落成 partial 并带上失败
原因。

## 缺额从哪来（R3）

「还缺几道」由**空位**算：`quiz_set_service.free_slots(set_id)` 返回
`0 … requested_count-1` 里还没有题目行的那些位置，管线就是 `for slot in slots`。
改前它由 `requested_count - generated_count` 这个会被写错的列算，于是「题已写、
计数未写」的崩溃窗口里重试会**多出一道题**。现在题行落库就是进度，管线不再手写
`generated_count`（列是缓存，终态那一次由 `COUNT(quizzes)` 刷成真值）。

每个位置一次生成的三种结局：插进去了（成功）/ 撞槽返回 `None`（这一位已完成，
不算失败）/ 丢租约抛 `LeaseLost`（整批立刻停，不写终态、不继续）。

## 自动重试（规格 §7）

- 只对 `failed` 生效，最多 1 次，不退避，立刻重跑
- 只补空着的位置：已成功的题不会重出（`partial` 不自动重试，等用户决定要不要补）
- 每次自动重试写一条日志（第几次、补几道、最近一次失败原因）
- 计数口径：从 `failed` 迁到 `running` 就把 `auto_retries_used` 加一（认领 SQL 里
  的那个 CASE）。用户点「重试」走的是同一条认领，也计一次——自动路径靠这个数
  封顶，用户路径不受它限制（fill-failures 只看状态）

## 按勾选的资料出题（docs/quiz-gen-from-materials.md §3–§4）

套卡上有 `source_file_ids`（接口校验后落库的那几份文件）时，跑题目前先做一次
资料准备：抽样 → 提炼知识点并落库 → 按「一题一点、同点最多 2 题」排出计划。
计划是内存里的列表，不落库：它由「知识点 + 已出题计数」算出来，重跑一次就重算
一次（补缺额时接着上次的计数排，不会把前几个点出到第三遍）。绑定规则是
**当次认领内，空位列表第 j 个 ↔ 计划第 j 项**：槽位是位置不是身份，同一个位置
在不同次认领里可能考不同的知识点，跨次稳定的是「一题一点、同点最多 2 题」。

知识点提炼失败（推理型网关把预算全花在思考上、回不了 JSON）时**降级**：跳过
知识点，按抽样片段直接出题（题目 `knowledge_point_id` 为 NULL），并把
「知识点提炼失败，已降级」写进 `error_message`。一张卡出 0 道是最差的结果，
所以这里宁可少一层结构也不让整批崩。

没勾资料的套卡（老卡、直接建卡的调用方）保持改造前的凭常识出题路径。

## 三个数据结构，分工不同

- `self._jobs`：本进程创建过的全部管线任务，**强引用**。它存在只为两件事：
  `asyncio` 只对任务持弱引用（不留一份，正在跑的任务可能在 GC 时被回收），以及
  关停时按这一个集合取消全部在途。
- `self._leased`：已认领的卡与令牌。心跳读它的键，丢租约时按 `set_id` 取消对应
  任务，条件写用它比对令牌。
- `self._finishing`：取消路径那几次「写终态」的内层任务，同样**强引用**。它不进
  `_jobs`：`_jobs` 里的任务关停时要被 cancel，而这一份的全部意义就是**不被**取消
  （见下面「关停」）。

三者是**重叠**而不是互斥的：一张在跑的卡既在 `_jobs` 里（生命周期），也在
`_leased` 里（租约账）。别把它们合并成一个，两个问题的答案不一样。读改写都在
同一个事件循环 step 内完成，检查与写入之间没有 `await`，所以不需要锁——别加。

`_leased` **不是判重用的**：判重靠认领那条 SQL 的条件（见 §7.2），内存集合在
`--reload` 与多进程下不共享，拿它当锁就是把正确性押在会脏的缓存上。

## 关停（R4：在既有 `shutdown()` 上做增量，不新增第二条关停路径）

三件事，各解决一个已发生的问题：

1. **取消时写终态**（`_run_pipeline` 的 `except CancelledError`）。改前取消什么都
   不写，卡停在 `running`，要等下一个进程按租约过期回收，白烧一轮额度。终态不新
   造：有产物 `partial`、0 产物 `failed`，全由 `COUNT(quizzes)` 推导。
2. **这段收尾不可被打断**（`_finish_cancelled` 里的 `asyncio.shield`）。`finish` 是
   「读一次 + 写一次」两次数据库往返，第二次取消落在中间就会回滚，而外层
   `suppress` 又把异常吞掉——卡留在 `running` 且一个字都查不到。
3. **等待有上限**（`shutdown()` 里的 `asyncio.wait(..., timeout=10)`）。改前
   `gather` 没有上限，一条卡在不可取消同步调用里的管线能让进程永远不退出。

进程级宽限期**不在这个文件里**：uvicorn 的 `--timeout-graceful-shutdown` 只 await
它自己登记的 HTTP 请求任务，管不到 lifespan `yield` 之后跑的这段 drain；真正给
宽限期的是拉起进程的人（`scripts/dev.ps1`：先发关闭信号，最多等 15 秒再 `-Force`）。

## 租约

心跳回答的是「这个进程还活着」，不是「这一步在推进」：它由一个独立的全局循环
每 `lease/4` 刷一次，与管线协程完全解耦。所以一张卡在服务端连不上模型、
`to_thread` 里等了几十秒时，心跳照刷、租约不过期、卡不会被误判。代价是「真的
挂住」的卡要等单步上界自然结束（出题的单步上界是 3 外层 × 2 × 3 HTTP × 300s ≈
5400s，推算），R2 不额外装进度看门狗。

启动方式：

    python backend/workers/quiz_generation_worker.py

常驻轮询器由 `main.py` 的 lifespan 拉起（`QUIZ_WORKER_ENABLED=false` 可关，
测试与一次性脚本不该起它）。
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import socket
import sys
import time
import uuid
from pathlib import Path

import structlog

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from domain import (
    QUIZ_SET_FAILED,
    QUIZ_SET_INTERRUPTED,
    QUIZ_SET_RUNNING,
)
from services.quiz_generation_service import (
    MAX_QUIZZES_PER_POINT,
    quiz_generation_service,
)
from services.quiz_set_service import (
    DEFAULT_QUIZ_TYPES,
    LeaseLost,
    quiz_set_service,
)
from storage.database import get_session

logger = structlog.get_logger()

# 租约：running 的套卡租约过期（没人续租）就认为跑它的进程已经不在了。
#
# 租约越短，对时钟一致性的要求越硬：这里所有时间判据都必须在 SQL 里用 now()，
# 不能用 datetime.now() 算好再传（app 钟比 DB 钟快一个租约，刚认领的卡下一次收敛
# 就被判过期；慢一个租约，死了的卡永远等不到过期）。两种都静默。
#
# 为什么 60s 而不是单步最长（5400s）：恢复要等 90 分钟，用户早就去点「补全」，
# 而「补全」被 running 挡住，等于没有出路。
LEASE_SECONDS = 60

# 心跳周期与收敛周期都由租约推导，不进配置：三个数各配一次，改租约时忘了改心跳，
# 结果就是「租约 60s、心跳 60s」，第一次漏刷就整批误判。
#
# 心跳取 lease/4：连续漏刷 3 次才过期。漏刷的现实来源是 DB 连接池等待
# （pool_timeout 取 SQLAlchemy 默认 30s），一次 30s 的抖动在 lease/4 下有 3 次
# 机会，在 lease/2 下只有 1 次。收敛取 lease/2：恢复上界 = lease + reconcile。
HEARTBEAT_SECONDS = LEASE_SECONDS // 4
RECONCILE_SECONDS = LEASE_SECONDS // 2

# 自动重试上限：最多 1 次（规格 §7）。烧的是真额度，宁少不多。
AUTO_RETRY_LIMIT = 1

# 本进程同时跑几张卡。默认 1，与改造前等价（一张跑完再跑下一张）。
# 默认 1 时「串行」由这个上限表达，而不是由「收敛循环里 await 管线」表达：
# 收敛循环一秒都不能被管线挡住。
QUIZ_WORKER_MAX_CONCURRENCY = 1

# 关停时等在途管线的上限（秒）。
#
# 10 秒的依据：正常情况下一次「取消 → 读一次 → 写一次」是两次数据库往返，几十
# 毫秒内结束。10 秒还没结束，说明它卡在不可取消的同步调用里（网关 SDK 的阻塞
# recv、磁盘 IO），再等下去只是把进程吊在那里。
#
# 它不是进程级宽限期：uvicorn 的 `--timeout-graceful-shutdown` 只 await 它自己
# 登记的 HTTP 请求任务，而这段 drain 跑在 lifespan 的 `yield` 之后，**不受它保护**。
# 真正给宽限期的是拉起进程的人，见 `scripts/dev.ps1`。
SHUTDOWN_DRAIN_SECONDS = 10

# 取消路径写进 `error_message` 的说明。用户看到的是卡片上的一条短句，不是堆栈；
# 前缀「服务关停」同时是验收用例的断言面。
CANCELLED_ERROR_MESSAGE = "服务关停，生成已中断"

# 一张卡最多被「超租约回收」几次就判死（交给用户手动重试）。
#
# 防的不是烧钱：回收本身不烧钱（已出的题留在库里，落库前的查重挡住重复行）。它防
# 的是**崩溃循环**：某张卡每次被认领都把 worker 带走（OOM、网关返回一个能把进程
# 弄死的载荷），进程反复重启，别的卡一直看不到终态。
#
# 为什么是 3：一次抖动该被覆盖，确定性崩溃不该无限重跑。1 太狠（一次 OOM 就判死）；
# 10 的可见延迟（90 + 30n 秒，n 到 10 已是 8 分钟）早超出用户会刷新页面的耐心窗口，
# 而每轮重跑都要把进程再杀一遍。判死之后的出路是用户点「补全」，那会把计数归零。
LEASE_RECLAIM_LIMIT = 3

# 给用户看的失败原因要短：卡片上是一条短句，不是堆栈
_ERROR_MESSAGE_LIMIT = 200

# 「整理勾选资料 → 出题计划」这一步的预算（秒）。Q2 起它包含文件级知识点的现场
# 提炼（一份文件第一次被用到时要花几十秒）。**这里是预算的起点**：算出一个绝对
# 时刻传进 `prepare_quiz_sources`，再逐层传到每一批（每批 min(整份, now+120)）。
#
# 为什么在 worker 里定而不是在服务里定：预算是「到这一轮结束还剩多少」，只有
# 调用方知道这一轮从哪一刻开始。服务里再算一遍就是第二个起点，两层各算各的超时，
# 上界变成乘法——那正是 AGENTS.md 第 2 条契约要防的 90 分钟。
_SOURCES_BUDGET_S = 300.0


def _brief(error: object) -> str:
    text = str(error).replace("\n", " ").strip()
    return text[:_ERROR_MESSAGE_LIMIT]


def _new_owner() -> str:
    """本进程的租约身份：`主机名:pid:8位随机`。

    pid 会被复用、`--reload` 会让新旧进程同主机同端口，那 8 位随机串保证「重启后
    的同一个 pid」也匹配不上旧租约（心跳用等值比较，不用 LIKE）。
    """
    return f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"


class QuizGenerationWorker:
    """异步试题集生成 worker。"""

    def __init__(
        self,
        session_factory=get_session,
        sets=None,
        generation=None,
        poll_interval: float = 5,
        lease_seconds: int = LEASE_SECONDS,
        max_concurrency: int = QUIZ_WORKER_MAX_CONCURRENCY,
    ) -> None:
        """
        Args:
            session_factory: 数据库会话工厂
            sets: 套卡用例服务（默认全局单例，测试可注入）
            generation: 出题服务（默认全局单例，测试可注入替身，永不联网）
            poll_interval: 轮询间隔（秒）
            lease_seconds: 租约秒数；心跳与收敛周期都由它推导
            max_concurrency: 本进程同时跑几张卡
        """
        self._session = session_factory
        self._sets = sets or quiz_set_service
        self._generation = generation or quiz_generation_service
        self.poll_interval = poll_interval
        self.lease_seconds = lease_seconds
        self.max_concurrency = max_concurrency
        self.running = False
        # 租约身份在构造时定下、之后不再改：start() 里重算会让「已经认领但还没
        # 交出令牌」的那批卡改主人（心跳按 owner 续不上，等于自伤）
        self._owner = _new_owner()
        # 管线任务的强引用（生命周期）；见模块 docstring「三个数据结构」
        self._jobs: set[asyncio.Task] = set()
        # 已认领的卡 → (令牌, 跑它的任务)；见模块 docstring
        self._leased: dict[str, tuple[int, asyncio.Task | None]] = {}
        # 取消路径的终态写入任务（强引用；不被 shutdown 取消，反而被它等）
        self._finishing: set[asyncio.Task] = set()
        # 心跳与收敛的周期都从租约推导（见模块常量注释）。上个下限避免测试把
        # 租约缩到 0 时把事件循环打成忙等
        self.heartbeat_seconds = max(lease_seconds / 4, 0.05)
        self.reconcile_seconds = max(lease_seconds / 2, 0.05)
        # 「cap 顶满连续几轮」的计数，只影响日志，不参与任何判据；进程重启就归零
        self._cap_blocked_rounds = 0

    # ------------------------------------------------------------------
    # 单张套卡
    # ------------------------------------------------------------------

    async def process_quiz_set(self, set_id: str) -> None:
        """跑一张套卡：认领 → 生成缺额 → 收尾 → （必要时）自动重试一次。

        认领返回 None 是「别人先动手了」这个正常结果，不是错误：不重试、不抛。
        抛异常会被 `_track` 的 done 回调当成崩溃，把重复点击变成一条 ERROR 日志，
        掩盖真的崩溃。
        """
        from exceptions import NotFoundException

        try:
            claim = await self._sets.claim(
                set_id,
                owner=self._owner,
                lease_seconds=self.lease_seconds,
                auto_retry_limit=AUTO_RETRY_LIMIT,
            )
        except NotFoundException:
            claim = None
        if claim is None:
            logger.info("quiz_set_not_claimable", set_id=str(set_id))
            return

        logger.info(
            "quiz_set_claimed",
            set_id=str(set_id),
            lease_token=claim["lease_token"],
        )
        await self._pipeline(claim)

    async def _pipeline(self, claim: dict) -> None:
        """认领成功之后的唯一一条路：登记租约 → 跑 → 摘牌。"""
        set_id = claim["id"]
        task = asyncio.current_task()
        self._leased[set_id] = (claim["lease_token"], task)
        try:
            await self._run_pipeline(set_id, claim["lease_token"])
            again = await self._claim_auto_retry(set_id)
            if again is not None:
                self._leased[set_id] = (again["lease_token"], task)
                await self._run_pipeline(set_id, again["lease_token"])
        finally:
            # 任务与租约必须一起摘：只摘任务会让心跳继续对已收尾的卡续租，
            # renew_leases 续不上 → RETURNING 为空 → 每轮都误报一条 lease_lost
            self._leased.pop(set_id, None)

    async def _claim_auto_retry(self, set_id: str) -> dict | None:
        """整批失败后立刻重跑一次（不退避，规格 §7）；额度用完就交给用户。"""
        snapshot = await self._snapshot(set_id)
        if snapshot is None or snapshot["status"] != QUIZ_SET_FAILED:
            return None
        if (snapshot["auto_retries_used"] or 0) >= AUTO_RETRY_LIMIT:
            return None

        claim = await self._sets.claim(
            set_id,
            owner=self._owner,
            lease_seconds=self.lease_seconds,
            auto_retry_limit=AUTO_RETRY_LIMIT,
        )
        if claim is None:
            return None
        logger.info(
            "quiz_set_auto_retry",
            set_id=str(set_id),
            attempt=(snapshot["auto_retries_used"] or 0) + 1,
            # 缺额由空位算（R3）：`requested_count - generated_count` 是陈旧列的口径
            missing=len(await self._sets.free_slots(set_id)),
            last_error=snapshot["error_message"],
        )
        return claim

    async def _run_pipeline(self, set_id: str, token: int) -> None:
        """只填空位，逐题落库；某题失败继续下一题。

        勾过资料的套卡（`source_file_ids` 非空且来源是课件）先做一次资料准备：
        抽样 → 提炼知识点 → 排出一题一个知识点的计划。计划算出来的第 j 项就是
        **当次空位列表第 j 个**的出题依据；计划比空位短时少出题（同一知识点最多
        2 题，§8），收尾时按实际生成数落成 partial 并带上原因。

        没勾资料的套卡（老卡、直接建卡的调用方）保持改造前的凭常识出题。

        **缺额由空位算，不由 `generated_count` 算。** 那个列在题落库之后才写，崩溃
        窗口里它是陈旧的；位置由 `UNIQUE(set_id, slot)` 唯一决定，缺额就是一个不会
        重的位置的补集。R3 之后这条路径也不再手写 `generated_count`：题行落库就是
        进度，计数由 `COUNT(quizzes)` 推导（终态那一次刷缓存）。

        **每一次计数/终态写入都带 `token`**：写不进去说明这张卡已经不归我了，
        `LeaseLost` 穿出单题循环，整批立刻停——不重试、不写终态、不继续下一题。
        那一轮已经花的 LLM 调用不记账（写了就是替新的持有者撒谎），只记一条
        `quiz_set_lease_lost_spend` 让浪费可观测。
        """
        # 这几项要活到 except 分支里（`quiz_set_lease_lost_spend` 要报「停在哪、
        # 这次认领期间白花了多少」），所以在 try 之前先定下来
        requested = 1
        generated = 0
        failed = 0
        note = None
        last_error = None
        stage = "start"
        try:
            snapshot = await self._snapshot(set_id)
            if snapshot is None:
                return

            requested = int(snapshot["requested_count"] or 0)
            # 认领已把 failed_count 归零（R3），这里从 0 起数「这一次跑失败了几道」
            failed = 0
            last_error = snapshot["error_message"]

            slots = await self._sets.free_slots(set_id)
            free = len(slots)
            generated = max(requested - free, 0)

            logger.info(
                "quiz_set_pipeline_started",
                set_id=str(set_id),
                requested=requested,
                filled=generated,
                free=free,
            )

            # 先算计划再进循环：每道题都去提炼一次知识点等于把额度烧在重复劳动上
            prepared = await self._prepare_sources(set_id, snapshot, free)
            sources = prepared["sources"] if prepared else None
            note = prepared["note"] if prepared else None
            if sources is not None and len(sources) < free:
                # 来源不同说法不同：一张 `source=past_exam` 的卡上写「课件里只提炼出 …」
                # 是把两份资料搞混了（真链路上出现过，用户看到的是一句错位的话）
                origin = "试卷" if snapshot.get("source") == "past_exam" else "课件"
                last_error = (
                    f"{origin}里只提炼出 {len(sources)} 个可出题的知识点"
                    f"（每个知识点最多 {MAX_QUIZZES_PER_POINT} 题），本次只出 "
                    f"{len(sources)} 道"
                )
                slots = slots[: len(sources)]

            logger.info(
                "quiz_slots_selected",
                set_id=str(set_id),
                requested=requested,
                free=free,
                capped=len(slots) < free,
            )

            # 防重复的题干只有「按资料出题」才用得上：凭常识出题那条路径的 prompt
            # 保持改造前的形状，不为它多查一次库
            asked: list[str] = await self._asked_questions(set_id) if sources else []

            # 题型按**绝对 slot** 取模（不是 enumerate 的 index）：补缺额时空位是稀疏的
            # （例如只剩 3、4 两格），用 index 会让这两格拿到 allowed[0]、allowed[1]，
            # 违背「位置不变 → 题型不变」。allowed 为空时退回默认两种（防御）。
            allowed = list(snapshot.get("quiz_types") or DEFAULT_QUIZ_TYPES)
            for index, slot in enumerate(slots):
                source = sources[index] if sources else None
                quiz_type = allowed[slot % len(allowed)]
                try:
                    quiz = await self._generation.generate_quiz_with_verification(
                        set_id=set_id,
                        quiz_type=quiz_type,
                        source=snapshot.get("source") or "material",
                        # 一套题 = 网关侧一个会话：同一批共用标识，网关才可能复用上下文
                        session_id=f"quiz-{set_id}",
                        # 有知识点就有支撑片段；没有就是凭常识出题（evidence=None）
                        knowledge_point=source["knowledge_point"] if source else None,
                        evidence=source["evidence"] if source else None,
                        # 按题出题时把出处一路传下去（P2 §6.3）：这两个字段是
                        # 「引用第 3 题」的唯一来路，缺一处 INSERT 里就永远是 NULL
                        exam_question_id=(
                            source.get("exam_question_id") if source else None
                        ),
                        source_question_label=(
                            source.get("source_question_label") if source else None
                        ),
                        avoid_questions=asked,
                        slot=slot,
                        lease_token=token,
                    )
                except LeaseLost:
                    # 兜底路径也不能把「租约没了」当成「这一题生成失败」吞掉
                    raise
                except Exception as exc:  # noqa: BLE001 —— 单题失败不该中止整批
                    failed += 1
                    last_error = (
                        f"第 {generated + failed}/{requested} 道题生成失败："
                        f"{_brief(exc)}"
                    )
                    stage = "failed_count_write"
                    await self._sets.update_fields(
                        set_id,
                        lease_token=token,
                        failed_count=failed,
                        error_message=last_error,
                    )
                    logger.error(
                        "quiz_set_quiz_failed",
                        set_id=str(set_id),
                        slot=slot,
                        attempted=generated + failed,
                        requested=requested,
                        error=str(exc),
                    )
                    continue

                if quiz is None:
                    # 这个位置已经被占了：既不是成功也不是失败，`COUNT` 不变
                    # （§5.5）。它不记进 `failed_count`，也不写任何东西。
                    logger.warning(
                        "quiz_slot_skip_counted_full",
                        set_id=str(set_id),
                        slot=slot,
                    )
                    continue

                generated += 1
                question = quiz.get("question")
                if question:
                    # 已生成的题干进下一题的 prompt：同一批题不能换个说法再出一遍
                    asked.append(question)
                # 题行落库就是进度：这里不写 `generated_count`（§4.3 的「整段删」），
                # 列是缓存，终态那一次由 `COUNT(quizzes)` 刷成真值。
                logger.info(
                    "quiz_set_quiz_generated",
                    set_id=str(set_id),
                    slot=slot,
                    generated=generated,
                    requested=requested,
                )

            stage = "finish"
            # 终态由 `COUNT(quizzes)` 推导（§4.6）：这里只给「为什么不全」的说明，
            # 不再把本地计数当判据传进去——那种写法一旦算错就写出一个撒谎的终态。
            finished = await self._sets.finish(
                set_id,
                # 降级说明即便题都出成了也要写进去：用户得知道「这套没有知识点」
                error_message=(
                    note
                    if generated >= requested
                    else f"{note}；{last_error}" if note else last_error
                ),
                lease_token=token,
            )
            if not finished:
                # 不抛：卡已经是别人的终态了，抛出去只会在外层再失败一次。
                # 这里也不重试——重试注定 0 行，收敛循环会接手这张卡。
                logger.warning(
                    "quiz_set_finish_rejected",
                    set_id=str(set_id),
                    lease_token=token,
                    generated=generated,
                    requested=requested,
                )
        except asyncio.CancelledError:
            # 取消路径（R4）：关停必须在库里有痕迹，否则卡停在 running，下一个进程
            # 要等一个租约周期才回收它，白烧一轮额度。
            #
            # 这一支写在 `except LeaseLost` 之前只为可读性：`CancelledError` 继承
            # BaseException，下面的 `except Exception` 本来就抓不到它。
            await self._finish_cancelled(set_id, token)
            logger.warning(
                "quiz_set_cancelled",
                set_id=str(set_id),
                generated=generated,
                requested=requested,
            )
            raise
        except LeaseLost:
            logger.warning(
                "quiz_set_lease_lost_spend",
                set_id=str(set_id),
                lease_token=token,
                generated_this_claim=generated,
                requested=requested,
                stage=stage,
            )
        except Exception as exc:  # noqa: BLE001 —— 收尾异常也要给套卡一个终态
            logger.error(
                "quiz_set_pipeline_crashed", set_id=str(set_id), error=str(exc)
            )
            await self._fail_quietly(set_id, token, exc)

    async def _prepare_sources(
        self, set_id: str, snapshot: dict, missing: int
    ) -> dict | None:
        """勾过资料的套卡 → 出题计划（`{"sources", "note"}`）；否则 None（凭常识出题）。

        **试卷也走这里**（Q1 c5）：早退条件原来是 `source != "material"`，于是试卷拿
        `evidence=None` 去出题，prompt 落到兜底主题「数据库系统」——生成的题目与那张
        卷子无关。试卷不是没数据，是没有向量：它的页早就在 `chunks` 里。

        `note` 非空表示知识点提炼失败、已降级为按片段出题（题目没有知识点指向）。

        Q2：`deadline_at` 在这里算成**绝对时刻**再传下去（见 `_SOURCES_BUDGET_S`）。
        服务内部不会再算第二个起点，文件级提炼的每一批都从这个时刻往前收。
        """
        file_ids = snapshot.get("source_file_ids") or []
        if snapshot.get("source") not in ("material", "past_exam") or not file_ids:
            return None

        # 出题服务可能被替换成只实现 generate_* 的替身（测试、定制部署）：
        # 没有资料准备能力时退回凭常识出题，别把整张卡判死
        prepare = getattr(self._generation, "prepare_quiz_sources", None)
        if prepare is None:
            logger.warning("quiz_sources_unavailable", set_id=str(set_id))
            return None

        return await prepare(
            set_id=set_id,
            notebook_id=snapshot["notebook_id"],
            user_id=snapshot["user_id"],
            file_ids=list(file_ids),
            count=missing,
            topic=snapshot.get("topic"),
            source=snapshot.get("source") or "material",
            deadline_at=time.monotonic() + _SOURCES_BUDGET_S,
        )

    async def _asked_questions(self, set_id: str) -> list[str]:
        """这套已经出过的题干（补缺额时也要带上，否则补出来的可能是重复题）。"""
        from sqlalchemy import text

        async with self._session() as session:
            rows = (
                await session.execute(
                    text(
                        "SELECT question FROM quizzes WHERE set_id = :set_id "
                        "ORDER BY created_at, id"
                    ),
                    {"set_id": uuid.UUID(str(set_id))},
                )
            ).scalars().all()
        return [row for row in rows if row]

    async def _fail_quietly(self, set_id: str, token: int, error: object) -> None:
        """兜底：把还在 running 的套卡按**产物行数**落成终态。失败也不抛，worker 不能因此停摆。

        走的仍是 `finish()` 那条推导（§4.4），不是写死 `failed`：`_fail_quietly` 是
        管线异常的唯一兜底路径，而「题全写完、死在收尾前」正是 audit #5 那个窗口。
        有产物落 `partial`（诚实，且不进自动重试——`_claim_auto_retry` 只认 `failed`），
        0 产物落 `failed`（保留自动重试一次）。写死 `failed` 的后果是：一张其实有 3 道
        题的卡被自动重试从头跑，而那时空位只有 2 个，白烧一轮。

        终态写入同样带令牌：卡已经被别人接手时，这次兜底也应该被挡住（记一条
        `quiz_set_fail_rejected`），否则会替新持有者写一个假终态。
        """
        try:
            written = await self._sets.finish(
                set_id, error_message=_brief(error), lease_token=token
            )
            if not written:
                logger.warning(
                    "quiz_set_fail_rejected",
                    set_id=str(set_id),
                    lease_token=token,
                )
        except Exception as exc:  # noqa: BLE001
            logger.error("quiz_set_fail_quietly_error", set_id=str(set_id), error=str(exc))

    async def _finish_cancelled(self, set_id: str, token: int) -> None:
        """取消路径的收尾：写终态跑在 shield 里，外层照常把取消抛出去。

        **`shield` 不是保险，是必需品。** `finish` 是「读一次 + 写一次」两次数据库
        往返；两次取消的现实来路是「关停」与「心跳发现丢租约」撞在一起。第二次取消
        落在读与写之间时，事务回滚，卡留在 `running`，而外层的 `suppress` 把异常也
        吞掉了——库和日志里一个字都查不到。`shield` 让外层那个 await 被取消，内层
        继续跑完。

        内层任务自己留一份强引用（`_finishing`）：`asyncio` 对任务只持弱引用，被
        shield 挡在前面之后，没有别的引用它就可能跑到一半被 GC 回收。`shutdown()`
        也等这一份——不然它返回、`expire_leases` 把租约置过期之后，这次写入就注定
        0 行（`finish` 的条件写要求 `lease_expires_at > now()`）。
        """
        task = asyncio.ensure_future(self._write_cancelled_status(set_id, token))
        self._finishing.add(task)
        task.add_done_callback(self._finishing.discard)
        with contextlib.suppress(Exception):
            await asyncio.shield(task)

    async def _write_cancelled_status(self, set_id: str, token: int) -> None:
        """有产物 → `partial`，0 产物 → `failed`；三态都由 `COUNT(quizzes)` 推导。

        **不新造状态。** `interrupted` 在 R2 只有一个来路（超租约回收次数到顶），
        取消路径用它会把「判死」和「服务关停」混成一个：前者要用户点重试，后者
        等重启重跑就行。落成 partial / failed 之后，卡片上的文案与「已生成 x/y」
        照样说得清发生了什么。

        **0 产物落 `failed` 会让下次启动自动重试一次**（`failed` 在派发范围内）。
        这是有意的取舍：部署重启时这些卡本就该自动恢复，代价是可能白烧一轮额度。
        """
        try:
            written = await self._sets.finish(
                set_id, error_message=CANCELLED_ERROR_MESSAGE, lease_token=token
            )
        except LeaseLost:
            # 取消期间卡已经被别人接手：这次收尾本该被挡住，不重试
            logger.warning(
                "quiz_set_cancelled_lease_lost", set_id=str(set_id), lease_token=token
            )
            return
        except Exception as exc:  # noqa: BLE001 —— 关停路径不能把进程带走
            logger.error(
                "quiz_set_cancelled_write_failed", set_id=str(set_id), error=str(exc)
            )
            return
        if not written:
            logger.warning(
                "quiz_set_cancelled_rejected", set_id=str(set_id), lease_token=token
            )

    async def _snapshot(self, set_id: str) -> dict | None:
        """读一行套卡；被删掉的返回 None（worker 不该因为一张卡消失而崩）。"""
        from exceptions import NotFoundException

        try:
            return await self._sets.snapshot(set_id)
        except NotFoundException:
            return None

    # ------------------------------------------------------------------
    # 任务生命周期
    # ------------------------------------------------------------------

    def _track(self, task: asyncio.Task, set_id: str) -> None:
        """登记一个管线任务：强引用 + 结束时摘引用 + 异常落日志。

        回调必须做两件事，缺一不可：
        1. 从 _jobs 摘掉，集合才不会无限增长；
        2. 后台任务没人 await，异常不在这里落地就只剩 asyncio 的
           "Task exception was never retrieved"，排障要的那条日志就没了。

        `LeaseLost` 不会走到这里：它在 `_run_pipeline` 外层就被接住并返回，所以
        这条 ERROR 只对应真异常。
        """
        self._jobs.add(task)

        def _done(finished: asyncio.Task) -> None:
            self._jobs.discard(finished)
            if not finished.cancelled() and finished.exception() is not None:
                logger.error(
                    "quiz_set_generation_crashed",
                    set_id=set_id,
                    error=str(finished.exception()),
                )

        task.add_done_callback(_done)

    def schedule(self, set_id: str) -> None:
        """接口排期：create_task 后立刻返回。判重不在这里，在认领（一条 SQL）。

        函数体没有 await，调用点是 `api/quiz_sets.py` 里的两个请求处理器：它们不该
        在请求里等出题。按模块属性取 ``process_quiz_set``，测试里换成空实现即可
        整体跳过生成、不联网。
        """
        try:
            task = asyncio.create_task(process_quiz_set(set_id))
        except RuntimeError:
            # 没有事件循环（同步脚本里直接调）→ 只能靠收敛循环或调用方手动跑
            logger.warning("quiz_set_generation_not_scheduled", set_id=set_id)
            return
        self._track(task, set_id)

    # ------------------------------------------------------------------
    # 心跳（独立全局循环，与管线协程解耦）
    # ------------------------------------------------------------------

    async def _heartbeat_loop(self) -> None:
        """每 lease/4 续一次租约。与管线协程没有任何耦合：管线卡多久都不影响它。

        循环里 `try/except` 必须继续：一次 DB 抖动把循环带走，全部在途卡的租约就
        一起过期，下一次收敛会把它们全判成超租约并重跑（烧真额度）。
        """
        while self.running:
            expected = time.monotonic() + self.heartbeat_seconds
            await asyncio.sleep(self.heartbeat_seconds)
            late = time.monotonic() - expected
            if late > self.heartbeat_seconds:
                # 事件循环被同步调用冻结时唯一的信号：这一次晚了一个完整心跳周期，
                # 说明有别的协程把 loop 占住了（租约 60s 只容得下这次漏刷）
                logger.warning(
                    "heartbeat_lag_ms",
                    lag_ms=int(late * 1000),
                    leased=len(self._leased),
                )
            if not self._leased:
                # 在途集合为空就不发 SQL：空闲时每 15 秒一条空 UPDATE 是白噪音
                continue
            try:
                await self._heartbeat_once()
            except Exception as exc:  # noqa: BLE001 —— 心跳循环不能因一次抖动退出
                logger.error("quiz_worker_heartbeat_error", error=str(exc))
                continue

    async def _heartbeat_once(self) -> None:
        """续租一次；续不上的卡分两种，必须回库确认才分得清。

        `RETURNING` 是本进程「续成功」的集合，差集只是**候选**：管线正常 `finish()`
        之后行已经是终态，`WHERE status='running'` 续不上，`RETURNING` 为空。把差集
        直接当「被抢」会让每次正常收尾都打一条 ERROR，日志立刻失去信用。所以差集
        回库读一次 status：不是 running 就是正常收尾（debug），还是 running 才是真
        被抢（warning + 取消任务）。
        """
        # 先拍快照再发 SQL：`renew_leases` 是一次 DB 往返，期间收敛循环可能刚刚
        # 认领了一张新卡并登记进 `_leased`。用「await 之后的集合」算差集，会把那张
        # 新卡当成「续不上」→ 误报 lease_lost + cancel 一个健康的管线。
        leased_ids = set(self._leased)
        renewed = await self._sets.renew_leases(
            owner=self._owner,
            set_ids=list(leased_ids),
            lease_seconds=self.lease_seconds,
        )
        lost = leased_ids - set(renewed)
        if not lost:
            return

        rows = await self._sets.lease_states(list(lost))
        for set_id, status in rows.items():
            token, task = self._leased.pop(set_id, (None, None))
            if status != QUIZ_SET_RUNNING:
                logger.debug("quiz_set_lease_released", set_id=set_id, status=status)
                continue
            logger.warning(
                "quiz_set_lease_lost",
                set_id=set_id,
                owner=self._owner,
                lease_token=token,
            )
            if task is not None and not task.done():
                # 粗粒度止血：让管线在下一个 await 点停下，别再写任何东西。
                # 细粒度那道闸在条件写上（每次计数写都会拿到 0 行并抛 LeaseLost）。
                # 不能「重试一次再停」：租约丢了就是丢了，重试只会写出脏数据。
                task.cancel()
        for set_id in set(lost) - set(rows):  # 行被删了
            self._leased.pop(set_id, None)

    # ------------------------------------------------------------------
    # 主循环
    # ------------------------------------------------------------------

    async def start(self) -> None:
        """启动：心跳循环 + 一个带两个周期的收敛循环。

        一个循环里两个周期：收尾/回收每 `lease/2`（30s，与租约同量级），派发每
        `poll_interval`（5s，用户点「补全」后 5 秒内开始跑）。收敛循环一秒都不能被
        管线挡住——管线跑在 `_dispatch_once` 派出去的独立任务里。

        启动先跑一轮：它不承担正确性（kill -9 后租约还剩 0…60s，这一轮什么都捞不到），
        只省下「过期之后到下一轮之间」那最长 30 秒。
        """
        self.running = True
        logger.info(
            "quiz_worker_started",
            poll_interval=self.poll_interval,
            poll_interval_policy="派发周期",
            lease_seconds=self.lease_seconds,
            heartbeat_seconds=self.heartbeat_seconds,
            reconcile_seconds=self.reconcile_seconds,
            owner=self._owner,
        )
        heartbeat = asyncio.create_task(self._heartbeat_loop())

        try:
            try:
                await self.reconcile_once()
            except Exception as exc:  # noqa: BLE001 —— 第一轮失败不该带走 worker
                logger.error("quiz_worker_poll_error", error=str(exc))
            last = time.monotonic()
            while self.running:
                now = time.monotonic()
                try:
                    if now - last >= self.reconcile_seconds:
                        await self.reconcile_once()
                        last = now
                    await self._dispatch_once()
                except Exception as exc:  # noqa: BLE001 —— 一轮出错不能停下循环
                    logger.error("quiz_worker_poll_error", error=str(exc))
                await asyncio.sleep(self.poll_interval)
        except KeyboardInterrupt:
            logger.info("quiz_worker_interrupted")
        finally:
            self.running = False
            heartbeat.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await heartbeat
            logger.info("quiz_worker_stopped")

    # ------------------------------------------------------------------
    # 收敛（每租约/2 一轮，一分钟两次）
    # ------------------------------------------------------------------

    async def reconcile_once(self) -> int:
        """一轮收敛：收尾 → 回收 → 派发。顺序不能换。

        1 与 2 的候选集重叠（都是「租约过期 + running」）：先收尾才能救回「题已经
        出齐、只是死在写终态之前」那一类。反过来，2 会把它打回 pending 重跑一遍——
        落库前的查重能挡住重复题，但白烧一轮额度。

        派发放最后：前两步腾出并发名额。

        这是 level-triggered 的：判据与结果一个都不留在内存里，每一轮从数据全量
        重算。`took_ms` 进日志也为「要不要建索引」留证据（超过 100ms 或行数过十万
        再建部分索引，现在复用 ix_quiz_sets_status）。
        """
        started = time.monotonic()
        finished = await self._sets.finish_satisfied()
        reclaimed = await self._sets.reclaim_expired(
            lease_seconds=self.lease_seconds, limit=LEASE_RECLAIM_LIMIT
        )
        dispatched = await self._dispatch_once()
        own_running = await self._sets.running_count(self._owner)
        interrupted = sum(
            1 for row in reclaimed if row["status"] == QUIZ_SET_INTERRUPTED
        )

        logger.info(
            "quiz_worker_reconcile",
            finished=len(finished),
            reclaimed=len(reclaimed),
            interrupted=interrupted,
            dispatched=dispatched,
            running=own_running,
            cap=self.max_concurrency,
            took_ms=int((time.monotonic() - started) * 1000),
        )

        # 只影响日志，不参与任何判据。cap 顶满本身是正常的（只有一张卡时就该顶满）；
        # 连续 3 轮（约 90s）都顶满，才说明那张卡卡住了。看到这条就是该做决定的时候：
        # 提 cap（多花上游并发），还是加单题绝对 deadline。
        if own_running >= self.max_concurrency:
            self._cap_blocked_rounds += 1
            if self._cap_blocked_rounds == 3:
                logger.warning(
                    "quiz_worker_cap_starved",
                    cap=self.max_concurrency,
                    running=own_running,
                    leased=list(self._leased),
                )
        else:
            self._cap_blocked_rounds = 0

        return len(finished) + len(reclaimed)

    async def _dispatch_once(self) -> int:
        """认领一批可跑的卡，直到并发上限顶满或没有候选。

        上限从库里数（`running_count`），不从内存集合数：收敛的判据必须来自数据，
        内存集合只服务心跳。`owner = :me` 让每个进程只数自己的，多进程部署时不会
        互相饿死（但并发上限就变成 N × cap，这一点写在这里当提醒）。
        """
        dispatched = 0
        while (
            self.running
            and await self._sets.running_count(self._owner) < self.max_concurrency
        ):
            claim = await self._sets.claim_next(
                owner=self._owner,
                lease_seconds=self.lease_seconds,
                auto_retry_limit=AUTO_RETRY_LIMIT,
            )
            if claim is None:
                break
            self._track(asyncio.create_task(self._pipeline(claim)), claim["id"])
            dispatched += 1
        return dispatched

    async def shutdown(self) -> None:
        """关停：停循环 → 取消在途管线 → 等它们真停下 → 把自己的租约置过期。

        只认 `_jobs` 一个集合，与「谁排的期」无关：接口排期的任务也在里面，所以
        「漏一套」在结构上不可能（旧文档只取消了 `worker_task`，模块级
        `_background_jobs` 既不取消也不 await）。

        顺序不能换：先 cancel 再等，最后置过期。反过来会让还在跑的管线在下一个
        条件写上拿到 0 行并抛 LeaseLost，白写一条 lease_lost 日志，而它的收尾
        本来就该由取消路径负责（R4）。

        **等待有上限**（`SHUTDOWN_DRAIN_SECONDS`）。改前 `await gather(...)` 没有
        上限：一条卡在不可取消同步调用里的管线能让 uvicorn 永远退不出去。

        上限到点之后**不再二次取消**：它们要么正卡在 shield 里写终态（再取消一次
        只会打断那次写入），要么卡在不可取消的同步调用里（取消对它本来就没作用）。
        所以只记日志。

        **已知代价**：那种卡在同步调用里的管线，10 秒后它的租约已经被
        `expire_leases` 置过期；它醒来再往库里写会拿到 0 行（条件写要求
        `lease_expires_at > now()`），被现有 `except LeaseLost` 接住、只记一条
        `quiz_set_lease_lost_spend`，不会写出脏数据，也不会覆盖下一个持有者。

        `_finishing` 里那些「取消路径的终态写入」一起等，但**不取消**：它们的全部
        意义就是跑完。等到它们（通常只有几十毫秒）才置过期，是因为 `finish` 的条件
        写要求租约还没过期——先把租约置过期，那次写入就注定 0 行，白丢一个终态。
        """
        self.running = False
        jobs = set(self._jobs)
        for task in jobs:
            task.cancel()
        started = time.monotonic()
        waiting = jobs | set(self._finishing)
        if waiting:
            # 空集合会让 asyncio.wait 直接抛 ValueError（没有在途时是常态）
            _, pending = await asyncio.wait(waiting, timeout=SHUTDOWN_DRAIN_SECONDS)
        else:
            pending = set()
        forced = pending & jobs
        for task in forced:
            logger.warning("quiz_worker_shutdown_forced", set_id=self._set_id_of(task))
        logger.info(
            "quiz_worker_shutdown_drained",
            drained=len(jobs) - len(forced),
            forced=len(forced),
            took_ms=int((time.monotonic() - started) * 1000),
        )
        self._jobs.clear()
        self._leased.clear()
        # `_finishing` 不清：还在跑的那几个任务靠它留着强引用
        await self._sets.expire_leases(self._owner)

    def _set_id_of(self, task: asyncio.Task) -> str | None:
        """反查一个管线任务跑的是哪张卡（只给日志用，查不到就是 None）。

        不必另存一份任务 → id 的映射：`_leased` 只在管线**结束时**摘牌，所以
        「10 秒后还没结束」的任务一定还在里面。
        """
        for set_id, (_token, owner) in self._leased.items():
            if owner is task:
                return set_id
        return None

    def stop(self) -> None:
        """停止轮询（下一轮 sleep 结束时退出）。

        同步、可被测试与脚本直接调用，只翻一个标志；需要等待在途收尾与租约作废
        的请用 `shutdown()`。两者不要合并。
        """
        self.running = False


# 全局单例
_worker: QuizGenerationWorker | None = None


def get_worker() -> QuizGenerationWorker:
    """获取全局 Worker 实例。"""
    global _worker
    if _worker is None:
        _worker = QuizGenerationWorker()
    return _worker


async def process_quiz_set(set_id: str) -> None:
    """模块级入口：接口用 asyncio.create_task 呼它，测试里可以整体替换成空实现。

    只在被调用时才拿单例，import 本模块不会建连接、也不会启动轮询。
    """
    await get_worker().process_quiz_set(set_id)


async def recover_stale_sets() -> int:
    """兼容别名：跑的仍是 `reconcile_once()`，一条语句都不多写。

    保留这个名字只为存量调用方与测试（`main.py` 之外还有人在 import 它）。它没有
    独立的判据——一旦启动扫描写自己的条件（比如「心跳早于 now-600s」），就又出现
    两个钟：常驻循环按 `lease_expires_at` 判，启动按 `heartbeat_at` 判，两边各自
    演化，最后没人知道哪条生效。
    """
    return await get_worker().reconcile_once()


def schedule_generation(set_id: str) -> None:
    """把一张套卡的生成排到后台，立刻返回给调用方。

    出题要调 LLM（每题最多 6 次），同步等会把请求拖到分钟级。任务登记在 worker
    实例的 `_jobs` 上（不是模块级集合）：关停时两套集合合成一套，与「谁排的期」
    无关，漏一套在结构上就不可能。
    """
    get_worker().schedule(set_id)


async def main() -> None:
    """启动 Worker 的入口。"""
    await get_worker().start()


if __name__ == "__main__":
    asyncio.run(main())
