"""题目提交与历史查询服务：提交答案、记录历史、计算统计。

关键设计：
1. attempt_number 由后端自动计算（不由前端传入）
2. 统计口径按「每题的最后一次尝试」（DISTINCT ON 挑最新一条，分母是题数；
   total_attempts 仍是记录条数）——见 docs/B-quiz-module-spec.md §5.2
3. 权限检查：/user/quiz-history 只返回当前用户的记录，忽略查询参数中的 user_id
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from sqlalchemy import text, func
from sqlalchemy.orm import Session

import structlog

from exceptions import NotFoundException, ValidationError, PermissionException
from storage.database import get_session
from storage.models import (
    MaterialQuiz,
    PastExamQuiz,
    UserQuizHistory,
    Notebook,
)

logger = structlog.get_logger()


class QuizSubmissionService:
    """题目提交与历史查询的用例编排。"""

    def __init__(self, session_factory=get_session) -> None:
        self._session = session_factory

    async def submit_answer(
        self,
        notebook_id: str,
        quiz_id: str,
        quiz_type: str,  # "material_quiz" or "past_exam_quiz"
        user_id: str,
        user_answer: str,
        time_spent_seconds: int,
    ) -> dict:
        """提交答案：记录历史、判断对错、自动计算 attempt_number。

        Args:
            notebook_id: 笔记本 ID
            quiz_id: 题目 ID
            quiz_type: "material_quiz" 或 "past_exam_quiz"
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
            NotFoundException: 笔记本、题目不存在或权限不足
            ValidationError: 参数错误
        """
        async with self._session() as session:
            # 1. 检查笔记本访问权限
            notebook = await session.get(Notebook, uuid.UUID(notebook_id))
            if not notebook or notebook.user_id != user_id:
                raise PermissionException(f"无权访问笔记本 {notebook_id}")

            # 2. 获取题目
            if quiz_type == "material_quiz":
                quiz = await session.get(MaterialQuiz, uuid.UUID(quiz_id))
                is_exam = False
            elif quiz_type == "past_exam_quiz":
                quiz = await session.get(PastExamQuiz, uuid.UUID(quiz_id))
                is_exam = True
            else:
                raise ValidationError(f"无效的题目类型：{quiz_type}")

            if not quiz:
                raise NotFoundException(f"题目不存在：{quiz_id}")

            # 3. 计算 attempt_number（查询该用户该题之前做过几次）
            if is_exam:
                max_attempt = (
                    await session.execute(
                        text(
                            """
                            SELECT COALESCE(MAX(attempt_number), 0)
                            FROM user_quiz_history
                            WHERE user_id = :user_id AND past_exam_quiz_id = :quiz_id
                            """
                        ),
                        {"user_id": user_id, "quiz_id": quiz_id},
                    )
                ).scalar()
            else:
                max_attempt = (
                    await session.execute(
                        text(
                            """
                            SELECT COALESCE(MAX(attempt_number), 0)
                            FROM user_quiz_history
                            WHERE user_id = :user_id AND material_quiz_id = :quiz_id
                            """
                        ),
                        {"user_id": user_id, "quiz_id": quiz_id},
                    )
                ).scalar()

            attempt_number = max_attempt + 1

            # 4. 判断答案对错（简单字符串匹配，可扩展为其他逻辑）
            correct_answer = quiz.correct_answer.strip()
            user_answer_stripped = user_answer.strip()
            is_correct = user_answer_stripped.lower() == correct_answer.lower()

            # 5. 插入历史记录
            history = UserQuizHistory(
                material_quiz_id=uuid.UUID(quiz_id) if not is_exam else None,
                past_exam_quiz_id=uuid.UUID(quiz_id) if is_exam else None,
                user_id=user_id,
                notebook_id=uuid.UUID(notebook_id),
                user_answer=user_answer,
                correct_answer=correct_answer,
                is_correct=is_correct,
                time_spent_seconds=time_spent_seconds,
                attempt_number=attempt_number,
                created_at=datetime.now(timezone.utc),
            )
            session.add(history)
            await session.commit()

            logger.info(
                "quiz_answer_submitted",
                user_id=user_id,
                quiz_id=quiz_id,
                quiz_type=quiz_type,
                attempt_number=attempt_number,
                is_correct=is_correct,
            )

            return {
                "is_correct": is_correct,
                "correct_answer": correct_answer,
                "user_answer": user_answer,
                "attempt_number": attempt_number,
                "quiz": {
                    "id": quiz_id,
                    "type": quiz_type,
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
                filter_sql += " AND COALESCE(m.difficulty, p.difficulty) = :difficulty"
                params["difficulty"] = difficulty

            # 构建基础查询：所有历史记录（所有尝试）
            base_query = """
                SELECT 
                    h.id,
                    COALESCE(h.material_quiz_id::text, h.past_exam_quiz_id::text) as quiz_id,
                    CASE WHEN h.material_quiz_id IS NOT NULL THEN 'material_quiz'
                         ELSE 'past_exam_quiz' END as quiz_type,
                    COALESCE(m.question, p.question) as question,
                    COALESCE(m.difficulty, p.difficulty) as difficulty,
                    h.is_correct,
                    h.user_answer,
                    h.correct_answer,
                    h.time_spent_seconds,
                    h.attempt_number,
                    h.created_at,
                    h.notebook_id
                FROM user_quiz_history h
                LEFT JOIN material_quiz m ON h.material_quiz_id = m.id
                LEFT JOIN past_exam_quiz p ON h.past_exam_quiz_id = p.id
                WHERE h.user_id = :user_id
            """ + filter_sql

            # 1. 总记录数（含重复作答）单独数：它是 total_attempts 与分页 total 的
            #    唯一来源，且不能和「每题最后一次」的聚合混在一条查询里。
            count_query = (
                """
                SELECT COUNT(*) AS total
                FROM user_quiz_history h
                LEFT JOIN material_quiz m ON h.material_quiz_id = m.id
                LEFT JOIN past_exam_quiz p ON h.past_exam_quiz_id = p.id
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
                    SELECT DISTINCT ON (COALESCE(h.material_quiz_id, h.past_exam_quiz_id))
                        COALESCE(h.material_quiz_id, h.past_exam_quiz_id) AS quiz_id,
                        COALESCE(m.difficulty, p.difficulty) AS difficulty,
                        h.is_correct
                    FROM user_quiz_history h
                    LEFT JOIN material_quiz m ON h.material_quiz_id = m.id
                    LEFT JOIN past_exam_quiz p ON h.past_exam_quiz_id = p.id
                    WHERE h.user_id = :user_id
                """
                + filter_sql
                + """
                    ORDER BY COALESCE(h.material_quiz_id, h.past_exam_quiz_id),
                             h.created_at DESC, h.attempt_number DESC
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
                        COALESCE(m.difficulty, p.difficulty) AS difficulty,
                        h.is_correct,
                        ROW_NUMBER() OVER (
                            PARTITION BY COALESCE(h.material_quiz_id, h.past_exam_quiz_id)
                            ORDER BY h.created_at DESC, h.attempt_number DESC
                        ) AS rn
                    FROM user_quiz_history h
                    LEFT JOIN material_quiz m ON h.material_quiz_id = m.id
                    LEFT JOIN past_exam_quiz p ON h.past_exam_quiz_id = p.id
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
                    "accuracy": round(correct / unique, 3) if unique > 0 else 0,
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
        """按难度过滤题目。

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
                notebook = await session.get(Notebook, uuid.UUID(notebook_id))
                if not notebook or notebook.user_id != user_id:
                    # 用项目统一的 PermissionException：之前这里写成不存在的
                    # PermissionDenied，越权时抛的是 NameError → 500
                    raise PermissionException(f"无权访问笔记本 {notebook_id}")

            # 材料题
            material_query = """
                SELECT 
                    id,
                    question,
                    difficulty,
                    'material_quiz' as quiz_type,
                    options
                FROM material_quiz
            """
            material_params = {}

            if notebook_id:
                material_query += " WHERE notebook_id = :notebook_id"
                material_params["notebook_id"] = uuid.UUID(notebook_id)

            if difficulty:
                if "WHERE" in material_query:
                    material_query += " AND difficulty = :difficulty"
                else:
                    material_query += " WHERE difficulty = :difficulty"
                material_params["difficulty"] = difficulty

            # 试卷题
            exam_query = """
                SELECT 
                    id,
                    question,
                    difficulty,
                    'past_exam_quiz' as quiz_type,
                    options
                FROM past_exam_quiz
            """
            exam_params = {}

            if notebook_id:
                exam_query += " WHERE notebook_id = :notebook_id"
                exam_params["notebook_id"] = uuid.UUID(notebook_id)

            if difficulty:
                if "WHERE" in exam_query:
                    exam_query += " AND difficulty = :difficulty"
                else:
                    exam_query += " WHERE difficulty = :difficulty"
                exam_params["difficulty"] = difficulty

            # 合并两个查询（UNION ALL）
            combined_query = f"""
                ({material_query})
                UNION ALL
                ({exam_query})
                ORDER BY difficulty, id
                LIMIT :limit OFFSET :offset
            """

            # 合并参数
            combined_params = {**material_params, **exam_params}
            combined_params["limit"] = limit
            combined_params["offset"] = offset

            result = await session.execute(text(combined_query), combined_params)
            rows = result.mappings().fetchall()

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
                SELECT COUNT(*) as total FROM (
                    ({material_query})
                    UNION ALL
                    ({exam_query})
                ) as combined
            """

            count_result = await session.execute(text(count_query), combined_params)
            total = count_result.scalar() or 0

            return {
                "quizzes": quizzes,
                "pagination": {"total": total, "limit": limit, "offset": offset},
            }


# 全局单例
quiz_submission_service = QuizSubmissionService()
