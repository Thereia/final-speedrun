"""试题集（quiz_sets / quizzes / user_quiz_history / quiz_set_knowledge_points）的 SQL 唯一出处。

原来这些语句全在 ``services/quiz_set_service.py`` 里；搬到这里之后，service 只做状态
机判定、事务编排、日志、错误映射与对外形状。

事务边界仍由调用方掌握：每个方法的第一个参数收 ``session``，仓库层不 open session、
不 commit。原因是同一个用例里常常要「读一行 → 条件写 → 读回来」（`finish` / `rename`
/ `fill_failures`），仓库层替调用方开事务就做不到「读与写同一个事务」。

方言：当前时间、时间加减、数组参数、无穷小哨兵、行锁、类型强转一律走
``storage.dialect``（约定见该模块的 docstring），本模块不手写 ``now()`` /
``make_interval`` / ``ANY(...)`` / ``'-infinity'::timestamptz`` / ``FOR UPDATE SKIP
LOCKED`` / ``::``。

剩下两处 PG 专有构造没有方言分支可用：``generate_series`` + ``CROSS JOIN LATERAL``
（`free_slots` 的空位集合）与 ``interval '1 second'``（`expire_leases` 把租约拨到过
去）。两种写法在 SQLite 上都没有对应物，本文件本来也跑不了那两条；加一层空转的片段
只会让「到底等不等价」更难判断（同 ``storage/knowledge_point_repository.py`` 的口径）。

滞留判据的表达式在 ``storage/queries.py``（``stale_before_sql``），阈值由调用方传：
``storage`` 不许反向 import ``services``，而 60 秒这个数是判卷的策略，属于 service。
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime
from typing import Any, Sequence

from sqlalchemy import func, select, text

from storage import dialect
from storage.models import Quiz
from storage.queries import stale_before_sql, stale_params


def _row(row) -> dict:
    """原始 SQL 读回来的行：id 统一成带横线的字符串（见 dialect.uuid_text）。

    PG 的 uuid 列回来是 UUID 对象、SQLite 的 CHAR(32) 回来是十六进制串；对外只给
    一个形状，服务层的字符串比较才两边都成立。
    """
    data = dict(row)
    if "id" in data:
        data["id"] = dialect.uuid_text(data["id"])
    return data


def _uuids(values: Sequence[str]) -> list[uuid.UUID]:
    """租约 SQL 的 id 数组参数：asyncpg 要 uuid 对象，不能给它字符串数组。"""
    return [v if isinstance(v, uuid.UUID) else uuid.UUID(str(v)) for v in values]


def _json(value) -> str | None:
    """JSONB 列的绑定参数：`None` 原样给 SQL 的 NULL，其余先序列化成 JSON 文本。

    它与语句里的 `CAST(:x AS jsonb)` 是一对，缺一个就在运行期炸在「写题行」那一步，
    而那会被 worker 记成「这一题生成失败」。`ensure_ascii=False`：中文原样写，省一次
    转义来回。
    """
    if value is None:
        return None
    return json.dumps(value, ensure_ascii=False)


# `update` 的哨兵：见到它就往 SQL 里拼「当前时间」，而不是绑定一个 Python 算好的时间。
# 不能用字符串 'now()' 冒充值——那会被当成时间字面量，Postgres 直接报错或写进一个
# 诡异的时刻。所有参与租约判据的时间都必须由 SQL 求值：app 钟与 DB 钟偏差超过租约时，
# 「刚认领的卡被判过期」与「死卡永不过期」两种都会静默发生。
SQL_NOW = object()

# 允许通过 `update()` 写的列：白名单而不是过滤黑名单，避免调用方拼出任意列名。
# 租约六列（owner / lease_token / lease_expires_at / lease_reclaims /
# next_visible_at / manual_next_visible_at）刻意不在里面：它们只有下面六个专用方法能写，
# 漏一个进来就是「无条件改租约」的洞。heartbeat_at 也不在里面：它只由 `renew_leases`
# 写（心跳循环），删掉这个入口就是「心跳与管线解耦」的结构保障——管线想顺手刷一下也
# 写不进去。requested_count 同理（R3）：`0 … requested_count-1` 是所有槽位的上界，
# 改了它位置要么越界要么凭空多出空位。
WRITABLE_FIELDS = frozenset(
    {
        "title",
        "source",
        "generated_count",
        "failed_count",
        "error_message",
        "auto_retries_used",
        "started_at",
        "completed_at",
    }
)


class QuizSetRepository:
    """quiz_sets / quizzes / user_quiz_history 的 SQL 仓库。

    方法名是领域操作（`free_slots` / `latest_attempts` / `reclaim_expired`），不是
    「一条语句一个方法」的翻译层。状态机本身（迁移表判定、三态判定、谁的写带哪个
    守卫）留在 ``services/quiz_set_service.py`` 与 ``domain.py``，那是业务的正确性依据。
    出题侧（``services/quiz_generation_service.py``）只读选点计数与知识点行，写只走
    `insert_slot` / `insert_state` 这一对——产物行与租约守卫在同一条语句里，那是
    `AGENTS.md` 长任务契约第 3、4 条的落地处。
    """

    # ------------------------------------------------------------------
    # 读
    # ------------------------------------------------------------------

    async def counts(self, session, set_ids: Sequence) -> dict:
        """一批套卡各有多少道题（一条 `GROUP BY`，不是逐套 `count(*)`）。

        列表页是唯一的批量读路径：逐套计数就是 N+1，评审 §B 已裁定「一条 GROUP BY
        同时拿到一致与不 N+1」。没有题的套卡不会出现在结果里，调用方用 `.get(id, 0)`。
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

    async def free_slots(self, session, set_id: uuid.UUID) -> list[int]:
        """这套还空着的逻辑位置（`0 … requested_count-1` 里没有题目行的那些）。

        空位是「位置的补集」：先读上界，再读已有位置，在 Python 里求差。原来用
        `generate_series` + `CROSS JOIN LATERAL` 一条 SQL 出集合，那是 PG 专有；
        现在两条只读查询，同一个事务内执行。

        读与写之间的并发不改语义：真正占位的是 `insert_slot` 的
        ``ON CONFLICT (set_id, slot) DO NOTHING``，这里多算出一个已被占的位置只会
        让那一次插入返回 0 行（那一位算完成），不会多出题。
        """
        head = (
            await session.execute(
                text("SELECT requested_count FROM quiz_sets WHERE id = :set_id"),
                {"set_id": set_id},
            )
        ).first()
        if head is None:
            return []
        total = int(head[0])
        used = {
            int(row[0])
            for row in (
                await session.execute(
                    text("SELECT slot FROM quizzes WHERE set_id = :set_id"),
                    {"set_id": set_id},
                )
            ).all()
        }
        return [slot for slot in range(total) if slot not in used]

    async def lease_states(self, session, set_ids: Sequence[str]) -> dict[str, str]:
        """按 id 读回 status：续租没续上的差集要回库确认是「正常收尾」还是「被抢」。

        空列表由调用方短路（见 service 的 `lease_states`）：一条 `= ANY('{}')` 也能
        返回空集，但没必要为「没有在途的卡」开一个事务。
        """
        rows = (
            (
                await session.execute(
                    text(
                        "SELECT id, status FROM quiz_sets "
                        f"WHERE {dialect.any_list('id', ':set_ids')}"
                    ),
                    {"set_ids": dialect.any_param(_uuids(set_ids))},
                )
            )
            .mappings()
            .all()
        )
        return {dialect.uuid_text(row["id"]): row["status"] for row in rows}

    async def running_count(self, session, owner: str) -> int:
        """本进程名下还在 running 的卡数（并发上限与停摆观测都看它）。

        从库里数、不从内存集合数：收敛的判据必须来自数据（level-triggered），内存集合
        只服务心跳。`owner = :owner` 让每个进程只数自己的。
        """
        value = (
            await session.execute(
                text(
                    "SELECT count(*) FROM quiz_sets "
                    "WHERE status = 'running' AND owner = :owner"
                ),
                {"owner": owner},
            )
        ).scalar()
        return int(value)

    async def knowledge_points(self, session, *, set_id: uuid.UUID) -> list[dict]:
        """这套卡的知识点行（提炼顺序），字段是 `quiz_set_knowledge_points` 的原始列。

        不 join `notebook_knowledge_points`：参考题由调用方按 `point_id` 另取（那是
        `services/exam_reference_service.py` 的口径，不在这里复制一份）。
        """
        rows = (
            (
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
            )
            .mappings()
            .all()
        )
        return [_row(row) for row in rows]

    async def set_usage(self, session, set_id: uuid.UUID) -> list[dict]:
        """这张套卡已经出了几题，按 `(点, 文件, 节, 页)` 各一行（套内因子的起点）。

        只数真正生成了题的槽（`quizzes`），**不数** `quiz_set_knowledge_points`：后者在选点
        前就被全部候选点填满了，拿它当「已出题数」等于所有点一开场就被缩过水。`point_id`
        可空（按套提炼的老行没有笔记本级身份），要不要计进点粒度由调用方定——三个粒度的
        聚合与 `section_key` 的口径是选点策略的一部分，留在 service。
        """
        rows = (
            (
                await session.execute(
                    text(
                        f"""
                        SELECT {dialect.cast("kp.point_id", "text")} AS point_id,
                               {dialect.cast("kp.file_id", "text")}  AS file_id,
                               kp.section_idx    AS section_idx,
                               kp.page           AS page,
                               COUNT(*)          AS used
                          FROM quizzes q
                          JOIN quiz_set_knowledge_points kp ON kp.id = q.knowledge_point_id
                         WHERE q.set_id = :set_id
                         GROUP BY kp.point_id, kp.file_id, kp.section_idx, kp.page
                        """
                    ),
                    {"set_id": set_id},
                )
            )
            .mappings()
            .all()
        )
        return [_row(row) for row in rows]

    async def point_usage(self, session, set_id: uuid.UUID) -> list[dict]:
        """这张套卡每个知识点出了几道题（补缺额重跑时要接着排）。

        `knowledge_point_id IS NOT NULL` 写在 SQL 里：降级路径出的题没有知识点指向，把它们
        算进某个点等于凭空给那个点加曝光。
        """
        rows = (
            (
                await session.execute(
                    text(
                        f"""
                        SELECT {dialect.cast("knowledge_point_id", "text")} AS point_id,
                               COUNT(*) AS total
                          FROM quizzes
                         WHERE set_id = :set_id AND knowledge_point_id IS NOT NULL
                         GROUP BY knowledge_point_id
                        """
                    ),
                    {"set_id": set_id},
                )
            )
            .mappings()
            .all()
        )
        return [_row(row) for row in rows]

    async def questions(self, session, set_id: uuid.UUID) -> list[str]:
        """这套已经落库的题干，按 `(created_at, id)` 升序。

        worker 补缺额时要把它带给出题模型：不给，补出来的可能是与已有题重复的题。
        空串行在这里滤掉——一行空题干对模型没有意义，混进去只白占一个提示位。

        只读 `quizzes`，不 join：题干的归属就是 `set_id`，调用方拿到的本来就是这一套。
        """
        rows = (
            (
                await session.execute(
                    text(
                        "SELECT question FROM quizzes WHERE set_id = :set_id "
                        "ORDER BY created_at, id"
                    ),
                    {"set_id": set_id},
                )
            )
            .scalars()
            .all()
        )
        return [row for row in rows if row]

    async def latest_attempts(
        self, session, *, set_id: uuid.UUID, user_id: str, stale_seconds: int
    ) -> dict[str, dict[str, Any]]:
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
        这一条 SQL 里：调用方只读 `attempt` 或只读 `done`，不要再写第二份判断。

        **`stale` 在 SQL 里算**（Q5c §1.5）：表达式在 `storage/queries.py`，阈值由
        `stale_seconds` 传进来（判卷策略归 service）。前端不自己算（前后端各存一份，
        一处改了另一处不会跟着改）。用 DB 的 `now()` 而
        不是应用时钟——两者在这台机器上差过 10 小时，拿应用钟一比，刚写进去的 pending
        出生就算滞留。

        `judge_reason` / `judge_verdict` 必须一起取（Q5b §1.2）：前端 `api/quiz-sets.ts`
        已经在读这两项，后端不取，刷新后判对的题就只剩一个绿勾，连评价都没了。
        `correct_answer` 原样取（可能是 NULL），给不给用户看由调用方按 verdict 分叉——
        这里只是读库，不做展示判断。
        """
        rows = (
            (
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
                        SELECT {dialect.cast("a.quiz_id", "text")} AS quiz_id,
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
                                        AND a.created_at <= {stale_before_sql()} THEN true
                                   ELSE false
                               END AS stale
                          FROM ranked_any a
                          LEFT JOIN ranked_done d
                                 ON d.quiz_id = a.quiz_id AND d.rn = 1
                         WHERE a.rn = 1
                        """
                    ),
                    {
                        "set_id": set_id,
                        "user_id": user_id,
                        **stale_params(stale_seconds),
                    },
                )
            )
            .mappings()
            .all()
        )

        attempts: dict[str, dict[str, Any]] = {}
        for row in rows:
            attempts[row["quiz_id"]] = {
                "attempt": {
                    "user_answer": row["user_answer"],
                    # 简答题可以没有标准答案串（024 放松了 NOT NULL）：可能真的是 NULL。
                    # 读侧按 verdict 决定给不给，这里不兜成空串——空串会渲染成
                    # 「标准答案：（空白）」，那比 null 更像 bug。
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
                    # created_at 是 NOT NULL 列（旧行也由 016 回填过），这里不设防御
                    # 分支：响应模型里它是 str，不能悄悄变成 null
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

    # ------------------------------------------------------------------
    # 写（事务由调用方掌握）
    # ------------------------------------------------------------------

    async def update(
        self,
        session,
        set_id: uuid.UUID,
        fields: dict,
        *,
        status: str | None = None,
        allowed_from: Sequence[str] | None = None,
        lease_token: int | None = None,
    ) -> int:
        """一条 UPDATE 落地；返回受影响行数（0 表示条件没命中）。

        三个可选条件，各守一件事（清单也抄在 `domain.py` 的迁移表旁边）：
        `status` 写状态，`allowed_from` 守前态，`lease_token` 守「这一行还是我的」。
        状态与字段分成两个入口：`status` 只由状态机传（传错位置会让 `fields` 里的
        `status` 直接报错），字段只由白名单放行。

        `lease_token` 那一支没有 `COALESCE`：无租约（`lease_expires_at IS NULL`）时
        比较求值是 NULL，不成立——「没有租约就没有持有者」正是想要的语义。
        """
        if status is None and "status" in fields:
            raise ValueError("状态只能通过 transition() 修改")

        assignments: list[str] = []
        params: dict = {"set_id": set_id}

        if status is not None:
            assignments.append("status = :new_status")
            params["new_status"] = status

        for key, value in fields.items():
            if key not in WRITABLE_FIELDS:
                raise ValueError(f"不允许改写的列：{key}")
            if value is SQL_NOW:
                assignments.append(f"{key} = {dialect.sql_now()}")
                continue
            assignments.append(f"{key} = :{key}")
            params[key] = value

        if not assignments:
            return 0

        sql = f"UPDATE quiz_sets SET {', '.join(assignments)} WHERE id = :set_id"
        if allowed_from:
            sql += f" AND {dialect.any_list('status', ':allowed_from')}"
            params["allowed_from"] = dialect.any_param(list(allowed_from))
        if lease_token is not None:
            sql += (
                " AND status = 'running'"
                " AND lease_token = :lease_token"
                f" AND lease_expires_at > {dialect.sql_now()}"
            )
            params["lease_token"] = int(lease_token)

        result = await session.execute(text(sql), params)
        return result.rowcount or 0

    async def progress(self, session, set_id: uuid.UUID) -> dict | None:
        """这套要求几道、现在库里真有几道；行不存在（卡被删）返回 None。

        `generated` 数的是 `COUNT(quizzes)` 而不是 `generated_count` 列：列会在题落库
        之后才写，崩溃窗口里是陈旧的。读路径一律现算。
        """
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
                    {"set_id": set_id},
                )
            )
            .mappings()
            .first()
        )
        return _row(row) if row is not None else None

    async def claim(
        self,
        session,
        *,
        set_id: uuid.UUID,
        owner: str,
        lease_seconds: int,
        auto_retry_limit: int,
        claimable: Sequence[str],
    ) -> list[dict]:
        """按 id 认领一张卡：可认领就推成 running 并拿到这一代的令牌；否则空列表。

        与 `claim_next` 同一条 SQL 形状，只是按 id 定位、不要 `SKIP LOCKED`：单行并发
        由行锁加 READ COMMITTED 的条件重检兜住——输的那一方拿到行锁后重算 WHERE，
        status 已经不是可认领前态，影响 0 行。

        令牌只能是 SQL 里的 `lease_token + 1`：由 Python 从快照算就是丢失更新（两人都
        读到 3，都写 4，两次认领共用一个令牌，后面所有条件写一起失效）。
        """
        rows = (
            (
                await session.execute(
                    text(
                        f"""
                        UPDATE quiz_sets
                           SET status = 'running',
                               owner = :owner,
                               lease_token = lease_token + 1,
                               lease_expires_at = {dialect.interval_after(dialect.sql_now(), ':lease_seconds')},
                               heartbeat_at = {dialect.sql_now()},
                               started_at = COALESCE(started_at, {dialect.sql_now()}),
                               error_message = NULL,
                               manual_next_visible_at = NULL,
                               -- 「这一次跑失败了几道」只在这一次跑里数：不归零的话，
                               -- 一张 5 道的卡重试两轮各失败 2 次会显示「4 道失败」。
                               -- 缺额不在这里，它由卡片上的「已生成 x/y」与
                               -- error_message 表达（§4.2）。
                               failed_count = 0,
                               auto_retries_used = CASE WHEN status = 'failed'
                                                        THEN auto_retries_used + 1
                                                        ELSE auto_retries_used END
                         WHERE id = :set_id
                           AND {dialect.any_list('status', ':claimable')}
                           AND COALESCE(manual_next_visible_at, next_visible_at, {dialect.never()}) <= {dialect.sql_now()}
                           AND (status <> 'failed' OR auto_retries_used < :auto_retry_limit)
                        RETURNING id, lease_token
                        """
                    ),
                    {
                        "set_id": set_id,
                        "owner": owner,
                        "lease_seconds": int(lease_seconds),
                        "claimable": dialect.any_param(list(claimable)),
                        "auto_retry_limit": int(auto_retry_limit),
                    },
                )
            )
            .mappings()
            .all()
        )
        return [_row(row) for row in rows]

    async def claim_next(
        self,
        session,
        *,
        owner: str,
        lease_seconds: int,
        auto_retry_limit: int,
        claimable: Sequence[str],
    ) -> list[dict]:
        """从候选里挑一张认领（收敛派发用）；没有候选就是空列表。

        `FOR UPDATE SKIP LOCKED` 只在「从一堆候选里挑一行」时才有意义：另一个进程正在
        抢的行直接跳过，不去等它的锁。
        """
        rows = (
            (
                await session.execute(
                    text(
                        f"""
                        UPDATE quiz_sets AS q
                           SET status = 'running',
                               owner = :owner,
                               lease_token = q.lease_token + 1,
                               lease_expires_at = {dialect.interval_after(dialect.sql_now(), ':lease_seconds')},
                               heartbeat_at = {dialect.sql_now()},
                               started_at = COALESCE(q.started_at, {dialect.sql_now()}),
                               error_message = NULL,
                               manual_next_visible_at = NULL,
                               failed_count = 0,
                               auto_retries_used = CASE WHEN q.status = 'failed'
                                                        THEN q.auto_retries_used + 1
                                                        ELSE q.auto_retries_used END
                          FROM (
                                SELECT id AS cid FROM quiz_sets
                                 WHERE {dialect.any_list('status', ':claimable')}
                                   AND COALESCE(manual_next_visible_at, next_visible_at, {dialect.never()}) <= {dialect.sql_now()}
                                   AND (status <> 'failed' OR auto_retries_used < :auto_retry_limit)
                                 ORDER BY created_at, id
                                 LIMIT 1
                                   {dialect.for_update_skip_locked()}
                               ) AS c
                         WHERE q.id = c.cid
                           AND {dialect.any_list('q.status', ':claimable')}
                           AND (q.status <> 'failed' OR q.auto_retries_used < :auto_retry_limit)
                        RETURNING id, lease_token
                        """
                    ),
                    {
                        "owner": owner,
                        "lease_seconds": int(lease_seconds),
                        "claimable": dialect.any_param(list(claimable)),
                        "auto_retry_limit": int(auto_retry_limit),
                    },
                )
            )
            .mappings()
            .all()
        )
        return [_row(row) for row in rows]

    async def renew_leases(
        self,
        session,
        *,
        owner: str,
        set_ids: Sequence[str],
        lease_seconds: int,
    ) -> list[str]:
        """续租，返回这一次真的续上了的 id。

        `owner` 用等值比较而不是 LIKE：`--reload` 与 pid 复用会让 `LIKE 'host:1234%'`
        串到已经死掉的进程的租约上，把别人的卡续活。

        `id = ANY(:set_ids)` 是必须的（只按 owner 会造出新的永久卡死）：管线协程被取消
        时没写终态，行还是 running；只按 owner 续租的话这张卡租约永远有效，收敛永远不
        回收，停到进程重启为止。
        """
        rows = (
            (
                await session.execute(
                    text(
                        f"""
                        UPDATE quiz_sets
                           SET heartbeat_at = {dialect.sql_now()},
                               lease_expires_at = {dialect.interval_after(dialect.sql_now(), ':lease_seconds')}
                         WHERE status = 'running'
                           AND owner = :owner
                           AND {dialect.any_list('id', ':set_ids')}
                        RETURNING id
                        """
                    ),
                    {
                        "owner": owner,
                        "lease_seconds": int(lease_seconds),
                        "set_ids": dialect.any_param(_uuids(set_ids)),
                    },
                )
            )
            .mappings()
            .all()
        )
        return [dialect.uuid_text(row["id"]) for row in rows]

    async def reclaim_expired(
        self, session, *, lease_seconds: int, limit: int
    ) -> list[dict]:
        """回收：租约过期的 running → pending（带退避），次数到顶则 interrupted。

        `SET` 里所有表达式看的是**旧行**，所以 `lease_reclaims + 1` 在四处一致；`CASE`
        让「回 pending 还是判死」「退避多少」「写不写 error_message」在一条语句里原子
        决定，不需要先查后改。

        过期判据不写 `lease_expires_at IS NOT NULL`：NULL 一律当「无限久以前」，否则升级
        前在跑的 running 行既不会被收尾也不会被回收，一个字节都不动。

        `generated_count` 顺手刷成 `COUNT(*)`：判 `interrupted` 也是终态，而列留在库里
        就一定有人直接 `SELECT` 它（§4.8）。它只是缓存，判据一律用 `COUNT`。
        """
        rows = (
            (
                await session.execute(
                    text(
                        f"""
                        UPDATE quiz_sets
                           SET status = CASE WHEN lease_reclaims + 1 >= :limit
                                             THEN 'interrupted' ELSE 'pending' END,
                               lease_reclaims = lease_reclaims + 1,
                               generated_count = (SELECT count(*) FROM quizzes q
                                                   WHERE q.set_id = quiz_sets.id),
                               next_visible_at = CASE WHEN lease_reclaims + 1 >= :limit
                                                      THEN next_visible_at
                                                      ELSE {dialect.interval_after(dialect.sql_now(), dialect.cast("(:lease_seconds * (lease_reclaims + 1)) / 2", "int"))} END,
                               owner = NULL,
                               lease_expires_at = NULL,
                               error_message = CASE WHEN lease_reclaims + 1 >= :limit
                                                    THEN '上次生成中断' ELSE error_message END,
                               completed_at = CASE WHEN lease_reclaims + 1 >= :limit
                                                   THEN {dialect.sql_now()} ELSE completed_at END
                         WHERE status = 'running'
                           AND COALESCE(lease_expires_at, {dialect.never()}) < {dialect.sql_now()}
                        RETURNING id, status, lease_reclaims
                        """
                    ),
                    {"lease_seconds": int(lease_seconds), "limit": int(limit)},
                )
            )
            .mappings()
            .all()
        )
        return [_row(row) for row in rows]

    async def finish_satisfied(self, session) -> list[dict]:
        """收尾：租约过期但题已经出够数的 running → completed（先于回收）。

        判据是 `count(*)` 不是 `generated_count` 列：列会撒谎（它在题落库之后才写），
        产物行不会。顺便把列修正成真值。

        **R3 之后行数有上界**：`UNIQUE(set_id, slot)` 让每个位置最多一行、位置只有
        `0…requested-1`，所以 `COUNT(quizzes) <= requested_count` 永远成立，`n >=
        requested` 与 `n == requested` 等价。R3 之前这条判据是过宽的（题干换个说法就能
        再进一行），那时只能靠 `>=` 把多出来的行收进来。
        """
        rows = (
            (
                await session.execute(
                    text(
                        f"""
                        UPDATE quiz_sets AS q
                           SET status = 'completed',
                               generated_count = s.n,
                               completed_at = {dialect.sql_now()},
                               owner = NULL,
                               lease_expires_at = NULL
                          FROM (SELECT set_id, count(*) AS n FROM quizzes GROUP BY set_id) AS s
                         WHERE q.id = s.set_id
                           AND q.status = 'running'
                           AND COALESCE(q.lease_expires_at, {dialect.never()}) < {dialect.sql_now()}
                           AND s.n >= q.requested_count
                        RETURNING id, generated_count
                        """
                    )
                )
            )
            .mappings()
            .all()
        )
        return [_row(row) for row in rows]

    async def expire_leases(self, session, owner: str) -> int:
        """把本进程还持有的租约置到过去；返回影响了几行。

        不写终态（status 不动）：管线可能还活着，收尾由取消路径负责。这里只保证下一个
        进程的第一轮收敛立刻接手，不用白等一个租约周期。
        """
        rows = (
            (
                await session.execute(
                    text(
                        f"""
                        UPDATE quiz_sets
                           SET lease_expires_at = {dialect.sql_now_minus(1)}
                         WHERE status = 'running'
                           AND owner = :owner
                           AND lease_expires_at > {dialect.sql_now()}
                        RETURNING id
                        """
                    ),
                    {"owner": owner},
                )
            )
            .mappings()
            .all()
        )
        return len(rows)

    async def mark_manual_retry(
        self, session, set_id: uuid.UUID, *, fillable: Sequence[str]
    ) -> int:
        """用户点「补全/重试」：立刻可见 + 自动回收计数归零。返回影响行数。

        为什么不走 `update`：这两列在 `WRITABLE_FIELDS` 之外，只有本方法能写。

        为什么归零：`lease_reclaims` 记的是「连续」自动回收次数。不归零的话，数到 3 被
        判 interrupted 的卡，用户点补全后重跑又抖一次 → `3 + 1 >= 3` 立刻再判死，点多少
        次都在第 0 轮被回收，永久锁死在上限。

        为什么不归零 `auto_retries_used`：那是自动重试策略的额度，与用户的点击是两个
        数，混成一个就看不出「自动重试还剩几次」。

        两条写入必须在同一条语句里：分开就出现「计数归零了但卡还看不见」，用户点完没
        反应会再点一次。时间由 SQL 求值，不从 Python 传（见 `SQL_NOW` 的注释）。
        """
        result = await session.execute(
            text(
                f"""
                UPDATE quiz_sets
                   SET manual_next_visible_at = {dialect.sql_now()},
                       lease_reclaims = 0
                 WHERE id = :set_id
                   AND {dialect.any_list('status', ':fillable')}
                RETURNING id
                """
            ),
            {
                "set_id": set_id,
                "fillable": dialect.any_param(list(fillable)),
            },
        )
        return result.rowcount or 0

    # ------------------------------------------------------------------
    # 产物行（quizzes）：写一位，以及写不进去时回库问原因
    # ------------------------------------------------------------------

    async def insert_slot(
        self,
        session,
        *,
        quiz_id: uuid.UUID,
        set_id: uuid.UUID,
        slot: int,
        lease_token: int,
        question: str,
        correct_answer: str,
        options: list[str] | None,
        quiz_type: str,
        explanation: str | None,
        created_at: datetime,
        updated_at: datetime,
        source_chunk_ids: list[str] | None,
        source_pages: list[int | None] | None,
        source_file_id: uuid.UUID | None,
        knowledge_point_id: uuid.UUID | None,
    ) -> dict | None:
        """写这张套卡的第 `slot` 位；返回 `{id, slot}`，被挡住返回 None。

        **一条语句里两件事，拆开任何一件都会出错**：

        ```
        租约守卫  FROM quiz_sets s WHERE ... s.status = 'running'
                            AND s.lease_token = :lease_token
                            AND s.lease_expires_at > now()
        位置唯一  ON CONFLICT (set_id, slot) DO NOTHING
        ```

        租约守卫必须留在同一条 `INSERT ... SELECT` 里（`AGENTS.md` 长任务契约第 4 条）。
        拆成「先查租约、再插入」就有一个窗口：查的时候卡还是我的，插入时它已经被回收、
        被别人重新认领，于是这一行落进了别人的卡里——那是两个进程各写一遍、计数翻倍。
        写进 `WHERE` 之后，「判租约」与「插入」是同一个快照。

        `lease_expires_at > now()` 刻意不写 `COALESCE`：无租约（NULL）与任何值比较都不
        成立，「没有租约就没有持有者」正是想要的语义。时间由 SQL 求值
        （`dialect.sql_now`）而不是从 Python 传：app 钟与 DB 钟偏差超过一个租约周期时，
        「刚认领的卡被判过期」与「死卡永不过期」两种都会静默发生。

        `FROM quiz_sets s` 只是普通 SELECT 读快照，**不取行锁**：认领、心跳、回收都在写
        那一行，这里加锁只会与它们排队。

        `ON CONFLICT (set_id, slot) DO NOTHING` 是「一个位置只有一道题」的硬约束，撞槽是
        **预期结果**：返回 0 行、不抛异常。调用方拿它与「丢租约」分开处理——前者算这一位
        完成，后者整批停手。`RETURNING` 让「插进去了」与「被挡住」直接由行有无区分，
        不需要再查一次。

        JSONB 三列必须先序列化再 `CAST(... AS jsonb)`：走 ORM 时类型系统代劳，裸 SQL 没人
        代劳。这是本方法最容易在运行期才炸的一处，序列化就配在下面的 `_json`。
        """
        row = (
            (
                await session.execute(
                    text(
                        f"""
                        INSERT INTO quizzes (
                            id, set_id, slot, question, correct_answer, options, explanation,
                            quiz_type,
                            created_at, updated_at, source_chunk_ids, source_pages,
                            source_file_id, knowledge_point_id
                        )
                        SELECT :id, :set_id, :slot, :question, :correct_answer,
                               {dialect.cast(":options", "json")}, :explanation,
                               :quiz_type,
                               :created_at, :updated_at,
                               {dialect.cast(":source_chunk_ids", "json")},
                               {dialect.cast(":source_pages", "json")},
                               :source_file_id, :knowledge_point_id
                          FROM quiz_sets s
                         WHERE s.id = :set_id
                           AND s.status = 'running'
                           AND s.lease_token = :lease_token
                           AND s.lease_expires_at > {dialect.sql_now()}
                        ON CONFLICT (set_id, slot) DO NOTHING
                        RETURNING id, slot
                        """
                    ),
                    {
                        "id": quiz_id,
                        "set_id": set_id,
                        "slot": int(slot),
                        "question": question,
                        "correct_answer": correct_answer,
                        "options": _json(options),
                        "explanation": explanation,
                        "quiz_type": quiz_type,
                        "created_at": created_at,
                        "updated_at": updated_at,
                        "source_chunk_ids": _json(source_chunk_ids),
                        "source_pages": _json(source_pages),
                        "source_file_id": source_file_id,
                        "knowledge_point_id": knowledge_point_id,
                        "lease_token": int(lease_token),
                    },
                )
            )
            .mappings()
            .first()
        )
        return _row(row) if row is not None else None

    async def insert_state(
        self, session, *, set_id: uuid.UUID, slot: int
    ) -> dict | None:
        """产物行写成 0 行时回库问清楚属于哪一种：卡没了、丢租约、还是撞槽。

        三个投影在一条语句里，因为它们是同一次观测的三个面：`lease_alive` 用 SQL 的
        `now()` 判（与 `insert_slot` 同一个钟），不在 Python 里拿 `datetime.now()` 比——
        两把钟差一点就会把「还活着」判成「已过期」，而那会把一次并发插槽说成丢租约。
        `slot_taken` 用 `EXISTS` 而不是 `count(*)`：只问「这一位有没有行」，`UNIQUE
        (set_id, slot)` 已经保证最多一行。

        三种结局谁优先、抛什么、返回什么，全部留在调用方：那是「丢租约立刻停手」这条
        策略，不是存储细节。行不存在返回 None（卡被删了）。
        """
        row = (
            (
                await session.execute(
                    text(
                        f"""
                        SELECT s.status,
                               s.lease_token,
                               s.lease_expires_at > {dialect.sql_now()} AS lease_alive,
                               EXISTS (
                                   SELECT 1 FROM quizzes q
                                    WHERE q.set_id = s.id AND q.slot = :slot
                               ) AS slot_taken
                          FROM quiz_sets s
                         WHERE s.id = :set_id
                        """
                    ),
                    {"set_id": set_id, "slot": int(slot)},
                )
            )
            .mappings()
            .first()
        )
        return _row(row) if row is not None else None

