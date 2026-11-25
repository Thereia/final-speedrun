"""题目提交与历史查询服务：提交答案、记录历史、计算统计。

## 016 之后的口径

题目只有一张表 `quizzes`，归属套卡 `quiz_sets`；做题历史写 `quiz_id` 与冗余的
`set_id`（按套统计不用 JOIN）。旧的两个 FK 列还在库里（017 才删），新行不写它们。

## 关键设计

1. attempt_number 由后端自动计算（不由前端传入）
2. 统计口径按「每题的最后一次尝试」（DISTINCT ON 挑最新一条，分母是题数；
   total_attempts 仍是记录条数）——见 docs/B-quiz-module-spec.md §5.2
3. 权限检查：/user/quiz-history 只返回当前用户的记录，忽略查询参数中的 user_id
4. `quiz_type` 参数保留作兼容：题型不再由「落在哪张表」决定，而是套卡的 `source`
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

import structlog
from sqlalchemy import text

from exceptions import NotFoundException, ValidationError, PermissionException
from storage.database import get_session
from storage.models import Notebook, Quiz, QuizSet, UserQuizHistory

logger = structlog.get_logger()

# 套卡来源 → 旧响应里的题型名。前端与旧接口都按这两个词渲染，不能改。
_LEGACY_TYPE_BY_SOURCE = {
    "material": "material_quiz",
    "past_exam": "past_exam_quiz",
}


class QuizSubmissionService:
    """题目提交与历史查询的用例编排。"""

    def __init__(self, session_factory=get_session) -> None:
        self._session = session_factory

    async def submit_answer(
        self,
        notebook_id: str,
        quiz_id: str,
        quiz_type: str,  # "material_quiz" or "past_exam_quiz"（兼容参数，不再决定表）
        user_id: str,
        user_answer: str,
        time_spent_seconds: int,
    ) -> dict:
        """提交答案：记录历史、判断对错、自动计算 attempt_number。

        Args:
            notebook_id: 笔记本 ID（题目所属套卡必须挂在这本笔记本上）
            quiz_id: 题目 ID（quizzes.id）
            quiz_type: 兼容参数；题型现在由套卡的 source 决定，这里只做合法性校验
            user_id: 当前用户（来自 JWT）
            user_answer: 用户提交的答案
            time_spent_seconds: 用户花费的秒数

        Returns:
            {
                "is_correct": bool,
                "correct_answer": str,
                "user_answer": str,
                "attempt_number": int,
                "quiz": {
                    "id": str,
                    "type": str,
                    "question": str,
                    "difficulty": str,
                    "options": list or None
                }
            }

        Raises:
            PermissionException: 套卡不属于当前用户
            NotFoundException: 笔记本、套卡或题目不存在
            ValidationError: 参数错误
        """
        if quiz_type not in _LEGACY_TYPE_BY_SOURCE.values():
            raise ValidationError(f"无效的题目类型：{quiz_type}")

        async with self._session() as session:
            quiz = await session.get(Quiz, self._parse_uuid(quiz_id, "题目不存在"))
            if quiz is None:
                raise NotFoundException(f"题目不存在：{quiz_id}")

            quiz_set = await session.get(QuizSet, quiz.set_id)
            if quiz_set is None:
                raise NotFoundException(f"题目不存在：{quiz_id}")

            # 先判归属（403），再判笔记本对不对（404）：与改造前「先查笔记本权限
            # 再看题在不在」的顺序一致，跨账号探测拿到的仍是 403。
            if quiz_set.user_id != user_id:
                raise PermissionException(f"无权访问笔记本 {notebook_id}")
            if str(quiz_set.notebook_id) != str(notebook_id):
                raise NotFoundException(f"题目不存在：{quiz_id}")

            attempt_number = (
                await session.execute(
                    text(
                        """
                        SELECT COALESCE(MAX(attempt_number), 0)
                        FROM user_quiz_history
                        WHERE user_id = :user_id AND quiz_id = :quiz_id
                        """
                    ),
                    {"user_id": user_id, "quiz_id": quiz.id},
                )
            ).scalar() + 1

            # 判断答案对错（简单字符串匹配，可扩展为其他逻辑）
            correct_answer = quiz.correct_answer.strip()
            user_answer_stripped = user_answer.strip()
            is_correct = user_answer_stripped.lower() == correct_answer.lower()

            session.add(
                UserQuizHistory(
                    quiz_id=quiz.id,
                    set_id=quiz_set.id,
                    user_id=user_id,
                    notebook_id=quiz_set.notebook_id,
                    user_answer=user_answer,
                    correct_answer=correct_answer,
                    is_correct=is_correct,
                    time_spent_seconds=time_spent_seconds,
                    attempt_number=attempt_number,
                    created_at=datetime.now(timezone.utc),
                )
            )
            await session.commit()

            logger.info(
                "quiz_answer_submitted",
                user_id=user_id,
                quiz_id=str(quiz.id),
                set_id=str(quiz_set.id),
                attempt_number=attempt_number,
                is_correct=is_correct,
            )

            return {
                "is_correct": is_correct,
                "correct_answer": correct_answer,
                "user_answer": user_answer,
                "attempt_number": attempt_number,
                "quiz": {
                    "id": str(quiz.id),
                    "type": _LEGACY_TYPE_BY_SOURCE.get(quiz_set.source, "material_quiz"),
                    "question": quiz.question,
                    "difficulty": quiz.difficulty,
                    "options": quiz.options,
                },
            }

    async def get_user_quiz_history(
        self,
        user_id: str,
        notebook_id: str | None = None,
        difficulty: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> dict:
        """查询用户的做题历史（带统计）。

        权限：只返回当前用户的记录，忽略查询参数中的 user_id（防止越权）。

        Args:
            user_id: 当前用户（来自 JWT），用于权限检查
            notebook_id: 筛选特定笔记本（可选）
            difficulty: 筛选特定难度（可选）：easy / medium / hard
            limit: 分页大小，默认 20，最大 100
            offset: 分页偏移，默认 0

        Returns:
            {
                "summary": {
                    "total_attempts": int,
                    "unique_quizzes": int,
                    "total_correct": int,
                    "overall_accuracy": float,
                    "by_difficulty": {
                        "easy": {...},
                        "medium": {...},
                        "hard": {...}
                    }
                },
                "history": [
                    {
                        "quiz_id": str,
                        "type": str,
                        "question": str,
                        "difficulty": str,
                        "is_correct": bool,
                        "user_answer": str,
                        "correct_answer": str,
                        "time_spent_seconds": int,
                        "attempt_number": int,
                        "created_at": str,
                        "notebook_id": str
                    }
                ],
                "pagination": {
                    "total": int,
                    "limit": int,
                    "offset": int
                }
            }
        """
        async with self._session() as session:
            limit = min(limit, 100)

            # 统计 / 分页 / 按难度三处必须用同一组筛选条件，否则「按难度筛」时
            # 卡片和列表会对不上；所以筛选片段只拼一次，各处共用同一份 params。
            filter_sql = ""
            params = {"user_id": user_id}
            if notebook_id:
                filter_sql += " AND h.notebook_id = :notebook_id"
                params["notebook_id"] = uuid.UUID(notebook_id)

            if difficulty:
                filter_sql += " AND q.difficulty = :difficulty"
                params["difficulty"] = difficulty

            # 所有查询都从 history 起手 JOIN quizzes / quiz_sets：
            # 题型与题目内容在合表之后只有这一个来源
            base_query = """
                SELECT
                    h.id,
                    h.quiz_id::text as quiz_id,
                    CASE WHEN s.source = 'past_exam' THEN 'past_exam_quiz'
                         ELSE 'material_quiz' END as quiz_type,
                    q.question,
                    q.difficulty,
                    h.is_correct,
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
            """ + filter_sql

            # 1. 总记录数（含重复作答）单独数：它是 total_attempts 与分页 total 的
            #    唯一来源，且不能和「每题最后一次」的聚合混在一条查询里。
            count_query = (
                """
                SELECT COUNT(*) AS total
                FROM user_quiz_history h
                JOIN quizzes q ON h.quiz_id = q.id
                JOIN quiz_sets s ON q.set_id = s.id
                WHERE h.user_id = :user_id
                """
                + filter_sql
            )
            total_attempts = (
                await session.execute(text(count_query), params)
            ).scalar() or 0

            # 2. 总体正确率：规范 §5.2 要求「每题只认最后一次尝试」，所以先
            #    DISTINCT ON 挑出每题最新一条，再对这批题聚合；分母是题数，
            #    不是记录数（同一题做 3 次只算 1 道题）。
            #    ORDER BY 首项必须与 DISTINCT ON 的表达式一致（PG 硬性要求），
            #    created_at 相同时用 attempt_number 兜底，保证取到的是确定的最后一条。
            stats_query = (
                """
                WITH latest_attempts AS (
                    SELECT DISTINCT ON (h.quiz_id)
                        h.quiz_id AS quiz_id,
                        q.difficulty AS difficulty,
                        h.is_correct
                    FROM user_quiz_history h
                    JOIN quizzes q ON h.quiz_id = q.id
                    JOIN quiz_sets s ON q.set_id = s.id
                    WHERE h.user_id = :user_id
                """
                + filter_sql
                + """
                    ORDER BY h.quiz_id, h.created_at DESC, h.attempt_number DESC
                )
                SELECT COUNT(*) AS unique_quizzes,
                       COALESCE(SUM(CASE WHEN is_correct THEN 1 ELSE 0 END), 0) AS total_correct
                FROM latest_attempts
                """
            )
            stats_row = (
                await session.execute(text(stats_query), params)
            ).mappings().first()

            unique_quizzes = stats_row.get("unique_quizzes", 0) or 0
            total_correct = stats_row.get("total_correct", 0) or 0
            overall_accuracy = (
                round(total_correct / unique_quizzes, 3) if unique_quizzes > 0 else 0
            )

            # 3. 按难度汇总：与上面同一口径（rn=1 的那条决定这题对错），
            #    但 total_attempts 仍报该难度下的记录数，前端要显示「4/7 对」。
            difficulty_stats_query = (
                """
                WITH ranked_attempts AS (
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
                + filter_sql
                + """
                )
                SELECT
                    difficulty,
                    COUNT(*) FILTER (WHERE rn = 1) AS unique_quizzes,
                    COUNT(*) FILTER (WHERE rn = 1 AND is_correct) AS correct,
                    COUNT(*) AS total_attempts
                FROM ranked_attempts
                GROUP BY difficulty
                ORDER BY difficulty
                """
            )

            diff_result = await session.execute(text(difficulty_stats_query), params)
            diff_rows = diff_result.mappings().fetchall()

            by_difficulty = {}
            for row in diff_rows:
                diff_key = row.get("difficulty") or "unknown"
                unique = row.get("unique_quizzes") or 0
                correct = row.get("correct") or 0
                by_difficulty[diff_key] = {
                    "total_attempts": row.get("total_attempts") or 0,
                    "unique_quizzes": unique,
                    "correct": correct,
                    # 正确率分母是题数：同一道题反复做只影响记录数，不影响正确率
                    "accuracy": round(correct / unique, 3) if unique > 0 else 0.0,
                }

            # 4. 获取完整历史列表（所有尝试，按时间 DESC）
            base_query += " ORDER BY h.created_at DESC LIMIT :limit OFFSET :offset"
            params["limit"] = limit
            params["offset"] = offset

            result = await session.execute(text(base_query), params)
            rows = result.mappings().fetchall()

            history = [
                {
                    "quiz_id": row["quiz_id"],
                    "type": row["quiz_type"],
                    "question": row["question"],
                    "difficulty": row["difficulty"],
                    "is_correct": row["is_correct"],
                    "user_answer": row["user_answer"],
                    "correct_answer": row["correct_answer"],
                    "time_spent_seconds": row["time_spent_seconds"],
                    "attempt_number": row["attempt_number"],
                    "created_at": row["created_at"].isoformat() if row["created_at"] else None,
                    "notebook_id": str(row["notebook_id"]) if row["notebook_id"] else None,
                }
                for row in rows
            ]

            return {
                "summary": {
                    "total_attempts": total_attempts,
                    "unique_quizzes": unique_quizzes,
                    "total_correct": total_correct,
                    "overall_accuracy": overall_accuracy,
                    "by_difficulty": by_difficulty,
                },
                "history": history,
                # 分页 total 与 total_attempts 同为记录条数（同一份筛选口径），
                # 前端翻页按记录数翻，才和「全部尝试」的列表长度一致。
                "pagination": {"total": total_attempts, "limit": limit, "offset": offset},
            }

    async def get_quizzes_by_difficulty(
        self,
        user_id: str,
        difficulty: str | None = None,
        notebook_id: str | None = None,
        limit: int = 10,
        offset: int = 0,
    ) -> dict:
        """按难度过滤题目（旧接口的形状，数据源已换成 quizzes + quiz_sets）。

        Args:
            user_id: 当前用户（用于权限检查笔记本）
            difficulty: 过滤难度（可选）：easy / medium / hard
            notebook_id: 过滤笔记本（可选）
            limit: 分页大小，默认 10，最大 100
            offset: 分页偏移，默认 0

        Returns:
            {
                "quizzes": [
                    {
                        "id": str,
                        "question": str,
                        "difficulty": str,
                        "quiz_type": str,
                        "options": list or None
                    }
                ],
                "pagination": {
                    "total": int,
                    "limit": int,
                    "offset": int
                }
            }
        """
        async with self._session() as session:
            limit = min(limit, 100)

            # 如果指定了笔记本，检查权限
            if notebook_id:
                notebook = await session.get(
                    Notebook, self._parse_uuid(notebook_id, "笔记本不存在")
                )
                if not notebook or notebook.user_id != user_id:
                    # 用项目统一的 PermissionException：越权时不能 500
                    raise PermissionException(f"无权访问笔记本 {notebook_id}")

            # 两张旧表的 UNION 已经不存在：一张 quizzes 按套卡归属筛选就够
            where_sql = "WHERE s.user_id = :user_id"
            params: dict = {"user_id": user_id}
            if notebook_id:
                where_sql += " AND s.notebook_id = :notebook_id"
                params["notebook_id"] = uuid.UUID(notebook_id)
            if difficulty:
                where_sql += " AND q.difficulty = :difficulty"
                params["difficulty"] = difficulty

            combined_query = f"""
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
                ORDER BY q.difficulty, q.id
                LIMIT :limit OFFSET :offset
            """
            rows = (
                await session.execute(
                    text(combined_query), {**params, "limit": limit, "offset": offset}
                )
            ).mappings().fetchall()

            quizzes = [
                {
                    "id": str(row["id"]),
                    "question": row["question"],
                    "difficulty": row["difficulty"],
                    "quiz_type": row["quiz_type"],
                    "options": row["options"],
                }
                for row in rows
            ]

            # 计算总数（用于分页）
            count_query = f"""
                SELECT COUNT(*) as total
                FROM quizzes q
                JOIN quiz_sets s ON q.set_id = s.id
                {where_sql}
            """
            total = (
                await session.execute(text(count_query), params)
            ).scalar() or 0

            return {
                "quizzes": quizzes,
                "pagination": {"total": total, "limit": limit, "offset": offset},
            }

    @staticmethod
    def _parse_uuid(value: str, message: str) -> uuid.UUID:
        """id 不是合法 UUID 时与「不存在」同义，不能让 500 泄露内部格式。"""
        try:
            return uuid.UUID(str(value))
        except (ValueError, AttributeError, TypeError):
            raise NotFoundException(message)


# 全局单例
quiz_submission_service = QuizSubmissionService()
