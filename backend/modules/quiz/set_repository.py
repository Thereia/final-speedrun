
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
    data = dict(row)
    if "id" in data:
        data["id"] = dialect.uuid_text(data["id"])
    return data


def _uuids(values: Sequence[str]) -> list[uuid.UUID]:
    return [v if isinstance(v, uuid.UUID) else uuid.UUID(str(v)) for v in values]


def _json(value) -> str | None:
    if value is None:
        return None
    return json.dumps(value, ensure_ascii=False)


SQL_NOW = object()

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


    async def counts(self, session, set_ids: Sequence) -> dict:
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
                    "correct_answer": row["correct_answer"],
                    "is_correct": row["is_correct"],
                    "judge_status": row["judge_status"],
                    "judge_verdict": row["judge_verdict"],
                    "judge_reason": row["judge_reason"],
                    "attempt_number": row["attempt_number"],
                    "created_at": row["created_at"].isoformat(),
                    "stale": bool(row["stale"]),
                },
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

