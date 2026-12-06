
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from functools import partial

import structlog
from sqlalchemy.exc import IntegrityError

from exceptions import (
    ConflictError,
    NotFoundException,
    ValidationError,
    PermissionException,
)
from modules.quiz import scheduler as judge_scheduler
from modules.chat.answer_text import normalize_answer
from modules.chat.answer_visibility import SINGLE_CHOICE, reveals_answer, reveals_explanation
from modules.quiz.judge import JudgeUnavailable, VERDICT_CORRECT, VERDICT_INCORRECT, VERDICT_PARTIAL, judge_answer, judge_verdict_to_result
from time_text import to_iso
from storage.database import get_session
from storage.models import Notebook, Quiz, QuizSet, UserQuizHistory
from modules.quiz.attempt_repository import QuizAttemptRepository

logger = structlog.get_logger()

_LEGACY_TYPE_BY_SOURCE = {
    "material": "material_quiz",
    "past_exam": "past_exam_quiz",
}


JUDGE_FAILED_REASON = "判卷失败，可点重判"

JUDGE_DONE = judge_scheduler.JUDGE_DONE
JUDGE_PENDING = judge_scheduler.JUDGE_PENDING
JUDGE_FAILED = judge_scheduler.JUDGE_FAILED


def _regradable(judge_status: str, judge_verdict: str | None) -> bool:
    return judge_status == JUDGE_FAILED or judge_verdict == VERDICT_PARTIAL


class QuizSubmissionService:

    def __init__(
        self,
        session_factory=get_session,
        *,
        repository: QuizAttemptRepository | None = None,
    ) -> None:
        self._session = session_factory
        self._repository = repository or QuizAttemptRepository()

    async def submit_answer(
        self,
        notebook_id: str,
        quiz_id: str,
        quiz_type: str,
        user_id: str,
        user_answer: str,
        time_spent_seconds: int,
        option_index: int | None = None,
    ) -> dict:
        if quiz_type not in _LEGACY_TYPE_BY_SOURCE.values():
            raise ValidationError(f"无效的题目类型：{quiz_type}")

        async with self._session() as session:
            quiz = await session.get(Quiz, self._parse_uuid(quiz_id, "题目不存在"))
            if quiz is None:
                raise NotFoundException(f"题目不存在：{quiz_id}")

            quiz_set = await session.get(QuizSet, quiz.set_id)
            if quiz_set is None:
                raise NotFoundException(f"题目不存在：{quiz_id}")

            if quiz_set.user_id != user_id:
                raise PermissionException(f"无权访问笔记本 {notebook_id}")
            if str(quiz_set.notebook_id) != str(notebook_id):
                raise NotFoundException(f"题目不存在：{quiz_id}")

            attempt_number = await self._repository.next_attempt_number(
                session, user_id=user_id, quiz_id=quiz.id
            )

            needs_judge = quiz.quiz_type != SINGLE_CHOICE

            if option_index is not None:
                if quiz.quiz_type != SINGLE_CHOICE:
                    raise ValidationError("只有选择题按选项下标提交")
                pick_options = quiz.options
                if not isinstance(pick_options, list) or not pick_options:
                    raise ValidationError("这道题没有选项，不能按选项下标提交")
                if not 0 <= option_index < len(pick_options):
                    raise ValidationError(f"选项下标越界：{option_index}")
                picked = str(pick_options[option_index])
                logger.info(
                    "quiz_option_index_used",
                    quiz_id=str(quiz.id),
                    option_index=option_index,
                    option_count=len(pick_options),
                    text_matches=str(user_answer).strip() == picked,
                )
                user_answer = picked

            correct_answer = (quiz.correct_answer or "").strip()
            user_answer_stripped = user_answer.strip()
            is_correct = (
                None
                if needs_judge
                else normalize_answer(user_answer_stripped)
                == normalize_answer(correct_answer)
            )
            judge_status = JUDGE_PENDING if needs_judge else JUDGE_DONE
            judge_verdict: str | None = (
                None
                if needs_judge
                else (VERDICT_CORRECT if is_correct else VERDICT_INCORRECT)
            )

            row = UserQuizHistory(
                quiz_id=quiz.id,
                set_id=quiz_set.id,
                user_id=user_id,
                notebook_id=quiz_set.notebook_id,
                user_answer=user_answer,
                correct_answer=correct_answer,
                is_correct=is_correct,
                judge_status=judge_status,
                judge_verdict=judge_verdict,
                time_spent_seconds=time_spent_seconds,
                attempt_number=attempt_number,
                created_at=datetime.now(timezone.utc),
            )
            session.add(row)
            try:
                await session.commit()
            except IntegrityError as exc:
                logger.error(
                    "quiz_attempt_conflict",
                    user_id=user_id,
                    quiz_id=str(quiz.id),
                    attempt_number=attempt_number,
                    error=f"{type(exc).__name__}: {exc}",
                )
                raise

            history_id = row.id
            judge_reason: str | None = None
            quiz_payload = {
                "id": str(quiz.id),
                "type": _LEGACY_TYPE_BY_SOURCE.get(quiz_set.source, "material_quiz"),
                "question": quiz.question,
                "difficulty": quiz.difficulty,
                "options": quiz.options,
                "explanation": (
                    quiz.explanation
                    if reveals_explanation(quiz.quiz_type, answered=True)
                    else None
                ),
            }
            question_text = quiz.question
            actual_quiz_type = quiz.quiz_type

        logger.info(
            "quiz_answer_submitted",
            user_id=user_id,
            quiz_id=quiz_payload["id"],
            attempt_number=attempt_number,
            is_correct=is_correct,
            judge_status=judge_status,
            judge_verdict=judge_verdict,
        )

        if needs_judge:
            judge_scheduler.schedule_judge(
                history_id=history_id,
                run=partial(
                    self._judge_and_store,
                    history_id=history_id,
                    quiz_id=quiz_payload["id"],
                    question=question_text,
                    reference_answer=correct_answer,
                    user_answer=user_answer_stripped,
                    quiz_type=actual_quiz_type,
                ),
            )

        return {
            "is_correct": is_correct,
            "judge_status": judge_status,
            "judge_verdict": judge_verdict,
            "judge_reason": judge_reason,
            "correct_answer": (
                correct_answer
                if reveals_answer(actual_quiz_type, judge_verdict)
                else None
            ),
            "user_answer": user_answer,
            "attempt_number": attempt_number,
            "quiz": quiz_payload,
        }

    async def _judge_and_store(
        self,
        *,
        history_id: uuid.UUID,
        quiz_id: str,
        question: str,
        reference_answer: str,
        user_answer: str,
        quiz_type: str,
    ) -> dict:
        try:
            verdict = await judge_answer(
                question=question,
                reference_answer=reference_answer,
                user_answer=user_answer,
                quiz_type=quiz_type,
            )
            is_correct, reason = judge_verdict_to_result(verdict)
            status = JUDGE_DONE
            judge_verdict: str | None = verdict.verdict
        except JudgeUnavailable as exc:
            is_correct, reason, status = None, JUDGE_FAILED_REASON, JUDGE_FAILED
            judge_verdict = None
            logger.warning(
                "quiz_judge_failed",
                quiz_id=quiz_id,
                history_id=str(history_id),
                quiz_type=quiz_type,
                error=str(exc),
            )
        except Exception as exc:  # noqa: BLE001 —— 代码 bug 不该变成幽灵 pending
            is_correct, reason, status = None, JUDGE_FAILED_REASON, JUDGE_FAILED
            judge_verdict = None
            logger.error(
                "judge_task_crashed",
                stage="judge",
                quiz_id=quiz_id,
                history_id=str(history_id),
                quiz_type=quiz_type,
                error=f"{type(exc).__name__}: {exc}",
            )

        async with self._session() as session:
            stored = await self._repository.store_judge_result(
                session,
                history_id=history_id,
                is_correct=is_correct,
                judge_reason=reason,
                judge_status=status,
                judge_verdict=judge_verdict,
            )
            await session.commit()

        if not stored:
            logger.warning(
                "quiz_judge_write_skipped",
                quiz_id=quiz_id,
                history_id=str(history_id),
                quiz_type=quiz_type,
                judge_status=status,
            )
            return {
                "is_correct": is_correct,
                "judge_status": status,
                "judge_verdict": judge_verdict,
                "judge_reason": reason,
            }

        logger.info(
            "quiz_judged",
            quiz_id=quiz_id,
            history_id=str(history_id),
            quiz_type=quiz_type,
            judge_status=status,
            judge_verdict=judge_verdict,
            is_correct=is_correct,
        )
        return {
            "is_correct": is_correct,
            "judge_status": status,
            "judge_verdict": judge_verdict,
            "judge_reason": reason,
        }

    async def regrade(self, set_id: str, quiz_id: str, user_id: str) -> dict:
        parsed_quiz_id = self._parse_uuid(quiz_id, "题目不存在")

        async with self._session() as session:
            quiz = await session.get(Quiz, parsed_quiz_id)
            if quiz is None or str(quiz.set_id) != str(set_id):
                raise NotFoundException(f"题目不存在：{quiz_id}")
            quiz_set = await session.get(QuizSet, quiz.set_id)
            if quiz_set is None or str(quiz_set.id) != str(set_id):
                raise NotFoundException(f"题目不存在：{quiz_id}")
            if quiz_set.user_id != user_id:
                raise PermissionException(f"无权访问试题集 {set_id}")
            if quiz.quiz_type == SINGLE_CHOICE:
                raise ConflictError("选择题有标准答案，是当场判的，不需要重判")

            latest = await self._repository.latest_judge_state(
                session,
                user_id=user_id,
                quiz_id=quiz.id,
                stale_seconds=judge_scheduler.JUDGE_STALE_SECONDS,
            )
            if latest is None:
                raise NotFoundException("这道题还没有作答记录，没有可重判的判卷")

            if latest["judge_status"] == JUDGE_PENDING and not latest["stale"]:
                raise ConflictError("这道题正在判卷，稍等一下再试")
            if latest["judge_status"] == JUDGE_DONE and not _regradable(
                latest["judge_status"], latest["judge_verdict"]
            ):
                raise ConflictError("这道题已经判完了，不能重判")

            history_id = latest["id"]
            question_text = quiz.question
            reference_answer = (quiz.correct_answer or "").strip()
            actual_quiz_type = quiz.quiz_type

            user_answer = await self._repository.attempt_answer(
                session, history_id=history_id
            )

        if not judge_scheduler.try_claim(history_id):
            raise ConflictError("这道题正在判卷，稍等一下再试")
        try:
            if not await self._claim_for_regrade(history_id):
                raise ConflictError("这道题的状态刚变了（已判完或正在判卷），不能重判")

            judged = await self._judge_and_store(
                history_id=history_id,
                quiz_id=str(quiz.id),
                question=question_text,
                reference_answer=reference_answer,
                user_answer=user_answer,
                quiz_type=actual_quiz_type,
            )
        finally:
            judge_scheduler.release(history_id)

        return {
            **judged,
            "correct_answer": (
                reference_answer
                if reveals_answer(actual_quiz_type, judged["judge_verdict"])
                else None
            ),
        }

    async def _claim_for_regrade(self, history_id: uuid.UUID) -> bool:
        async with self._session() as session:
            claimed = await self._repository.claim_for_regrade(
                session,
                history_id=history_id,
                stale_seconds=judge_scheduler.JUDGE_STALE_SECONDS,
            )
            await session.commit()
            return claimed

    async def get_user_quiz_history(
        self,
        user_id: str,
        notebook_id: str | None = None,
        difficulty: str | None = None,
        limit: int = 20,
        offset: int = 0,
    ) -> dict:
        async with self._session() as session:
            limit = min(limit, 100)

            notebook_uuid = uuid.UUID(notebook_id) if notebook_id else None

            summary_rows = await self._repository.history_stats(
                session,
                user_id=user_id,
                notebook_id=notebook_uuid,
                difficulty=difficulty,
            )

            overall = next(row for row in summary_rows if row["is_total"])
            total_attempts = overall["total_attempts"] or 0
            unique_quizzes = overall["unique_quizzes"] or 0
            total_correct = overall["correct"] or 0
            overall_accuracy = (
                round(total_correct / unique_quizzes, 3) if unique_quizzes > 0 else 0
            )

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
                    "accuracy": round(correct / unique, 3) if unique > 0 else 0.0,
                }

            unjudged_quizzes = await self._repository.unjudged_count(
                session,
                user_id=user_id,
                notebook_id=notebook_uuid,
                difficulty=difficulty,
            )

            rows = await self._repository.history_page(
                session,
                user_id=user_id,
                notebook_id=notebook_uuid,
                difficulty=difficulty,
                limit=limit,
                offset=offset,
            )

            history = [
                {
                    "quiz_id": row["quiz_id"],
                    "type": row["quiz_type"],
                    "question": row["question"],
                    "difficulty": row["difficulty"],
                    "is_correct": row["is_correct"],
                    "judge_verdict": row["judge_verdict"],
                    "user_answer": row["user_answer"],
                    "correct_answer": (
                        row["correct_answer"]
                        if reveals_answer(row["quiz_kind"], row["judge_verdict"])
                        else None
                    ),
                    "time_spent_seconds": row["time_spent_seconds"],
                    "attempt_number": row["attempt_number"],
                    "created_at": to_iso(row["created_at"]),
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
                    "unjudged_quizzes": unjudged_quizzes,
                    "by_difficulty": by_difficulty,
                },
                "history": history,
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
        async with self._session() as session:
            limit = min(limit, 100)

            if notebook_id:
                notebook = await session.get(
                    Notebook, self._parse_uuid(notebook_id, "笔记本不存在")
                )
                if not notebook or notebook.user_id != user_id:
                    raise PermissionException(f"无权访问笔记本 {notebook_id}")

            notebook_uuid = uuid.UUID(notebook_id) if notebook_id else None
            rows = await self._repository.quizzes_page(
                session,
                user_id=user_id,
                difficulty=difficulty,
                notebook_id=notebook_uuid,
                limit=limit,
                offset=offset,
            )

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

            total = await self._repository.count_quizzes(
                session,
                user_id=user_id,
                difficulty=difficulty,
                notebook_id=notebook_uuid,
            )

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


quiz_submission_service = QuizSubmissionService()
