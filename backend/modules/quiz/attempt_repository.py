
from __future__ import annotations

import uuid

from sqlalchemy import text

from storage import dialect
from storage.queries import stale_before_sql, stale_params



def _history_scope(
    user_id: str, notebook_id: uuid.UUID | None, difficulty: str | None
) -> tuple[str, dict]:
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


    async def next_attempt_number(
        self, session, *, user_id: str, quiz_id: uuid.UUID
    ) -> int:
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
