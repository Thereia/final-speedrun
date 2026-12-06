
from __future__ import annotations

import asyncio
import hashlib
import json
import time
import uuid
from datetime import datetime, timezone

import structlog

from config import get_chat_client
from storage.database import get_session
from modules.exam.repository import ExamRepository

logger = structlog.get_logger()

ATTEMPT_LIMIT = 2

CLASSIFY_CONCURRENCY = 3

CLASSIFY_BUDGET_S = 120.0

BACKGROUND_BUDGET_S = 600.0

_CLASSIFY_MAX_TOKENS = 8000

_TEMPERATURE = 0.0

UNCLASSIFIED_ALERT_RATIO = 0.2

MAX_POINTS_PER_QUESTION = 3

_STEM_CHARS = 80

_PROMPT = """这是一份中文试卷的题目清单，以及一本笔记本里已有的知识点。

知识点（只能从这里选）：
{points}

题目：
{questions}

请给每道题挑出它考的知识点，返回 JSON：
{{"mapping": [{{"number": 3, "sub": 2, "points": [7, 12]}}]}}

约束：
1. points 只能取上面给出的编号，不要编新的
2. 一道题最多 {limit} 个点；判断不了就给空数组
3. 一道题对不上任何知识点时也给空数组，不要强行匹配
4. 只返回 JSON，不要解释"""


class ClassifyUnavailable(RuntimeError):
    pass


def points_fingerprint(point_ids) -> str:
    joined = "|".join(sorted({str(point_id) for point_id in point_ids if point_id}))
    return hashlib.sha1(joined.encode("utf-8")).hexdigest()[:16]


def questions_fingerprint(count: int, latest: object) -> str:
    stamp = ""
    if isinstance(latest, datetime):
        stamp = latest.astimezone(timezone.utc).isoformat()
    elif latest:
        stamp = str(latest)
    return hashlib.sha1(f"{int(count)}:{stamp}".encode("utf-8")).hexdigest()[:16]


def _parse_mapping(content: str | None) -> dict:
    if content is None or not content.strip():
        raise ValueError("分类返回空正文")
    body = content.strip()
    if body.startswith("```"):
        body = body.strip("`")
        if body.startswith("json"):
            body = body[4:]
        body = body.strip()
    payload = json.loads(body)
    if not isinstance(payload, dict):
        raise ValueError("分类返回的不是 JSON 对象")
    return payload


def _normalized_mapping(
    payload: dict, *, known: set[int], by_key: dict[tuple[int, int], dict]
) -> dict[tuple[int, int], list[int]]:
    mapping: dict[tuple[int, int], list[int]] = {}
    for item in payload.get("mapping") or []:
        if not isinstance(item, dict):
            continue
        try:
            number = int(item.get("number"))
            sub = int(item.get("sub") or 0)
        except (TypeError, ValueError):
            continue
        key = (number, sub)
        if key not in by_key:
            continue
        picked: list[int] = []
        for raw in item.get("points") or []:
            try:
                point_id = int(raw)
            except (TypeError, ValueError):
                continue
            if point_id in known and point_id not in picked:
                picked.append(point_id)
        mapping[key] = picked[:MAX_POINTS_PER_QUESTION]
    return mapping


class ExamClassifyService:

    def __init__(self, session_factory=get_session) -> None:
        self._session = session_factory
        self._repo = ExamRepository()
        from modules.files.points import FilePointsService

        self._file_points = FilePointsService(session_factory=session_factory)

    async def ensure_classified(
        self, *, notebook_id: str, file_ids: list[str], deadline_at: float
    ) -> dict[str, dict]:
        nid = _uuid_or_none(notebook_id)
        ids = [str(file_id) for file_id in file_ids if _uuid_or_none(file_id)]
        if nid is None or not ids:
            return {}

        points = await self._points(nid)
        points_fp = points_fingerprint(point["id"] for point in points.values())
        pending = await self._pending_files(nid, ids, points_fp)
        if not pending:
            return {}

        semaphore = asyncio.Semaphore(CLASSIFY_CONCURRENCY)
        results: dict[str, dict] = {}

        async def _one(file_id: str) -> None:
            async with semaphore:
                outcome = await self._classify_file(
                    notebook_id=nid,
                    file_id=file_id,
                    points=points,
                    points_fp=points_fp,
                    deadline_at=deadline_at,
                )
                if outcome is not None:
                    results[file_id] = outcome

        await asyncio.gather(*(_one(file_id) for file_id in pending), return_exceptions=True)
        logger.info(
            "exam_classify_done",
            notebook_id=str(nid),
            pending=len(pending),
            classified=len(results),
        )
        return results

    async def exam_files(self, notebook_id: str) -> list[str]:
        nid = _uuid_or_none(notebook_id)
        if nid is None:
            return []
        async with self._session() as session:
            return await self._repo.exam_files(session, nid)

    async def has_points(self, notebook_id: str) -> bool:
        nid = _uuid_or_none(notebook_id)
        if nid is None:
            return False
        async with self._session() as session:
            return await self._repo.has_points(session, nid)


    async def _classify_file(
        self,
        *,
        notebook_id: uuid.UUID,
        file_id: str,
        points: dict[int, dict],
        points_fp: str,
        deadline_at: float,
    ) -> dict | None:
        fid = uuid.UUID(file_id)
        questions = await self._questions(fid)
        if not questions:
            return None

        budget = min(deadline_at, time.monotonic() + CLASSIFY_BUDGET_S)
        mapping: dict[tuple[int, int], list[int]] | None = None
        for attempt in range(1, ATTEMPT_LIMIT + 1):
            try:
                payload = await self._ask_parsed(
                    points=points, questions=questions, deadline_at=budget
                )
                by_key = {
                    (int(question["number"]), int(question["sub_number"])): question
                    for question in questions
                }
                mapping = _normalized_mapping(
                    payload, known=set(points.keys()), by_key=by_key
                )
                break
            except Exception as exc:  # noqa: BLE001 —— 一次分类失败不该带走出题
                logger.warning(
                    "exam_classify_attempt_failed",
                    file_id=file_id,
                    attempt=attempt,
                    error=str(exc)[:200],
                )

        if mapping is None:
            logger.error("exam_classify_failed", file_id=file_id)
            return None

        unclassified = sum(1 for rows in mapping.values() if not rows)
        classified = len(mapping) - unclassified
        await self._store(
            notebook_id=notebook_id,
            file_id=fid,
            questions=questions,
            mapping=mapping,
            points=points,
            points_fp=points_fp,
            classified=classified,
            unclassified=unclassified,
        )
        total = classified + unclassified
        if total and unclassified / total > UNCLASSIFIED_ALERT_RATIO:
            logger.warning(
                "exam_unclassified_high",
                file_id=file_id,
                classified=classified,
                unclassified=unclassified,
                ratio=round(unclassified / total, 2),
            )
        return {"classified": classified, "unclassified": unclassified}

    async def _ask_parsed(
        self,
        *,
        points: dict[int, dict],
        questions: list[dict],
        deadline_at: float,
    ) -> dict:
        prompt = _PROMPT.format(
            points="\n".join(
                f"[{number}] {point['name']}" for number, point in points.items()
            ),
            questions="\n".join(
                f"第 {question['number']} 题（第 {question['sub_number']} 问）："
                f"{(question['stem'] or '')[:_STEM_CHARS]}"
                for question in questions
            ),
            limit=MAX_POINTS_PER_QUESTION,
        )
        client = get_chat_client()
        content, finish_reason = await asyncio.to_thread(
            client.text_with_finish_reason,
            [{"role": "user", "content": prompt}],
            temperature=_TEMPERATURE,
            max_tokens=_CLASSIFY_MAX_TOKENS,
            deadline_at=deadline_at,
            stage="exam_classify",
        )
        logger.info(
            "exam_classify_call",
            questions=len(questions),
            points=len(points),
            finish_reason=finish_reason,
            content_len=len(content or ""),
        )
        return _parse_mapping(content)

    async def _store(
        self,
        *,
        notebook_id: uuid.UUID,
        file_id: uuid.UUID,
        questions: list[dict],
        mapping: dict[tuple[int, int], list[int]],
        points: dict[int, dict],
        points_fp: str,
        classified: int,
        unclassified: int,
    ) -> None:
        by_key = {
            (int(question["number"]), int(question["sub_number"])): question
            for question in questions
        }
        count, latest = await self._question_stats(file_id)
        questions_fp = questions_fingerprint(count, latest)
        now = datetime.now(timezone.utc)
        links: list[tuple[uuid.UUID, uuid.UUID]] = []
        for key, numbers in mapping.items():
            question = by_key.get(key)
            if question is None:
                continue
            for number in numbers:
                point = points.get(number)
                if point is None:
                    continue
                links.append((point["id"], question["id"]))

        async with self._session() as session:
            await self._repo.lock(session, notebook_id)
            await self._file_points.forget_question_links(
                session, notebook_id=notebook_id, file_id=file_id
            )
            await self._file_points.add_question_links(session, links=links, created_at=now)
            await self._repo.save_classification(
                session,
                notebook_id=notebook_id,
                file_id=file_id,
                points_fingerprint=points_fp,
                questions_fingerprint=questions_fp,
                classified_at=now,
                classified_count=classified,
                unclassified_count=unclassified,
            )
            await session.commit()

        logger.info(
            "exam_classified",
            file_id=str(file_id),
            notebook_id=str(notebook_id),
            classified=classified,
            unclassified=unclassified,
        )


    async def _points(self, notebook_id: uuid.UUID) -> dict[int, dict]:
        async with self._session() as session:
            rows = await self._repo.points(session, notebook_id)
        return {
            index: {"id": row["id"], "name": row["name"]}
            for index, row in enumerate(rows, start=1)
        }

    async def _pending_files(
        self, notebook_id: uuid.UUID, file_ids: list[str], points_fp: str
    ) -> list[str]:
        async with self._session() as session:
            rows = await self._repo.classification_states(
                session, notebook_id=notebook_id, file_ids=file_ids
            )

        pending: list[str] = []
        for row in rows:
            if row["exam_layout"] != "by_question":
                continue
            count, latest = await self._question_stats(uuid.UUID(row["file_id"]))
            current = questions_fingerprint(count, latest)
            if (
                row["points_fingerprint"] == points_fp
                and row["questions_fingerprint"] == current
            ):
                continue
            pending.append(row["file_id"])
        return pending

    async def _questions(self, file_id: uuid.UUID) -> list[dict]:
        async with self._session() as session:
            return await self._repo.questions(session, file_id)

    async def _question_stats(self, file_id: uuid.UUID) -> tuple[int, object]:
        async with self._session() as session:
            return await self._repo.question_stats(session, file_id)


def _uuid_or_none(value: object) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value))
    except (ValueError, AttributeError, TypeError):
        return None



_BACKGROUND_TASKS: set[asyncio.Task] = set()


def _log_task_result(task: asyncio.Task) -> None:
    _BACKGROUND_TASKS.discard(task)
    if task.cancelled():
        return
    error = task.exception()
    if error is not None:
        logger.exception("exam_classify_crashed", error=str(error))


def schedule_classify(
    notebook_id: str, *, session_factory=None, deadline_at: float | None = None
) -> asyncio.Task | None:
    try:
        task = asyncio.create_task(
            _classify_in_background(
                notebook_id, session_factory=session_factory, deadline_at=deadline_at
            )
        )
    except RuntimeError:
        logger.warning("exam_classify_not_scheduled", notebook_id=str(notebook_id))
        return None
    _BACKGROUND_TASKS.add(task)
    task.add_done_callback(_log_task_result)
    return task


async def _classify_in_background(
    notebook_id: str, *, session_factory=None, deadline_at: float | None
) -> None:
    try:
        service = ExamClassifyService(session_factory or get_session)
        if not await service.has_points(notebook_id):
            logger.info("exam_classify_skipped_no_points", notebook_id=str(notebook_id))
            return
        file_ids = await service.exam_files(notebook_id)
        if not file_ids:
            logger.info("exam_classify_skipped_no_exams", notebook_id=str(notebook_id))
            return
        await service.ensure_classified(
            notebook_id=notebook_id,
            file_ids=file_ids,
            deadline_at=(
                deadline_at
                if deadline_at is not None
                else time.monotonic() + BACKGROUND_BUDGET_S
            ),
        )
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 —— 后台任务不能把异常留成一根静默的线索
        logger.exception("exam_classify_crashed", notebook_id=str(notebook_id))


exam_classify_service = ExamClassifyService()
