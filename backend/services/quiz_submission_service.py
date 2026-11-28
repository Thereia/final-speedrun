"""题目提交与历史查询服务：提交答案、记录历史、计算统计。

## 016 之后的口径

题目只有一张表 `quizzes`，归属套卡 `quiz_sets`；做题历史写 `quiz_id` 与冗余的
`set_id`（按套统计不用 JOIN）。旧的两个 FK 列还在库里（017 才删），新行不写它们。

## 关键设计

1. attempt_number 由后端自动计算（不由前端传入）
2. 统计口径按「每题的最后一次尝试」（按 quiz_id 取 rn=1 的那条，分母是题数；
   total_attempts 仍是记录条数）。整体与按难度是同一条 SQL 的两个分组级，
   口径只写一处，就是下面那条 SQL（B 阶段的题目集规格已随 016 迁移一并废弃，
   指针不再保留；要改口径只改这一处）
3. 权限检查：/user/quiz-history 只返回当前用户的记录，忽略查询参数中的 user_id
4. `quiz_type` 参数保留作兼容：题型不再由「落在哪张表」决定，而是套卡的 `source`
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

import structlog
from sqlalchemy import text

from exceptions import NotFoundException, ValidationError, PermissionException
from services.answer_text import normalize_answer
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
                    "options": list or None,
                    "explanation": str or None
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

            # 判断答案对错：两侧走同一个归一化（剥选项前缀 / 全角转半角 / 去空白标点 /
            # casefold）。改成文本全等时，prompt 示例教的 `options: ["A) …"]` +
            # 裸 correct_answer 会让「选中正确选项」被判错——那是现在就能踩到的 bug。
            # correct_answer 024 起可空（简答题可能没有标准答案串）：读侧兜空串，
            # 不让 None.strip() 把整条提交打成 500。
            correct_answer = (quiz.correct_answer or "").strip()
            user_answer_stripped = user_answer.strip()
            is_correct = normalize_answer(user_answer_stripped) == normalize_answer(
                correct_answer
            )

            session.add(
                UserQuizHistory(
                    quiz_id=quiz.id,
                    set_id=quiz_set.id,
                    user_id=user_id,
                    notebook_id=quiz_set.notebook_id,
                    user_answer=user_answer,
                    correct_answer=correct_answer,
                    is_correct=is_correct,
                    # 选择/填空是当场判的：这一行从来不会停留在未判态。Q4 的简答提交
                    # 会显式写 'pending'，判完再回填 is_correct / judge_reason。
                    judge_status="done",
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
                    # 提交响应直接带解析：答完才给不泄题，而错题讲解是学习产品最直接的
                    # 那点价值
                    "explanation": quiz.explanation,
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
        口径：统计与列表都只认 `judge_status = 'done'` 的行；异步判卷的 `pending` /
        `failed` 行没有对错，算进去会把正确率算低（用户明明做了，分母涨、分子不动）。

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

            # 统计（含按难度）和列表必须用同一组筛选条件，否则「按难度筛」时
            # 卡片和列表会对不上；所以筛选片段只拼一次，两处共用同一份 params。
            #
            # 「已判」口径（024）拼进同一片段：`pending` / `failed` 的行既不是正确率的
            # 分子也不是分母——一次作答在判出结果之前没有「做对没做对」这件事。列表与
            # 分页 total 也走这一份，否则 total_attempts 会比列表长，前端按它翻页会翻空。
            filter_sql = " AND h.judge_status = 'done'"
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

            # 1. 统计只发这一条 SQL：「整体」和「按难度」是同一次聚合的两个分组级，
            #    「每题只认最后一次」（rn = 1）的口径在窗口函数里只写一次。
            #    GROUPING SETS 的 () 出整体那行（空输入也出一行，COUNT 全 0），
            #    (difficulty) 出每个难度一行；GROUPING(difficulty) 用来区分整体
            #    那行——难度本身可能为 NULL，不能靠「difficulty 是 NULL」判断。
            #    COUNT(*) 是记录条数（total_attempts，也是分页 total），
            #    rn = 1 的那些才是题的条数（unique_quizzes，同一题做 3 次只算 1 道）。
            #    ORDER BY 里 created_at 相同时用 attempt_number 兜底，保证取到的
            #    是确定的最后一条。
            stats_query = (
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
                + filter_sql
                + """
                )
                SELECT
                    CASE WHEN GROUPING(difficulty) = 1 THEN NULL ELSE difficulty END AS difficulty,
                    GROUPING(difficulty) AS is_total,
                    COUNT(*) FILTER (WHERE rn = 1) AS unique_quizzes,
                    COUNT(*) FILTER (WHERE rn = 1 AND is_correct) AS correct,
                    COUNT(*) AS total_attempts
                FROM ranked
                GROUP BY GROUPING SETS ((), (difficulty))
                ORDER BY is_total DESC, difficulty
                """
            )
            summary_rows = (
                await session.execute(text(stats_query), params)
            ).mappings().fetchall()

            # 2. 整体那行：分母是题数，不是记录数
            overall = next(row for row in summary_rows if row["is_total"])
            total_attempts = overall["total_attempts"] or 0
            unique_quizzes = overall["unique_quizzes"] or 0
            total_correct = overall["correct"] or 0
            overall_accuracy = (
                round(total_correct / unique_quizzes, 3) if unique_quizzes > 0 else 0
            )

            # 3. 其余行是按难度，与整体同一批数据；total_attempts 报该难度下的
            #    记录数，前端要显示「4/7 对」。
            by_difficulty = {}
            for row in summary_rows:
                if row["is_total"]:
                    continue
                unique = row["unique_quizzes"] or 0
                correct = row["correct"] or 0
                by_difficulty[row["difficulty"] or "unknown"] = {
                    "total_attempts": row["total_attempts"] or 0,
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
                    # 简答题可以没有标准答案串（024 放松了 NOT NULL）：回显空串而不是
                    # null，响应模型里这一项是 str，null 会让整个历史接口 500
                    "correct_answer": row["correct_answer"] or "",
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
