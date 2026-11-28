"""试题集用例：建、列、详情、改名、补全、重练、删除 + 状态机唯一写入点。

## 为什么状态只有一处写入

`transition()` 是业务与接口路径上唯一能改 `status` 的地方，它做两件事：先按
domain.py 的迁移表判定这次迁移合不合法，再用**条件 UPDATE**（`WHERE status =
ANY(允许的前态)`）落地。判定与写库在同一条语句里，两个调用方同时想推同一张卡时
只有一个会成功，另一个拿到 False 而不是把状态写坏。旧的 quiz_generation_job 就是
各处 `session.add(status=…)` 各改各的，才出现「库里状态和日志对不上」。

R2 之后 `quiz_sets.status` 的写入方一共**四条 SQL**，每条都在本文件里，每条都带
自己的守卫（清单也抄在 domain.py 的迁移表旁边）：

| 写入 SQL | 守卫 |
|---|---|
| `transition()`（业务与接口路径，含 `finish` / `_fail_quietly`） | 前态 + 租约令牌 + 租约未过期 |
| `claim()` / `claim_next()` | 可认领前态 + 可见时间已到 + 自动重试额度未满 |
| `reclaim_expired()` | `running` + 租约已过期（不带 owner、不带令牌） |
| `finish_satisfied()` | `running` + 租约已过期 + 产物已够数 |

四条都不接受「无条件的 `WHERE id = :id`」：那正是「状态撒谎」的形状。令牌与
过期时间分工不同——令牌守卫持有者自己的写，过期时间守卫收敛对没人续租的行动手。

`update_fields()` 只写非状态字段（计数、标题），传 status 进去会直接报错，所以
「绕过 transition 改状态」这条路在代码层就断了。租约六列同样在
`_WRITABLE_FIELDS` 之外，只有下文六个专用方法（claim / claim_next /
reclaim_expired / renew_leases / expire_leases / mark_manual_retry）能写。
`requested_count` 也在外面（R3）：`0 … requested_count-1` 是所有槽位的上界，改它
等于让位置越界或凭空多出空位。

## 计数是缓存，判据与读路径都用 `COUNT(quizzes)`

R3 起「这套还缺几道」由**空位**算（`free_slots()`），终态由 `quiz_set_terminal_status(
COUNT, requested)` 判。`generated_count` 列留着只当缓存：`finish` /
`finish_satisfied` / `reclaim_expired` 三处在终态把它刷成真值，读路径（列表、详情、
快照）也一律现算，不从行上读。`failed_count` **不是**派生值：它数的是「这一次跑
失败了几道」，认领时归零，缺额交给卡片上的 `已生成 x/y` 与 `error_message`。

## 错误码口径

- 按 **notebook_id** 定位的接口（创建、列表）：笔记本不存在 404，不是自己的 403。
  这和旧 `GET /api/quizzes?notebook_id=` 的行为一致。
- 按 **set_id** 定位的接口（详情、改名、补全、重练、删除）：别人的套卡一律 404。
  套卡 id 是用户私有产物，区分「存在但无权」只会把它变成探测目标（同
  `api/notebooks.py` 与旧 generate-job 进度接口的做法）。
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Literal, Sequence

import structlog
from sqlalchemy import func, select, text

from domain import (
    QUIZ_SET_CLAIMABLE,
    QUIZ_SET_COMPLETED,
    QUIZ_SET_DISPATCHABLE,
    QUIZ_SET_FAILED,
    QUIZ_SET_INTERRUPTED,
    QUIZ_SET_PARTIAL,
    QUIZ_SET_PENDING,
    QUIZ_SET_RUNNING,
    QUIZ_SET_TRANSITIONS,
    quiz_set_terminal_status,
)
from exceptions import BadRequestError, NotFoundException, PermissionException
from services.answer_visibility import reveals_answer, reveals_explanation
from services.exam_reference_service import reference_questions
from services.judge_scheduler import (
    JUDGE_DONE,
    JUDGE_PENDING,
    JUDGE_STALE_PARAMS,
    STALE_BEFORE_SQL,
)
from storage.database import get_session
from storage.models import Notebook, Quiz, QuizSet

logger = structlog.get_logger()


class LeaseLost(RuntimeError):
    """这张卡已经不是我持有的那一次认领：租约过期，或被别人重新认领。

    继承 RuntimeError 而不是 AppException：它不是给用户看的错误码（那是
    NotFoundException 的位置），也不是上游故障（那是 UpstreamError），是「我的
    写入被条件挡住了」这个内部竞态。静默返回不行——`for index in range(missing)`
    会继续下一题，每题都白调一次 LLM 再被挡一次；异常是唯一能让整批停下的形状。
    """


# `_write` 的哨兵：见到它就往 SQL 里拼 now()，而不是绑定一个 Python 算好的时间。
# 不能用字符串 'now()' 冒充值——那会被当成时间字面量，Postgres 直接报错或写进
# 一个诡异的时刻。所有参与租约判据的时间都必须由 SQL 求值：app 钟与 DB 钟偏差
# 超过租约时，「刚认领的卡被判过期」与「死卡永不过期」两种都会静默发生。
SQL_NOW = object()

# 一次出题的数量上限：每道题都要 LLM 生成 + 校验，50 是「一个章节」的量级
MAX_REQUESTED_COUNT = 50

# 「补全」接受的三个前态。用户重试的三种入口（partial / failed / interrupted）
# 共用一份：漏一个，那一类卡就没有出路。
_FILLABLE_STATUSES = (QUIZ_SET_PARTIAL, QUIZ_SET_FAILED, QUIZ_SET_INTERRUPTED)

# 真正能生成的题型。**顺序就是轮转顺序**（`allowed[slot % len(allowed)]`）：同一张
# 套卡重跑、补缺额时题型必须可复现，所以归一化时按这个顺序排，不按用户勾选顺序。
# 简答排最后：它每出一道就多一次判卷调用，只有用户勾了才该出现。
QUIZ_TYPES = ("single_choice", "fill_blank", "short_answer")

# 省略 `quiz_types` 时默认允许的两种：与改造前「模型自己挑」的产物类型集合一致。
# **刻意不等于 `list(QUIZ_TYPES)`**：Q4 放行简答，但不把它塞进默认——默认多一种
# 题型就是「我没勾简答，卡里却有简答」，而且每道都要调一次模型判卷。
DEFAULT_QUIZ_TYPES = ["single_choice", "fill_blank"]


def normalize_quiz_types(values: Sequence[str] | None) -> list[str]:
    """请求里的题型 → 可落库的顺序（去重 + 按 `QUIZ_TYPES` 固定顺序）。

    两条判定，缺一条就会让「勾了什么」与实际产物脱钩：
    - 省略 / None → 选择 + 填空（Q4 之前只有这两种，默认不变）
    - 空列表 → 400「至少选一种题型」（一个都不勾就没有题型可出）

    未知值由 Pydantic 的枚举兜住（422），这里再判一次只是防御：本函数也被内部调用方用。
    """
    if values is None:
        return list(DEFAULT_QUIZ_TYPES)
    picked = set(values)
    if not picked:
        raise BadRequestError("至少选一种题型")
    ordered = [quiz_type for quiz_type in QUIZ_TYPES if quiz_type in picked]
    if not ordered:
        raise BadRequestError("至少选一种题型")
    return ordered

# source → 卡片标题的前缀。老卡的标题是「试卷自测 · …」，改这一格会让历史页的标题
# 与库里已有的那两张卡对不上。
SOURCE_LABELS = {"material": "课件自测", "past_exam": "试卷自测"}

# 试卷不再作为出题来源（S5）。这句话是**唯一**的文案出处：接口层在落库前先判它
# （不能反过来先校验资料——一本没有课件的笔记本会先报「没有可出题的课件」，用户看到
# 的原因就不是这个了），服务层 `create()` 再判一次挡住直调方。
SOURCE_NOT_ALLOWED = "试卷已并入题库，不再单独出题；试卷的题可在知识点里作为参考题查看"


def ensure_source_allowed(source: str) -> None:
    """`source` 只认 `material`；别的值一律 400。"""
    if source not in SOURCE_LABELS:
        raise BadRequestError(f"无效的来源：{source}")
    if source != "material":
        raise BadRequestError(SOURCE_NOT_ALLOWED)

# 允许通过 update_fields 写的列：白名单而不是过滤黑名单，避免调用方拼出任意列名。
# 租约六列（owner / lease_token / lease_expires_at / lease_reclaims /
# next_visible_at / manual_next_visible_at）刻意不在里面：它们只有本文件的六个
# 专用方法能写，漏一个进来就是「无条件改租约」的洞。
_WRITABLE_FIELDS = frozenset(
    {
        "title",
        "source",
        "generated_count",
        "failed_count",
        "error_message",
        "auto_retries_used",
        "started_at",
        "completed_at",
        # heartbeat_at 不在这里：它只由 renew_leases 写（心跳循环）。删掉这个入口
        # 就是「心跳与管线解耦」的结构保障——管线想顺手刷一下也写不进去。
        #
        # requested_count 也不在这里（R3）：`0 … requested_count-1` 是所有槽位的
        # 上界，是硬不变量。改了它，位置要么越界要么凭空多出空位——删掉那个入口，
        # 而不是在旁边加一句「请勿修改」。
    }
)


class QuizSetService:
    """试题集的用例编排。所有 SQL 都走本文件，接口与 worker 只调这里。"""

    def __init__(self, session_factory=get_session) -> None:
        self._session = session_factory

    # ------------------------------------------------------------------
    # 状态机
    # ------------------------------------------------------------------

    async def transition(
        self,
        set_id: str,
        allowed_from: Sequence[str],
        to: str,
        *,
        lease_token: int | None = None,
        **fields,
    ) -> bool:
        """把套卡从 `allowed_from` 中的某个状态迁到 `to`；返回是否迁移成功。

        `allowed_from` 只是「我接受这些前态」，不合法迁移仍按 domain 的迁移表拒绝：
        否则调用方传 allowed_from=("completed",), to="running" 就能绕过状态机。

        `lease_token` 非空时额外要求「这一行仍是我的那一次认领」（status 仍是
        running、令牌相同、租约没过期）。持有者收尾必须传它，否则一个已经丢了租约
        的管线能把别人的卡改成终态——那就是审计 §2.2 说的「状态撒谎」。
        """
        from_states = tuple(allowed_from)
        if any(
            (from_state, to) not in QUIZ_SET_TRANSITIONS for from_state in from_states
        ):
            logger.warning(
                "quiz_set_transition_rejected",
                set_id=str(set_id),
                allowed_from=list(from_states),
                to=to,
            )
            return False

        changed = await self._write(
            set_id,
            fields,
            status=to,
            allowed_from=from_states,
            lease_token=lease_token,
        )
        if changed:
            logger.info(
                "quiz_set_transition",
                set_id=str(set_id),
                allowed_from=list(from_states),
                to=to,
            )
        return bool(changed)

    async def update_fields(
        self, set_id: str, *, lease_token: int | None = None, **fields
    ) -> int:
        """改非状态字段（计数、标题），返回受影响行数。状态只能走 transition。

        传了 `lease_token` 就是「持有者的写入」：影响 0 行意味着这张卡已经不归我
        了（被回收后重认领、或被判死），必须立刻抛 `LeaseLost` 让调用方停手，而不是
        继续写下一题。不传令牌的调用（改名、测试装配）保持原来的无条件写入。
        """
        changed = await self._write(set_id, fields, lease_token=lease_token)
        if lease_token is not None and changed == 0:
            raise LeaseLost(f"租约已失效：{set_id}（令牌 {lease_token}）")
        return changed

    async def _write(
        self,
        set_id: str,
        fields: dict,
        *,
        status: str | None = None,
        allowed_from: Sequence[str] | None = None,
        lease_token: int | None = None,
        session=None,
    ) -> int:
        """一条 UPDATE 落地；返回受影响行数（0 表示条件没命中）。

        `session` 传进来时用调用方的事务（调用方自己 commit），否则自己开一个会话
        并提交：计数是单语句写入，不需要与别的写组成事务。

        三个可选条件，各守一件事（见 domain 的迁移表旁的表）：
        `allowed_from` 守前态，`lease_token` 守「这一行还是我的」。
        """
        if status is None and "status" in fields:
            raise ValueError("状态只能通过 transition() 修改")

        assignments: list[str] = []
        params: dict = {"set_id": self._parse_uuid(set_id, "试题集不存在")}

        if status is not None:
            assignments.append("status = :new_status")
            params["new_status"] = status

        for key, value in fields.items():
            if key not in _WRITABLE_FIELDS:
                raise ValueError(f"不允许改写的列：{key}")
            if value is SQL_NOW:
                # 时间由数据库求值，不绑定 Python 算好的值（见 SQL_NOW 的注释）
                assignments.append(f"{key} = now()")
                continue
            assignments.append(f"{key} = :{key}")
            params[key] = value

        if not assignments:
            return 0

        sql = f"UPDATE quiz_sets SET {', '.join(assignments)} WHERE id = :set_id"
        if allowed_from:
            sql += " AND status = ANY(:allowed_from)"
            params["allowed_from"] = list(allowed_from)
        if lease_token is not None:
            # 无租约（lease_expires_at IS NULL）时这个比较求值是 NULL，不成立：
            # 「没有租约就没有持有者」，正是想要的语义，不需要 COALESCE。
            sql += (
                " AND status = 'running'"
                " AND lease_token = :lease_token"
                " AND lease_expires_at > now()"
            )
            params["lease_token"] = int(lease_token)

        if session is not None:
            result = await session.execute(text(sql), params)
            return result.rowcount or 0

        async with self._session() as own_session:
            result = await own_session.execute(text(sql), params)
            await own_session.commit()
            return result.rowcount or 0

    async def snapshot(self, set_id: str) -> dict:
        """worker 用：按 id 读一行，不按 user 过滤（worker 没有「当前用户」）。

        比对外实体多几项 worker 才需要的字段（归属、来源、勾选的资料、方向）：
        worker 只有这一行可用，出题范围与方向都必须随它一起拿到。
        """
        async with self._session() as session:
            row = await session.get(QuizSet, self._parse_uuid(set_id, "试题集不存在"))
            if row is None:
                raise NotFoundException("试题集不存在")
            counts = await _counts(session, [row.id])
            return {
                **_summary(row, counts.get(row.id, 0)),
                "user_id": row.user_id,
                "source_file_ids": row.source_file_ids,
                "topic": row.topic,
                # 题型是**生成前的输入**：生成跑在另一个进程里（worker 只认库里这一份），
                # 不在这里带出去，worker 就拿不到「这套允许哪些」
                "quiz_types": list(row.quiz_types or DEFAULT_QUIZ_TYPES),
            }

    async def free_slots(self, set_id: str) -> list[int]:
        """这套还空着的逻辑位置（`0 … requested_count-1` 里没有题目行的那些）。

        「还缺几道」的唯一口径。改前它由 `requested_count - generated_count` 这个
        **会被写错的列**算，于是「题已写、计数未写」的崩溃窗口里重试会多出一道题。
        位置由 `UNIQUE(set_id, slot)` 唯一决定，缺额就是一个不会重的位置的补集。

        四个细节：

        1. **上界取自 `quiz_sets.requested_count`，不从 Python 传。** 传进来的值来自
           认领那一刻的 `RETURNING`，多一条能漂的路。
        2. **`NOT EXISTS` 走 `ux_quizzes_set_slot`**，不新建索引：空位查询与唯一约束
           是同一件事的两个方向。
        3. **返回列表而不是计数。** 调用方要用它做「第 j 个空位 ↔ 计划第 j 项」的绑定，
           也要用它落日志（`第 3/5 位`）。
        4. **空列表有两种可能**：位置全满，或套卡被删。不必区分——全满时收尾，卡被删
           时收尾影响 0 行并记 `quiz_set_finish_rejected`。
        """
        rows = (
            await self._execute(
                """
                SELECT gs AS slot
                  FROM quiz_sets s
                  CROSS JOIN LATERAL generate_series(0, s.requested_count - 1) AS gs
                 WHERE s.id = :set_id
                   AND NOT EXISTS (
                         SELECT 1 FROM quizzes q
                          WHERE q.set_id = s.id AND q.slot = gs
                       )
                 ORDER BY gs
                """,
                {"set_id": self._parse_uuid(set_id, "试题集不存在")},
                fetch=True,
            )
            or []
        )
        return [int(row["slot"]) for row in rows]

    # ------------------------------------------------------------------
    # 认领与租约（六条专用 SQL，租约六列只有这里能写）
    # ------------------------------------------------------------------

    async def claim(
        self,
        set_id: str,
        *,
        owner: str,
        lease_seconds: int,
        auto_retry_limit: int,
        claimable: Sequence[str] = QUIZ_SET_CLAIMABLE,
    ) -> dict | None:
        """按 id 认领一张卡：可认领就推成 running 并拿到这一代的令牌；否则 None。

        与 `claim_next()` 同一条 SQL 形状，只是按 id 定位、不要 `SKIP LOCKED`：
        单行并发由行锁加 READ COMMITTED 的条件重检兜住——输的那一方拿到行锁后
        重算 WHERE，status 已经不是可认领前态，影响 0 行。

        令牌只能是 SQL 里的 `lease_token + 1`：由 Python 从快照算就是丢失更新
        （两人都读到 3，都写 4，两次认领共用一个令牌，后面所有条件写一起失效）。
        """
        row = (
            await self._execute(
                """
                UPDATE quiz_sets
                   SET status = 'running',
                       owner = :owner,
                       lease_token = lease_token + 1,
                       lease_expires_at = now() + make_interval(secs => :lease_seconds),
                       heartbeat_at = now(),
                       started_at = COALESCE(started_at, now()),
                       error_message = NULL,
                       manual_next_visible_at = NULL,
                       -- 「这一次跑失败了几道」只在这一次跑里数：不归零的话，一张 5 道
                       -- 的卡重试两轮各失败 2 次会显示「4 道失败」。缺额不在这里，
                       -- 它由卡片上的「已生成 x/y」与 error_message 表达（§4.2）。
                       failed_count = 0,
                       auto_retries_used = CASE WHEN status = 'failed'
                                                THEN auto_retries_used + 1
                                                ELSE auto_retries_used END
                 WHERE id = :set_id
                   AND status = ANY(:claimable)
                   AND COALESCE(manual_next_visible_at, next_visible_at, '-infinity'::timestamptz) <= now()
                   AND (status <> 'failed' OR auto_retries_used < :auto_retry_limit)
                RETURNING id, lease_token
                """,
                {
                    "set_id": self._parse_uuid(set_id, "试题集不存在"),
                    "owner": owner,
                    "lease_seconds": int(lease_seconds),
                    "claimable": list(claimable),
                    "auto_retry_limit": int(auto_retry_limit),
                },
                fetch=True,
            )
            or []
        )
        return _claim_row(row[0]) if row else None

    async def claim_next(
        self,
        *,
        owner: str,
        lease_seconds: int,
        auto_retry_limit: int,
        claimable: Sequence[str] = QUIZ_SET_DISPATCHABLE,
    ) -> dict | None:
        """从候选里挑一张认领（收敛派发用）；没有候选就是 None。

        `FOR UPDATE SKIP LOCKED` 只在「从一堆候选里挑一行」时才有意义：另一个进程
        正在抢的行直接跳过，不去等它的锁。

        `claimable` 默认是 `QUIZ_SET_DISPATCHABLE`（pending + 可自动重试的 failed），
        比 `claim()` 窄：自动派发不该替用户重跑 partial / interrupted（见 domain）。
        """
        rows = (
            await self._execute(
                """
                UPDATE quiz_sets AS q
                   SET status = 'running',
                       owner = :owner,
                       lease_token = q.lease_token + 1,
                       lease_expires_at = now() + make_interval(secs => :lease_seconds),
                       heartbeat_at = now(),
                       started_at = COALESCE(q.started_at, now()),
                       error_message = NULL,
                       manual_next_visible_at = NULL,
                       failed_count = 0,
                       auto_retries_used = CASE WHEN q.status = 'failed'
                                                THEN q.auto_retries_used + 1
                                                ELSE q.auto_retries_used END
                  FROM (
                        SELECT id FROM quiz_sets
                         WHERE status = ANY(:claimable)
                           AND COALESCE(manual_next_visible_at, next_visible_at, '-infinity'::timestamptz) <= now()
                           AND (status <> 'failed' OR auto_retries_used < :auto_retry_limit)
                         ORDER BY created_at, id
                         LIMIT 1
                           FOR UPDATE SKIP LOCKED
                       ) AS c
                 WHERE q.id = c.id
                RETURNING q.id, q.lease_token
                """,
                {
                    "owner": owner,
                    "lease_seconds": int(lease_seconds),
                    "claimable": list(claimable),
                    "auto_retry_limit": int(auto_retry_limit),
                },
                fetch=True,
            )
            or []
        )
        return _claim_row(rows[0]) if rows else None

    async def running_count(self, owner: str) -> int:
        """本进程名下还在 running 的卡数（并发上限与停摆观测都看它）。

        从库里数、不从内存集合数：收敛的判据必须来自数据（level-triggered），
        内存集合只服务心跳。`owner = :owner` 让每个进程只数自己的。
        """
        return int(
            await self._scalar(
                "SELECT count(*) FROM quiz_sets WHERE status = 'running' AND owner = :owner",
                {"owner": owner},
            )
        )

    async def renew_leases(
        self, *, owner: str, set_ids: Sequence[str], lease_seconds: int
    ) -> list[str]:
        """续租：本进程在途的卡里，哪些这一次真的续上了。

        `owner` 用等值比较而不是 LIKE：`--reload` 与 pid 复用会让
        `LIKE 'host:1234%'` 串到已经死掉的进程的租约上，把别人的卡续活。

        `id = ANY(:set_ids)` 是必须的（只按 owner 会造出新的永久卡死）：管线协程
        被取消时没写终态，行还是 running；只按 owner 续租的话这张卡租约永远有效，
        收敛永远不回收，停到进程重启为止。
        """
        rows = (
            await self._execute(
                """
                UPDATE quiz_sets
                   SET heartbeat_at = now(),
                       lease_expires_at = now() + make_interval(secs => :lease_seconds)
                 WHERE status = 'running'
                   AND owner = :owner
                   AND id = ANY(:set_ids)
                RETURNING id
                """,
                {
                    "owner": owner,
                    "lease_seconds": int(lease_seconds),
                    "set_ids": _uuids(set_ids),
                },
                fetch=True,
            )
            or []
        )
        return [str(row["id"]) for row in rows]

    async def lease_states(self, set_ids: Sequence[str]) -> dict[str, str]:
        """按 id 读回 status：续租没续上的差集要回库确认是「正常收尾」还是「被抢」。"""
        if not set_ids:
            return {}
        rows = (
            await self._execute(
                "SELECT id, status FROM quiz_sets WHERE id = ANY(:set_ids)",
                {"set_ids": _uuids(set_ids)},
                fetch=True,
            )
            or []
        )
        return {str(row["id"]): row["status"] for row in rows}

    async def reclaim_expired(
        self, *, lease_seconds: int, limit: int
    ) -> list[dict]:
        """回收：租约过期的 running → pending（带退避），次数到顶则 interrupted。

        `SET` 里所有表达式看的是**旧行**，所以 `lease_reclaims + 1` 在四处一致；
        `CASE` 让「回 pending 还是判死」「退避多少」「写不写 error_message」在一条
        语句里原子决定，不需要先查后改。

        过期判据不写 `lease_expires_at IS NOT NULL`：NULL 一律当「无限久以前」，
        否则升级前在跑的 running 行既不会被收尾也不会被回收，一个字节都不动。

        `generated_count` 顺手刷成 `COUNT(*)`：判 `interrupted` 也是终态，而列留在
        库里就一定有人直接 `SELECT` 它（§4.8）。它只是缓存，判据一律用 `COUNT`。
        """
        return (
            await self._execute(
                """
                UPDATE quiz_sets
                   SET status = CASE WHEN lease_reclaims + 1 >= :limit
                                     THEN 'interrupted' ELSE 'pending' END,
                       lease_reclaims = lease_reclaims + 1,
                       generated_count = (SELECT count(*) FROM quizzes q
                                           WHERE q.set_id = quiz_sets.id),
                       next_visible_at = CASE WHEN lease_reclaims + 1 >= :limit
                                              THEN next_visible_at
                                              ELSE now() + make_interval(secs => ((:lease_seconds * (lease_reclaims + 1)) / 2)::int) END,
                       owner = NULL,
                       lease_expires_at = NULL,
                       error_message = CASE WHEN lease_reclaims + 1 >= :limit
                                            THEN '上次生成中断' ELSE error_message END,
                       completed_at = CASE WHEN lease_reclaims + 1 >= :limit
                                           THEN now() ELSE completed_at END
                 WHERE status = 'running'
                   AND COALESCE(lease_expires_at, '-infinity'::timestamptz) < now()
                RETURNING id, status, lease_reclaims
                """,
                {"lease_seconds": int(lease_seconds), "limit": int(limit)},
                fetch=True,
            )
            or []
        )

    async def finish_satisfied(self) -> list[dict]:
        """收尾：租约过期但题已经出够数的 running → completed（先于回收）。

        判据是 `count(*)` 不是 `generated_count` 列：列会撒谎（它在题落库之后才
        写），产物行不会。顺便把列修正成真值。

        **R3 之后行数有上界**：`UNIQUE(set_id, slot)` 让每个位置最多一行、位置只有
        `0…requested-1`，所以 `COUNT(quizzes) <= requested_count` 永远成立，`n >=
        requested` 与 `n == requested` 等价。R3 之前这条判据是过宽的（题干换个说法
        就能再进一行），那时只能靠 `>=` 把多出来的行收进来。
        """
        return (
            await self._execute(
                """
                UPDATE quiz_sets AS q
                   SET status = 'completed',
                       generated_count = s.n,
                       completed_at = now(),
                       owner = NULL,
                       lease_expires_at = NULL
                  FROM (SELECT set_id, count(*) AS n FROM quizzes GROUP BY set_id) AS s
                 WHERE q.id = s.set_id
                   AND q.status = 'running'
                   AND COALESCE(q.lease_expires_at, '-infinity'::timestamptz) < now()
                   AND s.n >= q.requested_count
                RETURNING q.id, s.n
                """,
                {},
                fetch=True,
            )
            or []
        )

    async def expire_leases(self, owner: str) -> int:
        """关停时把本进程还持有的租约置到过去；返回影响了几行。

        不写终态（status 不动）：管线可能还活着，收尾由 R4 的取消路径负责。R2 只
        保证下一个进程的第一轮收敛立刻接手，不用白等一个租约周期。

        代价与措辞：单进程关停时**没有「下一轮收敛」**——置过期只是让下次启动的
        第一轮 `reconcile_once()` 能捞到它。
        """
        rows = (
            await self._execute(
                """
                UPDATE quiz_sets
                   SET lease_expires_at = now() - interval '1 second'
                 WHERE status = 'running'
                   AND owner = :owner
                   AND lease_expires_at > now()
                RETURNING id
                """,
                {"owner": owner},
                fetch=True,
            )
            or []
        )
        return len(rows)

    async def mark_manual_retry(
        self, set_id: str, *, fillable: Sequence[str], session=None
    ) -> int:
        """用户点「补全/重试」：立刻可见 + 自动回收计数归零。返回影响行数。

        为什么不走 update_fields：这两列在 `_WRITABLE_FIELDS` 之外，只有本方法能写。

        为什么归零：`lease_reclaims` 记的是「连续」自动回收次数。不归零的话，
        数到 3 被判 interrupted 的卡，用户点补全后重跑又抖一次 → `3 + 1 >= 3`
        立刻再判死，点多少次都在第 0 轮被回收，永久锁死在上限。

        为什么不归零 `auto_retries_used`：那是自动重试策略的额度，与用户的点击
        是两个数，混成一个就看不出「自动重试还剩几次」。

        两条写入必须在同一条语句里：分开就出现「计数归零了但卡还看不见」，用户
        点完没反应会再点一次。时间用 `now()`，不从 Python 传（见 SQL_NOW 的注释）。
        """
        return await self._rowcount(
            """
            UPDATE quiz_sets
               SET manual_next_visible_at = now(),
                   lease_reclaims = 0
             WHERE id = :set_id
               AND status = ANY(:fillable)
            RETURNING id
            """,
            {
                "set_id": self._parse_uuid(set_id, "试题集不存在"),
                "fillable": list(fillable),
            },
            session=session,
        )

    # ------------------------------------------------------------------
    # 单语句执行的三条通道（认领/租约专用，字段映射走 _write）
    # ------------------------------------------------------------------

    async def _execute(self, sql: str, params: dict, *, fetch: bool) -> list[dict]:
        """发一条 SQL 并提交；`fetch=True` 时返回 RETURNING 的映射行。"""
        async with self._session() as session:
            result = await session.execute(text(sql), params)
            rows = [dict(row) for row in result.mappings()] if fetch else []
            await session.commit()
        return rows

    async def _scalar(self, sql: str, params: dict):
        async with self._session() as session:
            value = (await session.execute(text(sql), params)).scalar()
            await session.commit()
        return value

    async def _rowcount(self, sql: str, params: dict, *, session=None) -> int:
        """执行并返回受影响行数；`session` 传进来时用调用方的事务。"""
        if session is not None:
            result = await session.execute(text(sql), params)
            return result.rowcount or 0
        async with self._session() as own_session:
            result = await own_session.execute(text(sql), params)
            await own_session.commit()
            return result.rowcount or 0

    async def finish(
        self,
        set_id: str,
        *,
        lease_token: int,
        error_message: str | None = None,
    ) -> bool:
        """管线收尾：按**产物行数**判定三态并落库（running → completed/partial/failed）。

        状态不再由调用方传数决定（改前是 `finish(set_id, generated_count=…,
        requested_count=…)`，调用方算错就写一个撒谎的终态）。一次读 + 一次条件写，
        同一个事务。

        第二个决定：**不把三态判定搬进 SQL 的 `CASE`**。`domain.quiz_set_terminal_status`
        是这条规则唯一的定义；搬进 SQL 就有两份，必然漂移。收敛那边之所以在 SQL 里
        写，是因为它要一条语句原子处理一批卡；`finish` 只处理一张。

        **读与写之间计数不会变，而这依赖本单自己的产物行守卫。** 此刻的持有者是我，
        而唯一能给这套卡插题目的路径是 `_save_quiz`，它的 `WHERE` 要求令牌等于当前
        值。别的令牌插不进来。**谁删掉产物行的租约条件，这条推导同时失效**（用例
        `test_stale_token_cannot_write_a_quiz_row` 是它的回归锁）。

        `lease_token` 必填且没有默认值：默认值等于留一个「忘了传 = 无条件写」的洞。
        返回 False 表示这次收尾被条件挡住（卡已经不是我的了），调用方只记日志，不再
        重试：重试注定 0 行，收敛循环会接手这张卡。

        `completed_at` 由 SQL 的 now() 求值（只给前端展示，不参与租约判据）。
        """
        sid = self._parse_uuid(set_id, "试题集不存在")
        async with self._session() as session:
            row = (
                (
                    await session.execute(
                        text(
                            """
                            SELECT requested_count,
                                   (SELECT count(*) FROM quizzes q
                                     WHERE q.set_id = s.id) AS generated
                              FROM quiz_sets s
                             WHERE s.id = :set_id
                            """
                        ),
                        {"set_id": sid},
                    )
                )
                .mappings()
                .first()
            )
            if row is None:
                # 卡被删了，与「条件没命中」同义：调用方只记一条 finish_rejected
                return False
            generated = int(row["generated"])
            requested = int(row["requested_count"])
            changed = await self._write(
                set_id,
                {
                    # 列是缓存：终态这一次把它刷成真值（§4.8）
                    "generated_count": generated,
                    "error_message": error_message,
                    "completed_at": SQL_NOW,
                },
                status=quiz_set_terminal_status(generated, requested),
                allowed_from=(QUIZ_SET_RUNNING,),
                lease_token=lease_token,
                session=session,
            )
            await session.commit()
        return bool(changed)

    # ------------------------------------------------------------------
    # 用例
    # ------------------------------------------------------------------

    async def create(
        self,
        *,
        notebook_id: str,
        user_id: str,
        requested_count: int,
        source: Literal["material", "past_exam"] = "material",
        title: str | None = None,
        file_ids: list[str] | None = None,
        topic: str | None = None,
        quiz_types: Sequence[str] | None = None,
    ) -> dict:
        """落一条 pending 套卡并立刻返回；生成交给后台（规格 §4）。

        `file_ids` 是接口已经校验并解析过的「这次用哪几份资料」（见
        `services/quiz_generation_service.validate_file_ids`），这里只负责落库：
        达 worker 的路上没有别的载体，`source_file_ids` 就是出题范围本身。
        `topic` 同理——生成在另一个进程里跑，方向只有落库才能传过去。

        `source` 只认 `material`（S5）：试卷不再是出题来源，它切成题之后挂到知识点上
        当参考题。字段留着判 400 而不是删掉，理由见 `api/quiz_sets.py` 的注释。
        """
        if not isinstance(requested_count, int) or not (
            1 <= requested_count <= MAX_REQUESTED_COUNT
        ):
            raise BadRequestError(
                f"requested_count 需在 1–{MAX_REQUESTED_COUNT} 之间"
            )
        ensure_source_allowed(source)
        # 题型校验在落库前（与原来的难度校验同一位置，§6.3）：空列表是业务判定，
        # 不该塞进 Pydantic 让它变成 422。三个题型现在都放行，简答只是排在最后。
        allowed_types = normalize_quiz_types(quiz_types)
        cleaned_topic = (topic or "").strip()
        if len(cleaned_topic) > 200:
            raise BadRequestError("方向不能超过 200 字")

        # 这一处是**新行**的创建时间与给人看的标题（本地时区），不是租约判据：
        # 租约上的时间一律在 SQL 里用 now()（见文件头的 SQL_NOW）。这里留在 Python
        # 是因为标题要按本机时区格式化。
        now = datetime.now(timezone.utc)

        async with self._session() as session:
            nid = self._parse_uuid(notebook_id, "笔记本不存在")
            notebook = await session.get(Notebook, nid)
            if notebook is None:
                raise NotFoundException("笔记本不存在")
            if notebook.user_id != user_id:
                raise PermissionException(f"无权访问笔记本 {notebook_id}")

            row = QuizSet(
                id=uuid.uuid4(),
                notebook_id=nid,
                user_id=user_id,
                title=title or _default_title(source, now),
                source=source,
                quiz_types=allowed_types,
                requested_count=requested_count,
                generated_count=0,
                failed_count=0,
                status=QUIZ_SET_PENDING,
                origin="generated",
                auto_retries_used=0,
                created_at=now,
                source_file_ids=[str(file_id) for file_id in file_ids] if file_ids else None,
                topic=cleaned_topic or None,
            )
            session.add(row)
            await session.commit()
            # 新卡一行题都没有，不需要查库
            summary = _summary(row, 0)

        logger.info(
            "quiz_set_created",
            set_id=summary["id"],
            notebook_id=notebook_id,
            requested_count=requested_count,
            source=source,
            quiz_types=allowed_types,
            files=len(file_ids or []),
        )
        return summary

    async def list_for_notebook(self, notebook_id: str, user_id: str) -> list[dict]:
        """产物区的唯一数据源：这本笔记本的全部套卡，新的在前。"""
        async with self._session() as session:
            nid = self._parse_uuid(notebook_id, "笔记本不存在")
            notebook = await session.get(Notebook, nid)
            if notebook is None:
                raise NotFoundException("笔记本不存在")
            if notebook.user_id != user_id:
                raise PermissionException(f"无权访问笔记本 {notebook_id}")

            rows = (
                await session.execute(
                    select(QuizSet)
                    .where(QuizSet.notebook_id == nid)
                    .order_by(QuizSet.created_at.desc())
                )
            ).scalars().all()

            # 一条 GROUP BY 拿到全部套卡的题数：逐套 count(*) 就是 N+1
            counts = await _counts(session, [row.id for row in rows])

        return [
            {**_summary(row, counts.get(row.id, 0))}
            for row in rows
        ]

    async def detail(self, set_id: str, user_id: str) -> dict:
        """套卡详情：卡片字段 + 题目列表 + 按套统计 + 这套覆盖的知识点。

        题目列表不带 correct_answer：作答前不给答案，与旧列表接口一致。
        每题的 `latest_attempt` 带该用户最后一次作答（答过才回显标准答案），
        前端刷新页面靠它恢复「已答 / 判卷中」状态。每题还带 `knowledge_point_id`
        ——它是「这道题考哪个知识点」的唯一指向，知识点清单单独给一份（名字只在
        清单里出现一次，不用每题重复一遍 chapter / point）。

        **一次查询出两个投影**（Q5c §1.2）：卡片要「最后一次作答（不管判没判完）」，
        统计要「最后一次**已判**的作答」。两者不是同一行，所以 `_latest_attempts`
        一条 SQL 同时给出，`_quiz_item` 只吃卡片那几列、`_set_stats` 只吃 done 那几列。
        """
        async with self._session() as session:
            row = await self._load(session, set_id, user_id)

            quizzes = (
                await session.execute(
                    select(Quiz)
                    .where(Quiz.set_id == row.id)
                    .order_by(Quiz.created_at, Quiz.id)
                )
            ).scalars().all()

            # 一次捞全这套的两个投影，再按 quiz_id 映射：逐题查就是 N+1
            attempts = await _latest_attempts(session, row.id, user_id)
            points = await _knowledge_points(session, row.id, row.notebook_id)

        # 题数就是这份题目列表的长度：零额外查询，也就没有第二个口径
        data = _summary(row, len(quizzes))
        data["quizzes"] = [
            _quiz_item(quiz, (attempts.get(str(quiz.id)) or {}).get("attempt"))
            for quiz in quizzes
        ]
        # 统计也只吃这一份查询的结果（done 那几列），不另发 SQL：两套口径迟早打脸
        data["stats"] = _set_stats(data["quizzes"], attempts=attempts)
        data["knowledge_points"] = points
        return data

    async def rename(self, set_id: str, user_id: str, title: str) -> dict:
        """改标题。标题是用户唯一能改的展示字段，不影响生成。"""
        cleaned = (title or "").strip()
        if not cleaned:
            raise BadRequestError("标题不能为空")
        if len(cleaned) > 200:
            raise BadRequestError("标题不能超过 200 字")

        async with self._session() as session:
            row = await self._load(session, set_id, user_id)
            await self._write(set_id, {"title": cleaned}, session=session)
            await session.commit()
            # 会话是 expire_on_commit=False，commit 后对象仍是旧值，读回来再拼响应
            await session.refresh(row)
            generated = (await _counts(session, [row.id])).get(row.id, 0)

        return _summary(row, generated)

    async def fill_failures(self, set_id: str, user_id: str) -> dict:
        """补全失败的题：只接受 partial / failed / interrupted。

        这里不做状态迁移：真正把套卡推成 running 的是 worker 认领时那一次条件
        UPDATE，所以连点两次「补全」不会跑出两个生成。

        但要落一次「立刻可见 + 回收计数归零」（`mark_manual_retry`）：不归零的话
        被回收判死（`lease_reclaims` 到顶）的卡用户点多少次都在第 0 轮被再判死。

        已经是 `running` 时返回当前快照而不是 400：用户连点的第二次要的是「已经
        在跑了」，一条红色报错只会让他再点一次。

        **老试卷卡（`source='past_exam'`）一律 400**（S5）：补全靠 worker 的
        `prepare_quiz_sources`，而试卷出题那条路已经删了——不拦的话 worker 会把这些
        卷当课件资料去提炼，prompt 里写「课件片段」，出一堆错题。老卡冻结，用户要的
        是「再做一遍」或「新建一套」，重练走 duplicate。
        """
        async with self._session() as session:
            row = await self._load(session, set_id, user_id)

            if row.source != "material":
                raise BadRequestError(
                    "这套是旧版试卷卡，不能再补题；可以重练或新建"
                )

            if row.status == QUIZ_SET_RUNNING:
                counts = await _counts(session, [row.id])
                return _summary(row, counts.get(row.id, 0))

            if row.status not in _FILLABLE_STATUSES:
                raise BadRequestError(f"当前状态（{row.status}）不能补全失败的题")

            await self.mark_manual_retry(
                set_id, fillable=_FILLABLE_STATUSES, session=session
            )
            await session.commit()
            # 会话是 expire_on_commit=False：commit 后对象仍是旧值，读回来再拼响应
            await session.refresh(row)
            generated = (await _counts(session, [row.id])).get(row.id, 0)

        return _summary(row, generated)

    async def duplicate(self, set_id: str, user_id: str) -> dict:
        """重练：复制题目成一张新套卡，不调 LLM，历史各自独立。

        题行是**新 id** 的副本，所以两套的做题历史天然分开（history 按 quiz_id 计）；
        新套直接 completed，没有生成过程。

        已知边界：题目的 `knowledge_point_id` 指向**源卡**那一行知识点，而外键是
        `ON DELETE SET NULL`。所以删掉源卡之后，重练卡的错答不再进薄弱节统计。
        要把这条也修掉得连知识点行一起复制，那会改变重练卡的「覆盖知识点」清单
        （另一个功能），不属于「重练复制哪些列」这个改动。
        """
        # 同样是新行的创建时间，不参与任何租约判据（见 create 的注释）
        now = datetime.now(timezone.utc)

        async with self._session() as session:
            origin = await self._load(session, set_id, user_id)
            quizzes = (
                await session.execute(select(Quiz).where(Quiz.set_id == origin.id))
            ).scalars().all()
            if not quizzes:
                raise BadRequestError("这套还没有题目，无法重练")

            new_id = uuid.uuid4()
            clone = QuizSet(
                id=new_id,
                notebook_id=origin.notebook_id,
                user_id=user_id,
                title=_cloned_title(origin.title),
                source=origin.source,
                # 允许哪些题型要跟着源卡走：落成库默认值的话，只勾了填空的卡重练一次
                # 就变成两种题型，用户看到的是「我勾的东西被改了」。
                quiz_types=list(origin.quiz_types or DEFAULT_QUIZ_TYPES),
                difficulty=origin.difficulty,
                requested_count=len(quizzes),
                generated_count=len(quizzes),
                failed_count=0,
                status=QUIZ_SET_COMPLETED,
                origin="cloned",
                auto_retries_used=0,
                created_at=now,
                completed_at=now,
            )
            session.add(clone)
            # 两个模型之间没有 relationship，工作单元不知道「题依赖套卡」的先后；
            # 先 flush 一次，保证 quizzes 的 INSERT 落在 quiz_sets 之后
            await session.flush()

            for quiz in quizzes:
                session.add(
                    Quiz(
                        id=uuid.uuid4(),
                        set_id=new_id,
                        # 克隆把位置一起搬过来：不搬的话新套卡是一张「全是空位」的
                        # 卡，点「补全」会再出一整遍（§4.3）。
                        slot=quiz.slot,
                        question=quiz.question,
                        correct_answer=quiz.correct_answer,
                        # 题型跟着抄：不抄的话重练卡这一列是 NULL（NOT NULL 直接拦下），
                        # 而「抄成这套允许的第一种」会让只勾了填空的卡重练后全是选择题。
                        quiz_type=quiz.quiz_type,
                        options=quiz.options,
                        difficulty=quiz.difficulty,
                        # 解析与知识点必须一起抄，否则重练卡不是「同一批题再做一遍」：
                        # - 没有 explanation：重练答错看不到解析，与「解析作答后返回」
                        #   的规则自相矛盾；
                        # - 没有 knowledge_point_id：答题历史的节关联断了，
                        #   `_weak_sections` 看不见这些错答，薄弱节统计会漏掉重练。
                        # 知识点行本身**不复制**（那会让重练卡凭空多出一份知识点清单，
                        # 是另一件事）；指向源卡的代价见本方法 docstring 的已知边界。
                        explanation=quiz.explanation,
                        knowledge_point_id=quiz.knowledge_point_id,
                        source_chunk_ids=quiz.source_chunk_ids,
                        source_pages=quiz.source_pages,
                        created_at=now,
                        updated_at=now,
                    )
                )

            await session.commit()

        summary = _summary(clone, len(quizzes))

        logger.info(
            "quiz_set_duplicated",
            source_set_id=str(origin.id),
            new_set_id=summary["id"],
            quizzes=len(quizzes),
        )
        return summary

    async def delete(self, set_id: str, user_id: str) -> None:
        """删套卡：题目与做题历史由外键级联删除（不留孤儿统计）。"""
        async with self._session() as session:
            row = await self._load(session, set_id, user_id)
            await session.delete(row)
            await session.commit()

        logger.info("quiz_set_deleted", set_id=str(set_id))

    # ------------------------------------------------------------------
    # 内部
    # ------------------------------------------------------------------

    async def _load(self, session, set_id: str, user_id: str) -> QuizSet:
        """按 id 取套卡并校验归属；不是自己的按「不存在」处理。"""
        sid = self._parse_uuid(set_id, "试题集不存在")
        row = await session.get(QuizSet, sid)
        if row is None or row.user_id != user_id:
            raise NotFoundException("试题集不存在")
        return row

    @staticmethod
    def _parse_uuid(value: str, message: str) -> uuid.UUID:
        """id 不是合法 UUID 时与「不存在」同义，不能让 500 泄露内部格式。"""
        try:
            return uuid.UUID(str(value))
        except (ValueError, AttributeError, TypeError):
            raise NotFoundException(message)


def _claim_row(row: dict) -> dict:
    """认领 SQL 的 RETURNING 行 → worker 用的形状（id 转字符串，其余原样）。

    只回 `id` 与 `lease_token`：缺额来自空位（`free_slots`），`requested_count` 与
    `generated_count` 从认领那一刻带回来就是第二个口径，而且 `generated_count` 本来
    就可能是陈旧的。少一个字段，少一条能漂的路。
    """
    return {
        "id": str(row["id"]),
        "lease_token": row["lease_token"],
    }


def _uuids(values: Sequence[str]) -> list[uuid.UUID]:
    """租约 SQL 的 id 数组参数：asyncpg 要 uuid 对象，不能给它字符串数组。"""
    return [v if isinstance(v, uuid.UUID) else uuid.UUID(str(v)) for v in values]


def _default_title(source: str, now: datetime) -> str:
    """自动标题：「课件自测 · 11-25 22:03」。

    时间取本机时区而不是 UTC：这是给人看的标签，和卡片上显示的「MM-DD HH:mm」
    是同一个时刻；库里的 created_at 仍然是 UTC 基准。
    """
    local = now.astimezone()
    return f"{SOURCE_LABELS.get(source, '自测')} · {local:%m-%d %H:%M}"


def _cloned_title(title: str) -> str:
    """重练标题：加后缀但不越过 200 字上限（列宽是 varchar(200)）。"""
    suffix = "（重练）"
    return title[: 200 - len(suffix)] + suffix


def _summary(row: QuizSet, generated: int) -> dict:
    """套卡的对外形状（列表与详情共用，前端只认这一份）。

    `generated` 由调用方给（`COUNT(quizzes)`），**不从行上读 `generated_count`**：
    那一列是缓存，它在题落库之后才写，崩溃窗口里是陈旧的；I1 管的就是「读路径不许
    信列」。`failed_count` 仍读列——R3 之后它不是派生值，它是「这一次跑失败了几道」
    这个事件计数（缺额由卡片上的 `已生成 x/y` 与 `error_message` 表达）。
    """
    return {
        "id": str(row.id),
        "notebook_id": str(row.notebook_id),
        "title": row.title,
        "source": row.source,
        "difficulty": row.difficulty,
        "requested_count": row.requested_count,
        "generated_count": int(generated),
        "failed_count": row.failed_count,
        "status": row.status,
        "origin": row.origin,
        "error_message": row.error_message,
        "auto_retries_used": row.auto_retries_used,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "started_at": row.started_at.isoformat() if row.started_at else None,
        "completed_at": row.completed_at.isoformat() if row.completed_at else None,
        # 出题用的资料 id：卡片据此在产品级清单需要现场提炼时显示
        # 「正在整理这份资料的知识点（1/3）」（Q2 §5）。不暴露它，卡片就只剩
        # 「已生成 0/5」这种看着像卡住了的文案。只给 id，不给文件名/内容。
        "source_file_ids": list(row.source_file_ids or []),
    }


async def _counts(session, set_ids: Sequence) -> dict:
    """一批套卡各有多少道题（一条 `GROUP BY`，不是逐套 `count(*)`）。

    列表页是唯一的批量读路径：逐套计数就是 N+1，评审 §B 已裁定「一条 GROUP BY 同时
    拿到一致与不 N+1」。没有题的套卡不会出现在结果里，调用方用 `.get(id, 0)`。
    """
    ids = list(set_ids)
    if not ids:
        return {}
    rows = await session.execute(
        select(Quiz.set_id, func.count())
        .where(Quiz.set_id.in_(ids))
        .group_by(Quiz.set_id)
    )
    return {row[0]: int(row[1]) for row in rows}


def _quiz_item(quiz: Quiz, latest_attempt: dict | None = None) -> dict:
    """题目对外形状：不带 correct_answer（作答前不给答案）。

    `latest_attempt` 是该用户在这道题上的最后一次作答，没答过是 None；标准答案
    只藏在这条记录里，答过之后**按 verdict 分叉**才回显（Q5b §1.1）：选择题永远给，
    填空 / 简答只有判错才给。判据在 `services/answer_visibility.py`，与提交响应、
    历史列表、重判响应同一份。

    `stale`（Q5c）随这条记录一起给：它是后端算的（判据在 `judge_scheduler`），前端
    只读——前后端各算一份，一处改了另一处不会跟着改。

    `knowledge_point_id` 指向详情里的 `knowledge_points`，凭常识出的老题是 null。

    `source_pages` 是出处：老试卷卡退化成页码（「来自第 3 页」），课件题同理。

    `quiz_type` 是**每道题实际出的**题型（迁移 030）：界面按它选作答控件。`options`
    有没有不能当判据——填空与简答都是 `options IS NULL`。
    """
    if latest_attempt is not None and not reveals_answer(
        quiz.quiz_type, latest_attempt.get("judge_verdict")
    ):
        # 判对 / partial：把那条记录里的参考答案摘掉再给前端。整条记录照给（答案、
        # 次数、评价都在），只是这一项变成 null。pending 的 verdict 也是 null，
        # 同样摘掉——「还没判」不该先把答案念出来。
        latest_attempt = {**latest_attempt, "correct_answer": None}
    return {
        "id": str(quiz.id),
        "question": quiz.question,
        "difficulty": quiz.difficulty,
        "quiz_type": quiz.quiz_type,
        "options": quiz.options,
        # 位置（`0 … requested_count-1`）。题型按**绝对 slot** 取模轮转
        # （`allowed[slot % len(allowed)]`），不给这个数，API 层就没法验证「同一位置
        # 的题型为什么是它」，补缺额之后也看不出某道题原本占哪一格。
        # 可空是库里的第三态（回滚到 R2 之后的行没有位置），不在这里编一个 0。
        "slot": quiz.slot,
        # 解析只给选择题，且**有结论**才给（Q5b §1.3 / Q5c §1.3）：填空 / 简答的
        # `explanation` 是出题时的**评分要点**，答过就贴回页面等于把答案的提纲给出去；
        # 判卷中的行还没有结论，同样不给（那时 `answered` 按「有结论」算，不是「提交过」）。
        "explanation": (
            quiz.explanation
            if reveals_explanation(
                quiz.quiz_type,
                answered=latest_attempt is not None
                and latest_attempt.get("judge_status") == JUDGE_DONE,
            )
            else None
        ),
        "latest_attempt": latest_attempt,
        "knowledge_point_id": (
            str(quiz.knowledge_point_id) if quiz.knowledge_point_id else None
        ),
        "source_pages": list(quiz.source_pages or []),
    }


async def _knowledge_points(session, set_id, notebook_id) -> list[dict]:
    """这套覆盖的知识点（提炼顺序）与各自的**参考题**（S5）。

    派生值（出题数、正确率）不在这里算：前端要的话按 `knowledge_point_id` 从题目列表
    数就是了，口径只留一处。

    `point_id` 是笔记本级知识点那一行（`notebook_knowledge_points.id`），参考题按它
    查——套卡这一行的 `id` 是另一个 id，传错了恒 0 行且不报错。老行的 `point_id` 是
    NULL（P1 之前），它们永远没有参考题。
    """
    rows = (
        await session.execute(
            text(
                """
                SELECT id, file_id, page, chapter, point, section_idx, point_id
                FROM quiz_set_knowledge_points
                WHERE set_id = :set_id
                ORDER BY created_at, id
                """
            ),
            {"set_id": set_id},
        )
    ).mappings().all()

    references = await reference_questions(
        session,
        notebook_id=notebook_id,
        point_ids=[row["point_id"] for row in rows if row["point_id"]],
    )

    return [
        {
            "id": str(row["id"]),
            "file_id": str(row["file_id"]),
            "page": row["page"],
            "chapter": row["chapter"],
            "point": row["point"],
            "section_idx": row["section_idx"],
            "point_id": str(row["point_id"]) if row["point_id"] else None,
            "reference_questions": (
                references.get(str(row["point_id"]), []) if row["point_id"] else []
            ),
        }
        for row in rows
    ]


async def _latest_attempts(session, set_id, user_id: str) -> dict[str, dict]:
    """这套卡里每题的**两个投影**，一条 SQL 出，按 quiz_id 索引（Q5c §1.2）。

    ```
    attempt：最后一次作答（任意状态）  → 卡片用（要能显示「判卷中」）
    done   ：最后一次**已判**的作答    → 统计用（口径不因「正在判」而波动）
    ```

    为什么必须是两个投影，而不是「最后一次作答」一条：

    - 只取最后一次（去掉 `judge_status='done'` 过滤）→ 用户重答一次，这题在判卷的
      2–10 秒里从分母里掉出去，正确率来回跳；判卷失败则永久掉。
    - 只取最后一次已判 → 卡片无法显示「判卷中」，用户提交完看到的是上一次的结果，
      以为没提交上。

    两个投影是同一次扫描出的（`ranked_any` / `ranked_done` 两个窗口函数），口径只在
    这一条 SQL 里：`_quiz_item` 只读 `attempt`，`_set_stats` 只读 `done`，不要再写
    第二份判断。

    **`stale` 在 SQL 里算**（Q5c §1.5）：判据与常数都在 `services/judge_scheduler.py`，
    前端不自己算（前后端各存一份，一处改了另一处不会跟着改）。用 DB 的 `now()` 而不是
    应用时钟——两者在这台机器上差过 10 小时，拿应用钟一比，刚写进去的 pending 出生
    就算滞留。

    `judge_reason` / `judge_verdict` 必须一起取（Q5b §1.2）：前端 `api/quiz-sets.ts`
    已经在读这两项，后端不取，刷新后判对的题就只剩一个绿勾，连评价都没了。
    `correct_answer` 原样取（可能是 NULL），给不给用户看由 `_quiz_item` 按 verdict
    分叉——这里只是读库，不做展示判断。
    """
    rows = (
        await session.execute(
            text(
                f"""
                WITH scoped AS (
                    SELECT h.*
                      FROM user_quiz_history h
                     WHERE h.set_id = :set_id AND h.user_id = :user_id
                ), ranked_any AS (
                    SELECT scoped.*, ROW_NUMBER() OVER (
                               PARTITION BY quiz_id
                               ORDER BY created_at DESC, attempt_number DESC) AS rn
                      FROM scoped
                ), ranked_done AS (
                    SELECT scoped.*, ROW_NUMBER() OVER (
                               PARTITION BY quiz_id
                               ORDER BY created_at DESC, attempt_number DESC) AS rn
                      FROM scoped
                     WHERE judge_status = 'done'
                )
                SELECT a.quiz_id::text AS quiz_id,
                       a.user_answer,
                       a.correct_answer,
                       a.is_correct,
                       a.judge_status,
                       a.judge_verdict,
                       a.judge_reason,
                       a.attempt_number,
                       a.created_at,
                       d.is_correct AS done_is_correct,
                       d.attempt_number AS done_attempt,
                       CASE
                           WHEN a.judge_status = 'failed' THEN true
                           WHEN a.judge_status = 'pending'
                                AND a.created_at <= {STALE_BEFORE_SQL} THEN true
                           ELSE false
                       END AS stale
                  FROM ranked_any a
                  LEFT JOIN ranked_done d
                         ON d.quiz_id = a.quiz_id AND d.rn = 1
                 WHERE a.rn = 1
                """
            ),
            {"set_id": set_id, "user_id": user_id, **JUDGE_STALE_PARAMS},
        )
    ).mappings().all()

    attempts: dict[str, dict] = {}
    for row in rows:
        attempts[row["quiz_id"]] = {
            "attempt": {
                "user_answer": row["user_answer"],
                # 简答题可以没有标准答案串（024 放松了 NOT NULL）：可能真的是 NULL。
                # 读侧按 verdict 决定给不给（见 `_quiz_item`），这里不兜成空串——
                # 空串会渲染成「标准答案：（空白）」，那比 null 更像 bug。
                "correct_answer": row["correct_answer"],
                "is_correct": row["is_correct"],
                # 024 的判卷状态。**不再恒为 done**（Q5c）：pending 是「正在判」，
                # failed 是「没判出来」，前端靠它区分三态
                "judge_status": row["judge_status"],
                # 三档（032）：判对 / partial 不给参考答案的判据
                "judge_verdict": row["judge_verdict"],
                # 判完的评价本身：这一项就是产品里「AI 说了句什么」的全部
                "judge_reason": row["judge_reason"],
                "attempt_number": row["attempt_number"],
                # created_at 是 NOT NULL 列（旧行也由 016 回填过），这里不设防御分支：
                # 响应模型里它是 str，不能悄悄变成 null
                "created_at": row["created_at"].isoformat(),
                # 滞留（Q5c §1.5）：后端 SQL 里算，前端只读
                "stale": bool(row["stale"]),
            },
            # done 投影：`done_attempt is None` 就是「这道题一次都没判出结论」。
            # 用 attempt_number 当「有没有」的标记，而不是拿 is_correct 判 NULL——
            # 老行的 done 也可能没有 is_correct，那时它仍是「已判过」。
            "done": (
                None
                if row["done_attempt"] is None
                else {
                    "is_correct": row["done_is_correct"],
                    "attempt_number": row["done_attempt"],
                }
            ),
        }
    return attempts


def _set_stats(quizzes: list[dict], *, attempts: dict[str, dict]) -> dict:
    """按套统计（前端详情页要的几个数），是 `_latest_attempts` 两个投影的投影。

    口径只有一处，就是那条 SQL（`_latest_attempts`）；这里只是按题数一遍它的结果，
    自己不发 SQL。以前这里另写了一条同源的 DISTINCT ON，改一处忘一处就会出现
    「统计说已做 1，题目却显示未答」。

    - total：这套有几道题
    - attempted / correct / accuracy：**只吃 `done` 投影**（最后一次已判的作答）。
      正在判的那一题不进分母——否则用户每次提交都会看到正确率当场掉一截再弹回来。
    - judging：卡片投影是「pending 且未滞留」的题数（「N 题判卷中」）
    - unjudged：卡片投影是「failed 或滞留 pending」的题数（「N 题未判」）

    `judging` 与 `unjudged` **必须分开**（Q5c §1.4）：合成一个数的话，每次提交都会
    把正常在飞的那 2–10 秒闪成一次「未判」警报。这两个数与 attempted 不互斥：一题
    「上次判完、这次重答还在判」既是 attempted（口径冻结在上次的结论）又是 judging
    （卡片确实在判卷中）——那正是两个投影各自要回答的问题。
    """
    attempted = 0
    correct = 0
    judging = 0
    unjudged = 0

    for item in quizzes:
        entry = attempts.get(item["id"])
        if entry is None:
            continue
        done = entry["done"]
        if done is not None:
            attempted += 1
            if done["is_correct"]:
                correct += 1
        attempt = entry["attempt"]
        if attempt["judge_status"] == JUDGE_PENDING and not attempt["stale"]:
            judging += 1
        elif attempt["judge_status"] != JUDGE_DONE:
            unjudged += 1

    return {
        "total": len(quizzes),
        "attempted": attempted,
        "correct": correct,
        "accuracy": round(correct / attempted, 3) if attempted else 0.0,
        "judging": judging,
        "unjudged": unjudged,
    }


# 全局单例
quiz_set_service = QuizSetService()
