
from __future__ import annotations

import asyncio
import json
import time
import uuid
from datetime import datetime, timezone

import structlog

from modules.exam import vision as exam_vision
from storage.database import get_session
from modules.exam.repository import ExamRepository

logger = structlog.get_logger()

DPI = 100

PAGE_BUDGET_S = 120.0

WHOLE_BUDGET_S = 300.0

EXTRACT_CONCURRENCY = 3

RETRY_LIMIT = 2

LAZY_FILES_PER_RUN = 2

LAZY_BUDGET_SHARE = 0.5

STATUS_OK = "ok"
STATUS_EMPTY = "empty"
STATUS_FAILED = "failed"

LAYOUT_BY_QUESTION = "by_question"
LAYOUT_BY_PAGE = "by_page"

EXAM_LAYOUT_BY_QUESTION = LAYOUT_BY_QUESTION
EXAM_LAYOUT_BY_PAGE = LAYOUT_BY_PAGE

_PAGE_PROMPT = """这是一份中文试卷的第 {n} 页（共 {total} 页）。看图读字，输出 JSON：

{{"page_role":"questions|answers|mixed|other",
 "questions":[{{"number":1,"sub":1,"stem":"…","answer":null,"cross_page":false}}]}}

上下文：上一页最后一道题是 number={prev_number}, sub={prev_sub}。

规则：
1. number = 大题号（一→1，二→2）；sub = 小问号；整大题无小问时 sub=0
2. 本页若从某个大题的中间开始，沿用上一页的 number，不要重新编号
3. stem 只抄该小问自己的题干，不要带大题标题、不要带上一小问的内容
4. 本页含「参考答案 / 评分标准 / 解答」区段时，把内容填进同题号的 answer；
   这些不是新题目
5. 跨页的题：本页只有半截时照抄本页可见部分，cross_page=true
6. 纯答案页返回 page_role="answers" 且 questions 为空
7. 没有题目就返回空数组。不要编造页面上没有的内容。只输出 JSON。"""

_CN_NUMERALS = "一二三四五六七八九十"


def _label_for(number: int, label: str | None = None) -> str:
    if label:
        return label.strip()[:20] or f"{number}、"
    if 1 <= number <= len(_CN_NUMERALS):
        return f"{_CN_NUMERALS[number - 1]}、"
    return f"{number}、"


def _as_int(value: object) -> int | None:
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def normalize_questions(
    raw: object, *, page_number: int, previous: tuple[int, int] | None
) -> list[dict]:
    if isinstance(raw, list):
        questions = raw
    elif isinstance(raw, dict):
        questions = raw.get("questions")
    else:
        questions = None
    pieces: list[dict] = []
    for item in questions or []:
        if not isinstance(item, dict):
            continue
        number = _as_int(item.get("number"))
        sub = _as_int(item.get("sub"))
        stem = str(item.get("stem") or "").strip()
        answer = str(item.get("answer") or "").strip()
        if number is None:
            if previous is None:
                continue
            number = previous[0]
        if number <= 0:
            continue
        if sub is None:
            sub = previous[1] if previous else 0
        if sub < 0:
            sub = 0
        if not stem and not answer:
            continue
        pieces.append(
            {
                "page_number": page_number,
                "number": number,
                "sub": sub,
                "label": _label_for(number, item.get("label")),
                "stem": stem,
                "answer": answer or None,
                "cross_page": bool(item.get("cross_page")),
            }
        )
    return pieces


def merge_pages(pages: list[dict]) -> list[dict]:
    groups: dict[tuple[int, int], list[dict]] = {}
    order: list[tuple[int, int]] = []
    previous: tuple[int, int] | None = None

    for page in pages:
        page_number = int(page["page_number"])
        pieces = normalize_questions(
            page.get("questions"), page_number=page_number, previous=previous
        )
        for piece in pieces:
            key = (piece["number"], piece["sub"])
            if key not in groups:
                groups[key] = []
                order.append(key)
            groups[key].append(piece)
            previous = key

    merged: list[dict] = []
    for key in sorted(groups):
        group = groups[key]
        stems = [piece for piece in group if piece["stem"]]
        if not stems:
            logger.warning(
                "exam_orphan_answer",
                number=key[0],
                sub=key[1],
                pages=[piece["page_number"] for piece in group],
            )
            continue

        first = stems[0]
        answers: list[str] = []
        for piece in group:
            if piece["answer"] and piece["answer"] not in answers:
                answers.append(piece["answer"])

        if len(stems) > 1 and all(not piece["cross_page"] for piece in stems):
            logger.warning(
                "exam_duplicate_question",
                number=key[0],
                sub=key[1],
                kept_page=first["page_number"],
                dropped_page=[piece["page_number"] for piece in stems[1:]],
            )

        merged.append(
            {
                "number": key[0],
                "sub_number": key[1],
                "label": first["label"],
                "stem": first["stem"],
                "answer": "\n".join(answers) if answers else None,
                "page_from": min(piece["page_number"] for piece in group),
                "page_to": max(piece["page_number"] for piece in group),
            }
        )
    return merged


def _page_deadline(whole_deadline: float) -> float:
    return min(whole_deadline, time.monotonic() + PAGE_BUDGET_S)


def _stored_questions(value: object) -> list:
    if isinstance(value, list):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            return []
        return parsed if isinstance(parsed, list) else []
    return []


def _parse_payload(content: str | None) -> dict:
    if content is None or not content.strip():
        raise ValueError("视觉返回空正文")
    body = content.strip()
    if body.startswith("```"):
        body = body.strip("`")
        if body.startswith("json"):
            body = body[4:]
        body = body.strip()
    payload = json.loads(body)
    if not isinstance(payload, dict):
        raise ValueError("视觉返回的不是 JSON 对象")
    return payload


class PdfPageRenderer:

    def __init__(self, dpi: int = DPI) -> None:
        self.dpi = int(dpi)

    def open(self, path: str) -> "PdfDocument":
        return PdfDocument(path, dpi=self.dpi)


class PdfDocument:

    def __init__(self, path: str, *, dpi: int) -> None:
        import pymupdf as fitz

        self._doc = fitz.open(path)
        self._dpi = dpi

    def __enter__(self) -> "PdfDocument":
        return self

    def __exit__(self, *_exc) -> None:
        self._doc.close()

    @property
    def count(self) -> int:
        return len(self._doc)

    def render(self, page_number: int) -> bytes:
        return self._doc[page_number - 1].get_pixmap(dpi=self._dpi).tobytes("png")


class ExamSplitService:

    def __init__(self, session_factory=get_session, *, renderer=None) -> None:
        self._session = session_factory
        self._repo = ExamRepository()
        from modules.files.service import FileService

        self._files = FileService(session_factory=session_factory)
        self._renderer = renderer or PdfPageRenderer()


    async def ensure_split(
        self, *, file_id: str, deadline_at: float | None = None
    ) -> str | None:
        fid = _uuid_or_none(file_id)
        if fid is None:
            return None
        deadline = (
            deadline_at if deadline_at is not None else time.monotonic() + WHOLE_BUDGET_S
        )

        row = await self._load_file(fid)
        if row is None:
            return None
        if (row["doc_type"] or "").lower() != "pdf":
            logger.info("exam_split_not_pdf", file_id=str(fid), doc_type=row["doc_type"])
            await self._write_layout(fid, LAYOUT_BY_PAGE)
            return LAYOUT_BY_PAGE

        if not await exam_vision.vision_available(deadline_at=deadline):
            logger.info("exam_split_skipped_no_vision", file_id=str(fid))
            return None

        started_at = time.monotonic()
        states = await self._load_pages(fid)
        try:
            with self._renderer.open(row["file_path"]) as document:
                total = document.count
                if total <= 0:
                    logger.warning("exam_split_empty_pdf", file_id=str(fid))
                    await self._write_layout(fid, LAYOUT_BY_PAGE)
                    return LAYOUT_BY_PAGE
                await self._extract_pages(
                    fid, document, states=states, total=total, deadline_at=deadline
                )
        except FileNotFoundError:
            logger.warning("exam_split_no_file", file_id=str(fid))
            return None
        except Exception as exc:  # noqa: BLE001 —— 一份卷坏了不该带走整次出题
            logger.error("exam_split_failed", file_id=str(fid), error=str(exc)[:200])
            return None

        layout = await self._merge_and_store(fid, expected_pages=total)
        logger.info(
            "exam_split_done",
            file_id=str(fid),
            layout=layout,
            pages=total,
            duration_ms=int((time.monotonic() - started_at) * 1000),
        )
        return layout

    async def ensure_split_for_quiz(
        self, *, file_ids: list[str], deadline_at: float
    ) -> dict[str, str]:
        candidates = [
            str(file_id)
            for file_id, layout in (await self._layouts(file_ids)).items()
            if layout is None
        ]
        if not candidates:
            return {}
        if not await exam_vision.vision_available(deadline_at=deadline_at):
            return {}

        remaining = deadline_at - time.monotonic()
        budget = time.monotonic() + max(0.0, remaining * LAZY_BUDGET_SHARE)
        layouts: dict[str, str] = {}
        for file_id in candidates[:LAZY_FILES_PER_RUN]:
            if time.monotonic() >= budget:
                logger.info("exam_split_lazy_out_of_budget", file_id=file_id)
                break
            layout = await self.ensure_split(file_id=file_id, deadline_at=budget)
            if layout:
                layouts[file_id] = layout
        logger.info(
            "exam_split_lazy",
            candidates=len(candidates),
            split=len(layouts),
            skipped=max(0, len(candidates) - len(layouts)),
        )
        return layouts


    async def _extract_pages(
        self,
        file_id: uuid.UUID,
        document,
        *,
        states: dict[int, dict],
        total: int,
        deadline_at: float,
    ) -> None:
        from modules.files.points import _extraction_semaphore

        semaphore = _extraction_semaphore()
        todo = [
            page_number
            for page_number in range(1, total + 1)
            if states.get(page_number, {}).get("status") not in (STATUS_OK, STATUS_EMPTY)
            and int(states.get(page_number, {}).get("retry_count") or 0) < RETRY_LIMIT
        ]
        logger.info(
            "exam_split_pages",
            file_id=str(file_id),
            total=total,
            pending=len(todo),
            skipped=total - len(todo),
        )

        async def _one(page_number: int) -> None:
            async with semaphore:
                await self._extract_page(
                    file_id,
                    document,
                    page_number=page_number,
                    total=total,
                    previous=_previous_state(states, page_number),
                    retry_count=int(
                        states.get(page_number, {}).get("retry_count") or 0
                    ),
                    deadline_at=deadline_at,
                )

        await asyncio.gather(*(_one(n) for n in todo), return_exceptions=True)

    async def _extract_page(
        self,
        file_id: uuid.UUID,
        document,
        *,
        page_number: int,
        total: int,
        previous: tuple[int, int] | None,
        retry_count: int,
        deadline_at: float,
    ) -> None:
        prompt = _PAGE_PROMPT.format(
            n=page_number,
            total=total,
            prev_number=previous[0] if previous else "null",
            prev_sub=previous[1] if previous else "null",
        )
        png = document.render(page_number)

        payload: dict | None = None
        error: str | None = None
        for attempt in (1, 2):
            try:
                content, finish_reason = await exam_vision.ask_json(
                    png,
                    prompt,
                    session_id=f"exam-{file_id}",
                    deadline_at=_page_deadline(deadline_at),
                )
                payload = _parse_payload(content)
                logger.info(
                    "exam_split_page",
                    file_id=str(file_id),
                    page=page_number,
                    attempt=attempt,
                    finish_reason=finish_reason,
                    questions=len(payload.get("questions") or []),
                )
                break
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 —— 一页的失败不该带走整卷
                error = str(exc)[:200]
                logger.warning(
                    "exam_split_page_failed",
                    file_id=str(file_id),
                    page=page_number,
                    attempt=attempt,
                    error=error,
                )
                payload = None

        if payload is None:
            await self._write_page(
                file_id,
                page_number,
                status=STATUS_FAILED,
                page_role=None,
                questions=None,
                retry_count=retry_count + 1,
                error=error,
            )
            return

        questions = payload.get("questions")
        page_role = str(payload.get("page_role") or "").strip() or None
        if not isinstance(questions, list):
            questions = []
        status = STATUS_OK if questions else STATUS_EMPTY
        await self._write_page(
            file_id,
            page_number,
            status=status,
            page_role=page_role,
            questions=questions,
            retry_count=retry_count,
            error=None,
        )

    async def _write_page(
        self,
        file_id: uuid.UUID,
        page_number: int,
        *,
        status: str,
        page_role: str | None,
        questions: list | None,
        retry_count: int,
        error: str | None,
    ) -> None:
        async with self._session() as session:
            await self._repo.save_page_extraction(
                session,
                file_id=file_id,
                page_number=page_number,
                status=status,
                page_role=page_role,
                questions=questions,
                retry_count=retry_count,
                extracted_at=datetime.now(timezone.utc),
                error_message=error,
            )
            await session.commit()


    async def _merge_and_store(
        self, file_id: uuid.UUID, *, expected_pages: int
    ) -> str | None:
        async with self._session() as session:
            pages = await self._repo.page_extractions(session, file_id)

            have = {int(page["page_number"]) for page in pages}
            missing = [
                number for number in range(1, expected_pages + 1) if number not in have
            ]
            failed = [page for page in pages if page["status"] == STATUS_FAILED]
            failed_final = [
                page
                for page in failed
                if int(page["retry_count"] or 0) >= RETRY_LIMIT
            ]

            if failed_final:
                await self._settle(session, file_id, [], LAYOUT_BY_PAGE)
                await session.commit()
                logger.warning(
                    "exam_vision_failed",
                    file_id=str(file_id),
                    failed_pages=[int(page["page_number"]) for page in failed_final][:5],
                )
                return LAYOUT_BY_PAGE

            if failed or missing:
                logger.info(
                    "exam_split_incomplete",
                    file_id=str(file_id),
                    failed=[int(page["page_number"]) for page in failed][:5],
                    missing=missing[:5],
                )
                return None

            merged = merge_pages(
                [
                    {
                        "page_number": page["page_number"],
                        "questions": _stored_questions(page["questions"]),
                    }
                    for page in pages
                ]
            )
            if not merged:
                await self._settle(session, file_id, [], LAYOUT_BY_PAGE)
                await session.commit()
                logger.warning(
                    "exam_vision_failed", file_id=str(file_id), reason="no_questions"
                )
                return LAYOUT_BY_PAGE

            await self._settle(session, file_id, merged, LAYOUT_BY_QUESTION)
            await session.commit()

        logger.info(
            "exam_questions_stored", file_id=str(file_id), questions=len(merged)
        )
        return LAYOUT_BY_QUESTION

    async def _settle(self, session, file_id: uuid.UUID, rows: list[dict], layout: str):
        await self._repo.lock(session, file_id)
        await self._repo.replace_questions(session, file_id, rows)
        await self._repo.forget_classifications(session, file_id)
        await self._files.set_exam_layout(session, file_id, layout)


    async def _load_file(self, file_id: uuid.UUID) -> dict | None:
        async with self._session() as session:
            return await self._repo.file(session, file_id)

    async def _load_pages(self, file_id: uuid.UUID) -> dict[int, dict]:
        async with self._session() as session:
            rows = await self._repo.page_extractions(session, file_id)
        return {int(row["page_number"]): row for row in rows}

    async def _layouts(self, file_ids: list[str]) -> dict[str, str | None]:
        ids = [uuid.UUID(str(file_id)) for file_id in file_ids]
        if not ids:
            return {}
        async with self._session() as session:
            return await self._repo.layouts(session, ids)

    async def _write_layout(self, file_id: uuid.UUID, layout: str) -> None:
        async with self._session() as session:
            await self._files.set_exam_layout(session, file_id, layout)
            await session.commit()


def _previous_state(states: dict[int, dict], page_number: int) -> tuple[int, int] | None:
    previous = states.get(page_number - 1) or {}
    questions = _stored_questions(previous.get("questions"))
    if not questions:
        return None
    last = questions[-1]
    if not isinstance(last, dict):
        return None
    number = _as_int(last.get("number"))
    sub = _as_int(last.get("sub"))
    if number is None:
        return None
    return (number, sub if sub is not None else 0)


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
        logger.exception("exam_split_crashed", error=str(error))


def schedule_split(
    file_id: str, *, session_factory=None, deadline_at: float | None = None
) -> asyncio.Task | None:
    if not exam_vision.configured():
        return None
    try:
        task = asyncio.create_task(
            _split_in_background(
                file_id, session_factory=session_factory, deadline_at=deadline_at
            )
        )
    except RuntimeError:
        logger.warning("exam_split_not_scheduled", file_id=file_id)
        return None
    _BACKGROUND_TASKS.add(task)
    task.add_done_callback(_log_task_result)
    return task


async def _split_in_background(
    file_id: str, *, session_factory=None, deadline_at: float | None
) -> None:
    try:
        service = ExamSplitService(session_factory or get_session)
        await service.ensure_split(file_id=file_id, deadline_at=deadline_at)
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 —— 后台任务不能把异常留成一根静默的线索
        logger.exception("exam_split_crashed", file_id=str(file_id))
