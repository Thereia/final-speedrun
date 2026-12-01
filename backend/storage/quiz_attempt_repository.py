"""作答记录（``user_quiz_history``，含少量 ``quizzes`` 读）的 SQL 唯一出处。

原来这些语句全在 ``services/quiz_submission_service.py`` 里；搬到这里之后，service 只做
判卷状态机判定、事务编排、日志、错误映射与对外形状。

两张表的分工：``user_quiz_history`` 一行一次作答（``judge_status`` / ``judge_verdict``
是判卷状态机，迁移 024 / 032），``quizzes`` 只读题干、难度与**实际题型**
（``quizzes.quiz_type``，迁移 030——它决定要不要过模型，不能靠 options 猜）。

事务边界仍由调用方掌握：每个方法第一个参数收 ``session``，仓库层不 open session、
不 commit。这里的理由比别处更硬：提交是「先落一行 pending（事务 1）→ 事务外调模型 →
回写（事务 2）」三段，仓库层替调用方开事务，就把一次 10s 的模型调用圈进事务里了。
所以本模块的方法只发语句、只返回事实（行数 / 行 / 标量），不决定什么时候提交。

方言：类型强转（原来的 ``h.quiz_id::text``）走 ``storage.dialect.cast``；滞留判据走
``storage/queries.py`` 的 ``stale_before_sql`` / ``stale_params``。本模块不手写 ``::``
也不手写 ``now()``。

滞留阈值由调用方传（``stale_seconds``）：``storage`` 不许反向 import ``services``，而
「多久算滞留」是判卷策略，住在 ``services/judge_scheduler.py`` 的
``JUDGE_STALE_SECONDS``。**本模块里没有第二个 60**，调用方传多少就是多少。

剩下几处 PG 专有构造已经改写成两种库都认的写法，没有留分支：
``GROUPING SETS ((), (difficulty))`` 拆成两段 ``UNION ALL``（``is_total`` 区分整体那
行），``DISTINCT ON`` 换成 ``ROW_NUMBER()`` 子查询。``COUNT(*) FILTER (WHERE ...)``、
窗口函数、``NULLS LAST`` 两边都支持，不动。
"""

from __future__ import annotations

import uuid

from sqlalchemy import text

from storage import dialect
from storage.queries import stale_before_sql, stale_params

# ----------------------------------------------------------------------
# 共用筛选片段
# ----------------------------------------------------------------------


def _history_scope(
    user_id: str, notebook_id: uuid.UUID | None, difficulty: str | None
) -> tuple[str, dict]:
    """历史统计 / 未判数 / 列表三处共用的筛选片段与参数（只拼一次，三处同一份口径）。

    **「已判」口径（024）刻意不在这里**：``pending`` / ``failed`` 的行既不是正确率的
    分子也不是分母——一次作答在判出结果之前没有「做对没做对」这件事。三个读者里统计
    与列表各自拼上 ``AND h.judge_status = 'done'``，未判数**不带**它：它数的正是
    「还有几题没有结论」，带上就恒为 0。

    两段筛选分开写（而不是在片段里拼一个反条件）是有意的：往同一个片段里塞反条件会
    把它写坏，下一个人再往里加一条筛选就会顺手也带上反条件。

    片段只拼一次、三处共用同一份 params，否则「按难度筛」时卡片和列表会对不上。
    """
    scope_sql = ""
    params: dict = {"user_id": user_id}
    if notebook_id:
        scope_sql += " AND h.notebook_id = :notebook_id"
        params["notebook_id"] = dialect.uuid_param(notebook_id)

    if difficulty:
        scope_sql += " AND q.difficulty = :difficulty"
        params["difficulty"] = difficulty
    return scope_sql, params


def _quiz_scope(
    user_id: str, notebook_id: uuid.UUID | None, difficulty: str | None
) -> tuple[str, dict]:
    """题库列表 / 总数共用的 WHERE 片段与参数。

    两张旧表的 UNION 已经不存在：一张 ``quizzes`` 按套卡归属（``quiz_sets.user_id``）
    筛选就够，题型由套卡的 ``source`` 决定。
    """
    where_sql = "WHERE s.user_id = :user_id"
    params: dict = {"user_id": user_id}
    if notebook_id:
        where_sql += " AND s.notebook_id = :notebook_id"
        params["notebook_id"] = dialect.uuid_param(notebook_id)
    if difficulty:
        where_sql += " AND q.difficulty = :difficulty"
        params["difficulty"] = difficulty
    return where_sql, params


class QuizAttemptRepository:
    """作答记录与题库读的 SQL 仓库。

    方法名是领域问题（``next_attempt_number`` / ``latest_judge_state`` /
    ``history_stats``），不是「一条语句一个方法」的翻译层：每条语句带的条件（回写的
    持有条件、重判准入的三档、统计的分组级）都在方法里读得出来，调用方不需要回到
    service 才能知道「这一行凭什么能被写」。

    判卷状态机本身（谁能重判、什么时候 409）留在
    ``services/quiz_submission_service.py``：那是业务的正确性依据，仓库只回答
    「这一行现在是什么状态」。
    """

    # ------------------------------------------------------------------
    # 读
    # ------------------------------------------------------------------

    async def next_attempt_number(
        self, session, *, user_id: str, quiz_id: uuid.UUID
    ) -> int:
        """这道题这一次是第几次作答（``MAX + 1``，后端算，不由前端传）。

        已知债务（Q5c §7）：两个请求同时提交会算出同一个数、撞
        ``uq_user_quiz_history_quiz_attempt``。修它要动事务结构，不在本次范围；调用方
        在那条 ``IntegrityError`` 上记一条 ``quiz_attempt_conflict`` 日志。
        """
        value = (
            await session.execute(
                text(
                    """
                    SELECT COALESCE(MAX(attempt_number), 0)
                    FROM user_quiz_history
                    WHERE user_id = :user_id AND quiz_id = :quiz_id
                    """
                ),
                {
                    "user_id": user_id,
                    "quiz_id": dialect.uuid_param(quiz_id),
                },
            )
        ).scalar()
        return int(value) + 1

    async def latest_judge_state(
        self,
        session,
        *,
        user_id: str,
        quiz_id: uuid.UUID,
        stale_seconds: int,
    ) -> dict | None:
        """这道题**最后一次作答**的判卷状态，带一个算好的 ``stale``；没有作答返回 None。

        ``stale`` 在 SQL 里算，不在 Python 里算：``failed`` 天然滞留（判卷已经失败
        退出、没有人在接着判），``pending`` 只有早于这一刻才算滞留（那一轮已经死了：
        进程被 kill / 任务被取消）。表达式在 ``storage/queries.py``，阈值由调用方传。

        **必须用 DB 的时钟**：拿应用进程的 ``datetime.now()`` 去比库里的 ``created_at``
        是两台机器的时钟相减。这台开发机上实测过应用与 VM 里的 PG 差 10 小时——那样一
        比，刚写进去的 pending 一行出生就算「滞留」，界面上每次提交都喊「判卷卡住了」。

        ``judge_verdict`` 一起取：``partial`` 也是可重判的一档（Q5b §3.1），只看
        ``judge_status`` 会把它当成「已经判完了」挡掉。
        """
        row = (
            (
                await session.execute(
                    text(
                        f"""
                        SELECT id, judge_status, judge_verdict,
                               (judge_status = 'failed'
                                OR (judge_status = 'pending'
                                    AND created_at <= {stale_before_sql()})) AS stale
                          FROM user_quiz_history
                         WHERE user_id = :user_id AND quiz_id = :quiz_id
                         ORDER BY created_at DESC, attempt_number DESC
                         LIMIT 1
                        """
                    ),
                    {
                        "user_id": user_id,
                        "quiz_id": dialect.uuid_param(quiz_id),
                        **stale_params(stale_seconds),
                    },
                )
            )
            .mappings()
            .first()
        )
        return dict(row) if row is not None else None

    async def attempt_answer(self, session, *, history_id: uuid.UUID) -> str:
        """那一次作答的答案文本（列可空，兜空串）。

        按 ``id`` 单独读、不从 ``latest_judge_state`` 那条 SELECT 里一起取：判卷的对象
        是**那一次作答**，不是当前题目，所以答案要按那条记录的 id 读回来。两段读在
        同一个事务里，而 ``user_answer`` 写进去之后不再被改，读回的就是那一次作答。
        """
        value = (
            await session.execute(
                text("SELECT user_answer FROM user_quiz_history WHERE id = :id"),
                {"id": dialect.uuid_param(history_id)},
            )
        ).scalar()
        return value or ""

    async def history_stats(
        self,
        session,
        *,
        user_id: str,
        notebook_id: uuid.UUID | None,
        difficulty: str | None,
    ) -> list[dict]:
        """历史统计的分组行：「整体」一行 + 每个难度一行（一条 SQL，同一次聚合）。

        口径（只在这一条 SQL 里，别在 Python 里再算一遍）：

        - 「每题只认最后一次」= 窗口函数里 ``rn = 1``，只写一次。同一道题做 3 次，
          分母仍是 1 道题。
        - 两个分组级写成两段 ``UNION ALL``（原来是 ``GROUPING SETS ((), (difficulty))``，
          PG 专有）：第一段不带 ``GROUP BY``，出整体那行（空输入也出一行，COUNT 全 0），
          ``is_total`` 写死 1；第二段 ``GROUP BY difficulty``，``is_total`` 写死 0。
          ``is_total`` 这个长度固定的常量列就是原来 ``GROUPING(difficulty)`` 的用处——
          难度本身可能为 NULL，不能靠「difficulty 是 NULL」区分整体行，所以不能只按
          ``difficulty`` 去重（那会把 NULL 难度那一组和整体行合并掉）。
        - ``COUNT(*)`` 是记录条数（``total_attempts``，也是分页 total），
          ``COUNT(*) FILTER (WHERE rn = 1)`` 才是题的条数（``unique_quizzes``）。
        - ``ORDER BY`` 里 ``created_at`` 相同时用 ``attempt_number`` 兜底，保证取到的
          是确定的最后一条。
        - ``difficulty NULLS LAST`` 是显式写出来的：PG 的 ``ORDER BY ... ASC`` 默认就是
          NULLS LAST，SQLite 默认是 NULLS FIRST。不写这一句，同一个库在两种引擎上会
          把「难度为 NULL 的那一组」排到不同位置——结果是同一批行、不同顺序。

        整体那行（``is_total`` 为真）恒存在，调用方可以直接取；其余行按难度。
        """
        scope_sql, params = _history_scope(user_id, notebook_id, difficulty)
        rows = (
            (
                await session.execute(
                    text(
                        """
                        WITH ranked AS (
                            SELECT
                                q.difficulty AS difficulty,
                                h.is_correct,
                                ROW_NUMBER() OVER (
                                    PARTITION BY h.quiz_id
                                    ORDER BY h.created_at DESC, h.attempt_number DESC
                                ) AS rn
                            FROM user_quiz_history h
                            JOIN quizzes q ON h.quiz_id = q.id
                            JOIN quiz_sets s ON q.set_id = s.id
                            WHERE h.user_id = :user_id
                        """
                        + " AND h.judge_status = 'done'"
                        + scope_sql
                        + """
                        )
                        SELECT
                            NULL AS difficulty,
                            1 AS is_total,
                            COUNT(*) FILTER (WHERE rn = 1) AS unique_quizzes,
                            COUNT(*) FILTER (WHERE rn = 1 AND is_correct) AS correct,
                            COUNT(*) AS total_attempts
                        FROM ranked
                        UNION ALL
                        SELECT
                            difficulty,
                            0 AS is_total,
                            COUNT(*) FILTER (WHERE rn = 1) AS unique_quizzes,
                            COUNT(*) FILTER (WHERE rn = 1 AND is_correct) AS correct,
                            COUNT(*) AS total_attempts
                        FROM ranked
                        GROUP BY difficulty
                        ORDER BY is_total DESC, difficulty NULLS LAST
                        """
                    ),
                    params,
                )
            )
            .mappings()
            .fetchall()
        )
        return [dict(row) for row in rows]

    async def unjudged_count(
        self,
        session,
        *,
        user_id: str,
        notebook_id: uuid.UUID | None,
        difficulty: str | None,
    ) -> int:
        """还有几题的**最后一次作答**没有结论（Q4 的「未判几题」）。

        它回答的是「还有几题没有结论」，与正确率的分子分母无关：界面必须显示，否则
        用户会在「答了 5 题、3 题判卷失败」时只看到「正确率 2/2」，读成「我全对」。

        ``ROW_NUMBER() ... WHERE rn = 1``（原来是 PG 专有的 ``DISTINCT ON (h.quiz_id)``）
        只留每题最后一次：一道题答了三次、最后两次失败，它仍是**一题**没有结论，不是
        两题。排序键末位的 ``h.id`` 只是把并列时的取行顺序定下来：``attempt_number``
        在 ``(user_id, quiz_id)`` 上唯一（``uq_user_quiz_history_quiz_attempt``），并列
        本来不会发生，所以它不改变取到哪一行。
        """
        scope_sql, params = _history_scope(user_id, notebook_id, difficulty)
        value = (
            await session.execute(
                text(
                    """
                    SELECT count(*)
                      FROM (
                        SELECT h.judge_status,
                               ROW_NUMBER() OVER (
                                   PARTITION BY h.quiz_id
                                   ORDER BY h.created_at DESC, h.attempt_number DESC, h.id
                               ) AS rn
                          FROM user_quiz_history h
                          JOIN quizzes q ON h.quiz_id = q.id
                          JOIN quiz_sets s ON q.set_id = s.id
                         WHERE h.user_id = :user_id
                        """
                    + scope_sql
                    + """
                      ) latest
                     WHERE latest.rn = 1
                       AND latest.judge_status <> 'done'
                    """
                ),
                params,
            )
        ).scalar()
        return int(value or 0)

    async def history_page(
        self,
        session,
        *,
        user_id: str,
        notebook_id: uuid.UUID | None,
        difficulty: str | None,
        limit: int,
        offset: int,
    ) -> list[dict]:
        """一页作答历史（一次作答一行，新的在前），只含已判的行。

        这条查询从 history 起手 JOIN ``quizzes`` / ``quiz_sets``：题型与题目内容在合表
        （016）之后只有这一个来源。

        ``quiz_kind`` 与 ``quiz_type`` 是两个不同的东西，别名**不能合并**（SQL 里有
        注释）：前者是「这道题实际出的题型」，决定给不给参考答案；后者是旧接口的题型
        名。同名会让 ``mappings`` 取到后一个，把响应的 ``type`` 变成 ``fill_blank``。

        ``correct_answer`` 原样取（可能是 NULL）：给不给用户看由调用方按 verdict 分叉，
        这里只是读库，不做展示判断。
        """
        scope_sql, params = _history_scope(user_id, notebook_id, difficulty)
        params["limit"] = limit
        params["offset"] = offset
        rows = (
            (
                await session.execute(
                    text(
                        f"""
                        SELECT
                            h.id,
                            {dialect.cast("h.quiz_id", "text")} as quiz_id,
                            CASE WHEN s.source = 'past_exam' THEN 'past_exam_quiz'
                                 ELSE 'material_quiz' END as quiz_type,
                            q.question,
                            q.difficulty,
                            -- 这一列决定「给不给参考答案」：选择题永远给，其余只有判错才给。
                            -- 别名不能叫 quiz_type：上面那个 CASE 已经占了同一个名字（旧接口的
                            -- 题型名），同名会让 mappings 取到后一个，把 `type` 变成 fill_blank。
                            q.quiz_type AS quiz_kind,
                            h.is_correct,
                            h.judge_verdict,
                            h.user_answer,
                            h.correct_answer,
                            h.time_spent_seconds,
                            h.attempt_number,
                            h.created_at,
                            h.notebook_id
                        FROM user_quiz_history h
                        JOIN quizzes q ON h.quiz_id = q.id
                        JOIN quiz_sets s ON q.set_id = s.id
                        WHERE h.user_id = :user_id
                        """
                        + " AND h.judge_status = 'done'"
                        + scope_sql
                        + " ORDER BY h.created_at DESC LIMIT :limit OFFSET :offset"
                    ),
                    params,
                )
            )
            .mappings()
            .fetchall()
        )
        return [dict(row) for row in rows]

    async def quizzes_page(
        self,
        session,
        *,
        user_id: str,
        difficulty: str | None,
        notebook_id: uuid.UUID | None,
        limit: int,
        offset: int,
    ) -> list[dict]:
        """按难度（可选按笔记本）翻一页题库：``quizzes`` 的原始列，含旧接口的题型名。

        排序是 ``(difficulty, id)``：同一难度内的顺序稳定，翻页不会跳行。总数不在这里
        （``count_quizzes``），两条语句共用 ``_quiz_scope`` 的同一份筛选。
        """
        where_sql, params = _quiz_scope(user_id, notebook_id, difficulty)
        params.update(limit=limit, offset=offset)
        rows = (
            (
                await session.execute(
                    text(
                        f"""
                        SELECT
                            q.id,
                            q.question,
                            q.difficulty,
                            CASE WHEN s.source = 'past_exam' THEN 'past_exam_quiz'
                                 ELSE 'material_quiz' END as quiz_type,
                            q.options
                        FROM quizzes q
                        JOIN quiz_sets s ON q.set_id = s.id
                        {where_sql}
                        ORDER BY q.difficulty NULLS LAST, q.id
                        LIMIT :limit OFFSET :offset
                        """
                    ),
                    params,
                )
            )
            .mappings()
            .fetchall()
        )
        return [dict(row) for row in rows]

    async def count_quizzes(
        self,
        session,
        *,
        user_id: str,
        difficulty: str | None,
        notebook_id: uuid.UUID | None,
    ) -> int:
        """``quizzes_page`` 那份筛选下的总数（前端翻页要用，两条语句必须同一份条件）。"""
        where_sql, params = _quiz_scope(user_id, notebook_id, difficulty)
        value = (
            await session.execute(
                text(
                    f"""
                    SELECT COUNT(*) as total
                    FROM quizzes q
                    JOIN quiz_sets s ON q.set_id = s.id
                    {where_sql}
                    """
                ),
                params,
            )
        ).scalar()
        return int(value or 0)

    # ------------------------------------------------------------------
    # 写（事务由调用方掌握）
    # ------------------------------------------------------------------

    async def store_judge_result(
        self,
        session,
        *,
        history_id: uuid.UUID,
        is_correct: bool | None,
        judge_reason: str | None,
        judge_status: str,
        judge_verdict: str | None,
    ) -> bool:
        """回写一次判卷的结论；返回 False 表示这一行已经不是 ``pending``。

        ``WHERE id = :id AND judge_status = 'pending'`` 是**持有条件**（施工单 §2.4
        契约 3/4）：结果与完成标记在同一个事务里写，而这条条件保证「谁先写谁赢」。
        丢了它，一个慢判卷回来会把用户已经看到的结论改成自己的；``rowcount = 0`` 就是
        「别人先写了终态（或用户重答了一次让新行接手）」，调用方据此停手、不覆盖。

        判卷失败时 ``is_correct`` / ``judge_verdict`` 都是 NULL：没有三档里的任何一档，
        读侧据此不给答案。改完之后这个方法的读者要能看出「NULL 是结论的一部分」。
        """
        result = await session.execute(
            text(
                """
                UPDATE user_quiz_history
                   SET is_correct = :is_correct,
                       judge_reason = :reason,
                       judge_status = :status,
                       judge_verdict = :verdict
                 WHERE id = :id
                   AND judge_status = 'pending'
                """
            ),
            {
                "id": dialect.uuid_param(history_id),
                "is_correct": is_correct,
                "reason": judge_reason,
                "status": judge_status,
                "verdict": judge_verdict,
            },
        )
        return (result.rowcount or 0) > 0

    async def claim_for_regrade(
        self, session, *, history_id: uuid.UUID, stale_seconds: int
    ) -> bool:
        """把一行 ``failed`` / ``partial`` / **滞留 pending** 抢成本次重判的
        ``pending``；抢不到返回 False（调用方立即 409、不调模型）。

        三个可写的档位就是「还能再判一次」的全部：``failed`` 是上次没判出来，
        ``partial`` 是没答全（不放行等于用户既看不到参考答案、也没有第二次机会），
        滞留 ``pending`` 是那一轮已经死了——它是这一行**唯一**的恢复入口。``correct`` /
        ``incorrect`` 不放行：已经有确定的结论，重判只会再买一次同样的模型调用。

        **这条 CAS 不是互斥物**：对滞留 pending 它本来是 no-op（行已是 pending、两个
        NULL 本来也是 NULL——改动前后一模一样，``rowcount`` 只因为条件成立才非 0）。
        真正的锁是 ``services/judge_scheduler.py`` 的在途集合。这里写全条件是为了让
        「谁有资格写这一行」仍然能在一条语句里读出来，而不是靠调用方记得先判一遍；
        CAS 只剩「别覆盖别人刚写好的终态」这一层作用。

        ``judge_verdict`` 同时清空：这次重判还没出结论，旧档位留着会让读侧在 ``pending``
        期间依据一个已经作废的判断决定「给不给答案」。

        滞留阈值与 ``latest_judge_state`` 是同一个参数、同一个 DB 时钟，不在 SQL 里另写
        一个「60 秒」。
        """
        result = await session.execute(
            text(
                f"""
                UPDATE user_quiz_history
                   SET judge_status = 'pending',
                       judge_reason = NULL,
                       judge_verdict = NULL
                 WHERE id = :id
                   AND (judge_status = 'failed'
                        OR judge_verdict = 'partial'
                        OR (judge_status = 'pending'
                            AND created_at <= {stale_before_sql()}))
                """
            ),
            {
                "id": dialect.uuid_param(history_id),
                **stale_params(stale_seconds),
            },
        )
        return (result.rowcount or 0) > 0
