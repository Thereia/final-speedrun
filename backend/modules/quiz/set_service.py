
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Literal, Sequence

import structlog
from sqlalchemy import select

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
from modules.chat.answer_visibility import reveals_answer, reveals_explanation
from modules.exam.reference import reference_questions
from modules.quiz.scheduler import JUDGE_DONE, JUDGE_PENDING, JUDGE_STALE_SECONDS
from storage.database import get_session
from storage.models import Notebook, Quiz, QuizSet
from modules.quiz.set_repository import SQL_NOW, QuizSetRepository

logger = structlog.get_logger()


class LeaseLost(RuntimeError):
    pass


MAX_REQUESTED_COUNT = 50

_FILLABLE_STATUSES = (QUIZ_SET_PARTIAL, QUIZ_SET_FAILED, QUIZ_SET_INTERRUPTED)

QUIZ_TYPES = ("single_choice", "fill_blank", "short_answer")

DEFAULT_QUIZ_TYPES = ["single_choice", "fill_blank"]


def normalize_quiz_types(values: Sequence[str] | None) -> list[str]:
    if values is None:
        return list(DEFAULT_QUIZ_TYPES)
    picked = set(values)
    if not picked:
        raise BadRequestError("至少选一种题型")
    ordered = [quiz_type for quiz_type in QUIZ_TYPES if quiz_type in picked]
    if not ordered:
        raise BadRequestError("至少选一种题型")
    return ordered

SOURCE_LABELS = {"material": "课件自测", "past_exam": "试卷自测"}

SOURCE_NOT_ALLOWED = "试卷已并入题库，不再单独出题；试卷的题可在知识点里作为参考题查看"


def ensure_source_allowed(source: str) -> None:
    if source not in SOURCE_LABELS:
        raise BadRequestError(f"无效的来源：{source}")
    if source != "material":
        raise BadRequestError(SOURCE_NOT_ALLOWED)

class QuizSetService:

    def __init__(
        self,
        session_factory=get_session,
        *,
        repository: QuizSetRepository | None = None,
    ) -> None:
        self._session = session_factory
        self._repository = repository or QuizSetRepository()


    async def transition(
        self,
        set_id: str,
        allowed_from: Sequence[str],
        to: str,
        *,
        lease_token: int | None = None,
        **fields,
    ) -> bool:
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

        async with self._session() as session:
            changed = await self._repository.update(
                session,
                self._parse_uuid(set_id, "试题集不存在"),
                fields,
                status=to,
                allowed_from=from_states,
                lease_token=lease_token,
            )
            await session.commit()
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
        async with self._session() as session:
            changed = await self._repository.update(
                session,
                self._parse_uuid(set_id, "试题集不存在"),
                fields,
                lease_token=lease_token,
            )
            await session.commit()
        if lease_token is not None and changed == 0:
            raise LeaseLost(f"租约已失效：{set_id}（令牌 {lease_token}）")
        return changed

    async def snapshot(self, set_id: str) -> dict:
        async with self._session() as session:
            row = await session.get(QuizSet, self._parse_uuid(set_id, "试题集不存在"))
            if row is None:
                raise NotFoundException("试题集不存在")
            counts = await self._repository.counts(session, [row.id])
            return {
                **_summary(row, counts.get(row.id, 0)),
                "user_id": row.user_id,
                "source_file_ids": row.source_file_ids,
                "topic": row.topic,
                "quiz_types": list(row.quiz_types or DEFAULT_QUIZ_TYPES),
            }

    async def free_slots(self, set_id: str) -> list[int]:
        async with self._session() as session:
            return await self._repository.free_slots(
                session, self._parse_uuid(set_id, "试题集不存在")
            )


    async def claim(
        self,
        set_id: str,
        *,
        owner: str,
        lease_seconds: int,
        auto_retry_limit: int,
        claimable: Sequence[str] = QUIZ_SET_CLAIMABLE,
    ) -> dict | None:
        async with self._session() as session:
            rows = await self._repository.claim(
                session,
                set_id=self._parse_uuid(set_id, "试题集不存在"),
                owner=owner,
                lease_seconds=lease_seconds,
                auto_retry_limit=auto_retry_limit,
                claimable=claimable,
            )
            await session.commit()
        return _claim_row(rows[0]) if rows else None

    async def claim_next(
        self,
        *,
        owner: str,
        lease_seconds: int,
        auto_retry_limit: int,
        claimable: Sequence[str] = QUIZ_SET_DISPATCHABLE,
    ) -> dict | None:
        async with self._session() as session:
            rows = await self._repository.claim_next(
                session,
                owner=owner,
                lease_seconds=lease_seconds,
                auto_retry_limit=auto_retry_limit,
                claimable=claimable,
            )
            await session.commit()
        return _claim_row(rows[0]) if rows else None

    async def running_count(self, owner: str) -> int:
        async with self._session() as session:
            return await self._repository.running_count(session, owner)

    async def renew_leases(
        self, *, owner: str, set_ids: Sequence[str], lease_seconds: int
    ) -> list[str]:
        async with self._session() as session:
            renewed = await self._repository.renew_leases(
                session,
                owner=owner,
                set_ids=set_ids,
                lease_seconds=lease_seconds,
            )
            await session.commit()
        return renewed

    async def lease_states(self, set_ids: Sequence[str]) -> dict[str, str]:
        if not set_ids:
            return {}
        async with self._session() as session:
            return await self._repository.lease_states(session, set_ids)

    async def reclaim_expired(
        self, *, lease_seconds: int, limit: int
    ) -> list[dict]:
        async with self._session() as session:
            rows = await self._repository.reclaim_expired(
                session, lease_seconds=lease_seconds, limit=limit
            )
            await session.commit()
        return rows

    async def finish_satisfied(self) -> list[dict]:
        async with self._session() as session:
            rows = await self._repository.finish_satisfied(session)
            await session.commit()
        return rows

    async def expire_leases(self, owner: str) -> int:
        async with self._session() as session:
            expired = await self._repository.expire_leases(session, owner)
            await session.commit()
        return expired

    async def mark_manual_retry(
        self, set_id: str, *, fillable: Sequence[str], session=None
    ) -> int:
        sid = self._parse_uuid(set_id, "试题集不存在")
        if session is not None:
            return await self._repository.mark_manual_retry(
                session, sid, fillable=fillable
            )
        async with self._session() as own_session:
            changed = await self._repository.mark_manual_retry(
                own_session, sid, fillable=fillable
            )
            await own_session.commit()
            return changed

    async def finish(
        self,
        set_id: str,
        *,
        lease_token: int,
        error_message: str | None = None,
    ) -> bool:
        sid = self._parse_uuid(set_id, "试题集不存在")
        async with self._session() as session:
            row = await self._repository.progress(session, sid)
            if row is None:
                return False
            generated = int(row["generated"])
            requested = int(row["requested_count"])
            changed = await self._repository.update(
                session,
                sid,
                {
                    "generated_count": generated,
                    "error_message": error_message,
                    "completed_at": SQL_NOW,
                },
                status=quiz_set_terminal_status(generated, requested),
                allowed_from=(QUIZ_SET_RUNNING,),
                lease_token=lease_token,
            )
            await session.commit()
        return bool(changed)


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
        if not isinstance(requested_count, int) or not (
            1 <= requested_count <= MAX_REQUESTED_COUNT
        ):
            raise BadRequestError(
                f"requested_count 需在 1–{MAX_REQUESTED_COUNT} 之间"
            )
        ensure_source_allowed(source)
        allowed_types = normalize_quiz_types(quiz_types)
        cleaned_topic = (topic or "").strip()
        if len(cleaned_topic) > 200:
            raise BadRequestError("方向不能超过 200 字")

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

            counts = await self._repository.counts(session, [row.id for row in rows])

        return [
            {**_summary(row, counts.get(row.id, 0))}
            for row in rows
        ]

    async def detail(self, set_id: str, user_id: str) -> dict:
        async with self._session() as session:
            row = await self._load(session, set_id, user_id)

            quizzes = (
                await session.execute(
                    select(Quiz)
                    .where(Quiz.set_id == row.id)
                    .order_by(Quiz.created_at, Quiz.id)
                )
            ).scalars().all()

            attempts = await self._repository.latest_attempts(
                session,
                set_id=row.id,
                user_id=user_id,
                stale_seconds=JUDGE_STALE_SECONDS,
            )
            point_rows = await self._repository.knowledge_points(session, set_id=row.id)
            points = await _knowledge_points(session, point_rows, row.notebook_id)

        data = _summary(row, len(quizzes))
        data["quizzes"] = [
            _quiz_item(quiz, (attempts.get(str(quiz.id)) or {}).get("attempt"))
            for quiz in quizzes
        ]
        data["stats"] = _set_stats(data["quizzes"], attempts=attempts)
        data["knowledge_points"] = points
        return data

    async def rename(self, set_id: str, user_id: str, title: str) -> dict:
        cleaned = (title or "").strip()
        if not cleaned:
            raise BadRequestError("标题不能为空")
        if len(cleaned) > 200:
            raise BadRequestError("标题不能超过 200 字")

        async with self._session() as session:
            row = await self._load(session, set_id, user_id)
            await self._repository.update(session, row.id, {"title": cleaned})
            await session.commit()
            await session.refresh(row)
            generated = (
                await self._repository.counts(session, [row.id])
            ).get(row.id, 0)

        return _summary(row, generated)

    async def fill_failures(self, set_id: str, user_id: str) -> dict:
        async with self._session() as session:
            row = await self._load(session, set_id, user_id)

            if row.source != "material":
                raise BadRequestError(
                    "这套是旧版试卷卡，不能再补题；可以重练或新建"
                )

            if row.status == QUIZ_SET_RUNNING:
                counts = await self._repository.counts(session, [row.id])
                return _summary(row, counts.get(row.id, 0))

            if row.status not in _FILLABLE_STATUSES:
                raise BadRequestError(f"当前状态（{row.status}）不能补全失败的题")

            await self.mark_manual_retry(
                set_id, fillable=_FILLABLE_STATUSES, session=session
            )
            await session.commit()
            await session.refresh(row)
            generated = (
                await self._repository.counts(session, [row.id])
            ).get(row.id, 0)

        return _summary(row, generated)

    async def duplicate(self, set_id: str, user_id: str) -> dict:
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
            await session.flush()

            for quiz in quizzes:
                session.add(
                    Quiz(
                        id=uuid.uuid4(),
                        set_id=new_id,
                        slot=quiz.slot,
                        question=quiz.question,
                        correct_answer=quiz.correct_answer,
                        quiz_type=quiz.quiz_type,
                        options=quiz.options,
                        difficulty=quiz.difficulty,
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
        async with self._session() as session:
            row = await self._load(session, set_id, user_id)
            await session.delete(row)
            await session.commit()

        logger.info("quiz_set_deleted", set_id=str(set_id))


    async def _load(self, session, set_id: str, user_id: str) -> QuizSet:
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
    return {
        "id": str(row["id"]),
        "lease_token": row["lease_token"],
    }


def _default_title(source: str, now: datetime) -> str:
    local = now.astimezone()
    return f"{SOURCE_LABELS.get(source, '自测')} · {local:%m-%d %H:%M}"


def _cloned_title(title: str) -> str:
    suffix = "（重练）"
    return title[: 200 - len(suffix)] + suffix


def _summary(row: QuizSet, generated: int) -> dict:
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
        "source_file_ids": list(row.source_file_ids or []),
    }


def _quiz_item(quiz: Quiz, latest_attempt: dict | None = None) -> dict:
    if latest_attempt is not None and not reveals_answer(
        quiz.quiz_type, latest_attempt.get("judge_verdict")
    ):
        latest_attempt = {**latest_attempt, "correct_answer": None}
    return {
        "id": str(quiz.id),
        "question": quiz.question,
        "difficulty": quiz.difficulty,
        "quiz_type": quiz.quiz_type,
        "options": quiz.options,
        "slot": quiz.slot,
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


async def _knowledge_points(session, rows: list[dict], notebook_id) -> list[dict]:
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


def _set_stats(quizzes: list[dict], *, attempts: dict[str, dict]) -> dict:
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


quiz_set_service = QuizSetService()
