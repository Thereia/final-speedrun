
from __future__ import annotations

import asyncio
import time
import unicodedata
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone

import structlog

from exceptions import DeadlineExceeded, UpstreamError, ValidationError
from modules.exam.reference import reference_questions
from storage.database import get_session
from modules.files.points_repository import FINGERPRINT_EMPTY, KnowledgePointRepository, chunk_fingerprint

logger = structlog.get_logger()


EXTRACT_CONCURRENCY = 3

POINTS_PER_FRAGMENT = 2

POINTS_PER_BATCH_MAX = 20

POINTS_PER_FILE = 40

BATCH_CHAR_BUDGET = 4000

MAX_BATCHES = 10

BATCH_BUDGET_S = 120.0

MAX_RETRIES = 2

STATUS_OK = "ok"
STATUS_EMPTY = "empty"
STATUS_NO_TEXT = "no_text_layer"
STATUS_FAILED = "failed"
STATUS_GAVE_UP = "gave_up"
STATUS_MISSING = "missing"

EXTRACT_STAGE = "file_knowledge_points"

_SESSION_PREFIX = "file-points-"



_semaphore: asyncio.Semaphore | None = None
_semaphore_loop: asyncio.AbstractEventLoop | None = None


def _extraction_semaphore() -> asyncio.Semaphore:
    global _semaphore, _semaphore_loop
    loop = asyncio.get_running_loop()
    if _semaphore is None or _semaphore_loop is not loop:
        _semaphore = asyncio.Semaphore(EXTRACT_CONCURRENCY)
        _semaphore_loop = loop
    return _semaphore




@dataclass
class BatchPlan:

    batches: list[tuple[int, list[dict]]] = field(default_factory=list)
    truncated: bool = False

    @property
    def total(self) -> int:
        return len(self.batches)


def _merge_groups(groups: list[list[dict]]) -> list[list[dict]]:
    batches: list[list[dict]] = []
    current: list[dict] = []
    current_chars = 0
    for group in groups:
        chars = sum(len(chunk.get("content") or "") for chunk in group)
        if current and current_chars + chars > BATCH_CHAR_BUDGET:
            batches.append(current)
            current = list(group)
            current_chars = chars
            continue
        current.extend(group)
        current_chars += chars
    if current:
        batches.append(current)
    return batches


def _plan_batches(chunks: list[dict]) -> BatchPlan:
    if not chunks:
        return BatchPlan()

    if any(chunk.get("section_idx") is not None for chunk in chunks):
        groups: list[list[dict]] = []
        for chunk in chunks:
            key = chunk.get("section_idx")
            if not groups or groups[-1][0].get("section_idx") != key:
                groups.append([chunk])
            else:
                groups[-1].append(chunk)
        raw = _merge_groups(groups)
    else:
        raw = _merge_groups([[chunk] for chunk in chunks])

    return BatchPlan(
        batches=[
            (number, batch) for number, batch in enumerate(raw[:MAX_BATCHES], start=1)
        ],
        truncated=len(raw) > MAX_BATCHES,
    )


def _point_key(point: str) -> str:
    normalized = unicodedata.normalize("NFKC", point or "").casefold()
    kept = [
        char
        for char in normalized
        if not char.isspace() and not unicodedata.category(char).startswith(("P", "S"))
    ]
    return "".join(kept)[:200]


def _locate(payload: dict, chunks: list[dict]) -> list[dict]:
    by_fragment = {number: chunk for number, chunk in enumerate(chunks, start=1)}
    rows: list[dict] = []
    for raw in payload.get("knowledge_points") or []:
        if not isinstance(raw, dict):
            continue
        point = str(raw.get("point") or "").strip()
        if not point:
            continue
        try:
            fragment = int(raw.get("fragment"))
        except (TypeError, ValueError):
            continue
        chunk = by_fragment.get(fragment)
        if chunk is None:
            continue
        heading = (chunk.get("heading_path") or "").strip()
        chapter = heading or str(raw.get("chapter") or "").strip() or "未标注"
        rows.append(
            {
                "fragment": fragment,
                "file_id": str(chunk["file_id"]),
                "chunk_id": chunk["id"],
                "chunk_index": int(chunk.get("chunk_index") or 0),
                "page": chunk.get("page_number"),
                "chapter": chapter[:200],
                "point": point[:200],
                "point_key": _point_key(point),
                "section_idx": chunk.get("section_idx"),
            }
        )
    return rows


def _spread_across_fragments(rows: list[dict], limit: int) -> list[dict]:
    by_fragment: dict[int, list[dict]] = {}
    for row in rows:
        by_fragment.setdefault(row["fragment"], []).append(row)

    picked: list[dict] = []
    round_no = 0
    while len(picked) < limit:
        added = False
        for group in by_fragment.values():
            if len(picked) >= limit:
                break
            if round_no < len(group):
                picked.append(group[round_no])
                added = True
        if not added:
            break
        round_no += 1
    return picked


def _normalize_file_points(
    payload: dict,
    chunks: list[dict],
    *,
    limit: int | None = None,
) -> list[dict]:
    located = _locate(payload, chunks)
    kept: list[dict] = []
    seen: set[tuple[object, str]] = set()
    for row in located:
        key = (row["section_idx"], row["point_key"])
        if key in seen:
            continue
        seen.add(key)
        kept.append(row)
    if limit is None:
        fragments = len({row["fragment"] for row in located})
        limit = min(POINTS_PER_BATCH_MAX, POINTS_PER_FRAGMENT * fragments)
    return _spread_across_fragments(kept, limit)


def _merge_across_batches(rows: list[dict]) -> list[dict]:
    kept: list[dict] = []
    seen: set[tuple[object, str]] = set()
    for row in rows:
        key = (row["section_idx"], row["point_key"])
        if key in seen:
            continue
        seen.add(key)
        kept.append(row)
    return kept


@dataclass
class PointGroup:

    point_key: str
    names: list[str] = field(default_factory=list)
    chunk_ids: list[uuid.UUID] = field(default_factory=list)
    first_index: int = 0


def _group_by_point(rows: list[dict]) -> list[PointGroup]:
    groups: dict[str, PointGroup] = {}
    for row in rows:
        key = row["point_key"]
        group = groups.get(key)
        if group is None:
            group = PointGroup(point_key=key, first_index=row["chunk_index"])
            groups[key] = group
        if row["point"] not in group.names:
            group.names.append(row["point"])
        if row["chunk_id"] not in group.chunk_ids:
            group.chunk_ids.append(row["chunk_id"])
        group.first_index = min(group.first_index, row["chunk_index"])
    return sorted(groups.values(), key=lambda group: (group.first_index, group.point_key))




class FilePointsService:

    def __init__(self, session_factory=get_session) -> None:
        self._session = session_factory
        self._repo = KnowledgePointRepository()


    async def forget_question_links(self, session, *, notebook_id, file_id) -> None:
        await self._repo.forget_question_links(
            session, notebook_id=notebook_id, file_id=file_id
        )

    async def add_question_links(self, session, *, links, created_at) -> None:
        await self._repo.add_question_links(
            session, links=links, created_at=created_at
        )

    async def point_candidates(self, session, **kwargs):
        return await self._repo.point_candidates(session, **kwargs)

    async def point_evidence(self, session, **kwargs):
        return await self._repo.point_evidence(session, **kwargs)

    async def ensure_file_points(
        self, file_id: str, notebook_id: str, *, deadline_at: float
    ) -> tuple[str, list[str]]:
        fid = _uuid_or_none(file_id)
        nid = _uuid_or_none(notebook_id)
        if fid is None or nid is None:
            return (STATUS_MISSING, [])

        state = await self._load_state(fid, nid)
        fingerprint = await self._fingerprint(fid)
        same_version = (
            state is not None and state.get("chunks_fingerprint") == fingerprint
        )

        if state is not None and same_version:
            status = state["status"]
            if status == STATUS_OK:
                point_ids = await self._load_point_ids(nid, fid)
                if point_ids:
                    return (STATUS_OK, point_ids)
                logger.warning(
                    "file_points_ok_without_rows",
                    file_id=str(fid),
                    notebook_id=str(nid),
                )
                await self._write_state(
                    fid,
                    nid,
                    status=STATUS_EMPTY,
                    batch_total=int(state["batch_total"] or 0),
                    batch_done=int(state["batch_done"] or 0),
                    truncated=bool(state["truncated"]),
                    fingerprint=fingerprint,
                    error="状态为 ok 但没有任何知识点行（残留）",
                )
                return (STATUS_EMPTY, [])
            if status in (STATUS_NO_TEXT, STATUS_GAVE_UP, STATUS_EMPTY):
                return (status, [])

            if int(state["retry_count"] or 0) >= MAX_RETRIES:
                await self._mark_gave_up(
                    fid,
                    nid,
                    error=state.get("error_message") or "连续失败次数已到上限",
                    fingerprint=fingerprint,
                )
                return (STATUS_GAVE_UP, [])
        elif state is not None:
            logger.info(
                "file_points_stale_fingerprint",
                file_id=str(fid),
                notebook_id=str(nid),
                recorded=state.get("chunks_fingerprint"),
                current=fingerprint,
                status=state["status"],
            )

        return await self._extract(fid, nid, deadline_at=deadline_at)

    async def contributions(
        self, *, notebook_id: str, file_id: str
    ) -> list[dict]:
        fid = _uuid_or_none(file_id)
        nid = _uuid_or_none(notebook_id)
        if fid is None or nid is None:
            return []

        async with self._session() as session:
            rows = await self._repo.list_contributions(
                session, notebook_id=nid, file_id=fid
            )

        rows = sorted(rows, key=lambda row: (row["chunk_index"], row["point"]))
        return [
            {
                "point_id": str(row["point_id"]),
                "file_id": str(fid),
                "point": row["point"],
                "point_key": row["point_key"],
                "chapter": (row["heading_path"] or "").strip() or "未标注",
                "page": row["page_number"],
                "section_idx": row["section_idx"],
                "chunk_id": str(row["chunk_id"]),
                "shared": bool(row["shared"]),
            }
            for row in rows
        ]

    async def read_points(self, file_id: str, notebook_id: str) -> dict:
        empty = {
            "status": STATUS_MISSING,
            "truncated": False,
            "points": [],
            "batch_total": 0,
            "batch_done": 0,
        }
        fid = _uuid_or_none(file_id)
        nid = _uuid_or_none(notebook_id)
        if fid is None or nid is None:
            return empty

        state = await self._load_state(fid, nid)
        if state is None:
            return empty

        points: list[dict] = []
        status = state["status"]
        if status == STATUS_OK:
            points = await self.contributions(notebook_id=str(nid), file_id=str(fid))
            if not points:
                status = STATUS_EMPTY
                logger.warning(
                    "file_points_ok_without_rows",
                    file_id=str(fid),
                    notebook_id=str(nid),
                )

        async with self._session() as session:
            references = await reference_questions(
                session,
                notebook_id=str(nid),
                point_ids=[row["point_id"] for row in points],
            )

        return {
            "status": status,
            "truncated": bool(state["truncated"]),
            "points": [
                {
                    "point_id": row["point_id"],
                    "point": row["point"],
                    "chapter": row["chapter"],
                    "page": row["page"],
                    "shared": row["shared"],
                    "reference_questions": references.get(row["point_id"], []),
                }
                for row in points
            ],
            "batch_total": int(state["batch_total"] or 0),
            "batch_done": int(state["batch_done"] or 0),
        }


    async def _extract(
        self, file_id: uuid.UUID, notebook_id: uuid.UUID, *, deadline_at: float
    ) -> tuple[str, list[str]]:
        chunks = await self._load_chunks(file_id)
        fingerprint = await self._fingerprint(file_id)
        if not chunks:
            await self._write_state(
                file_id,
                notebook_id,
                status=STATUS_NO_TEXT,
                batch_total=0,
                batch_done=0,
                truncated=False,
                fingerprint=fingerprint,
            )
            logger.info(
                "file_points_no_text_layer",
                file_id=str(file_id),
                notebook_id=str(notebook_id),
                fingerprint=fingerprint,
            )
            return (STATUS_NO_TEXT, [])

        plan = _plan_batches(chunks)
        await self._write_state(
            file_id,
            notebook_id,
            status=STATUS_FAILED,
            batch_total=plan.total,
            batch_done=0,
            truncated=plan.truncated,
            fingerprint=fingerprint,
            error=None,
        )

        collected: list[dict] = []
        done = 0
        async with _extraction_semaphore():
            for batch_no, batch_chunks in plan.batches:
                batch_deadline = min(deadline_at, time.monotonic() + BATCH_BUDGET_S)
                try:
                    collected.extend(
                        await self._extract_batch(
                            file_id,
                            batch_no,
                            batch_chunks,
                            deadline_at=batch_deadline,
                        )
                    )
                except (DeadlineExceeded, UpstreamError, ValidationError) as exc:
                    logger.error(
                        "file_points_extract_failed",
                        file_id=str(file_id),
                        batch=batch_no,
                        error=str(exc),
                    )
                    status = await self._record_failure(
                        file_id,
                        notebook_id,
                        error=str(exc),
                        batch_total=plan.total,
                        batch_done=done,
                        truncated=plan.truncated,
                        fingerprint=fingerprint,
                    )
                    if status == STATUS_GAVE_UP:
                        logger.warning(
                            "file_points_gave_up", file_id=str(file_id), batch=batch_no
                        )
                    return (status, [])

                done += 1
                if done < plan.total:
                    await self._write_state(
                        file_id,
                        notebook_id,
                        status=STATUS_FAILED,
                        batch_total=plan.total,
                        batch_done=done,
                        truncated=plan.truncated,
                        fingerprint=fingerprint,
                        error=None,
                    )

        merged = _merge_across_batches(collected)
        kept = merged[:POINTS_PER_FILE]
        if len(merged) > POINTS_PER_FILE:
            logger.info(
                "file_points_truncated_by_cap",
                file_id=str(file_id),
                kept=POINTS_PER_FILE,
                dropped=len(merged) - POINTS_PER_FILE,
            )

        if not kept:
            logger.warning("file_points_empty", file_id=str(file_id), batches=done)
            await self._record_empty(
                file_id,
                notebook_id,
                batch_total=plan.total,
                batch_done=done,
                truncated=plan.truncated,
                fingerprint=fingerprint,
            )
            return (STATUS_EMPTY, [])

        point_ids = await self._store(
            file_id,
            notebook_id,
            kept,
            plan=plan,
            done=done,
            fingerprint=fingerprint,
        )
        logger.info(
            "file_points_extracted",
            file_id=str(file_id),
            notebook_id=str(notebook_id),
            batches=plan.total,
            points=len(point_ids),
            truncated=plan.truncated,
        )
        return (STATUS_OK, point_ids)

    async def _extract_batch(
        self,
        file_id: uuid.UUID,
        batch_no: int,
        chunks: list[dict],
        *,
        deadline_at: float,
    ) -> list[dict]:
        from modules.quiz.generation import _EXTRACTION_TEMPERATURE, _render_extraction_prompt, quiz_generation_service as asker

        mode = (
            "section"
            if any((chunk.get("heading_path") or "").strip() for chunk in chunks)
            else "material"
        )
        prompt = _render_extraction_prompt(chunks, mode=mode)
        payload = await asker._ask_json(
            prompt,
            stage=EXTRACT_STAGE,
            session_id=f"{_SESSION_PREFIX}{file_id}",
            temperature=_EXTRACTION_TEMPERATURE,
            deadline_at=deadline_at,
        )
        if not isinstance(payload, dict):
            payload = {"knowledge_points": payload}
        points = _normalize_file_points(payload, chunks)
        raw = payload.get("knowledge_points")
        logger.info(
            "file_points_batch_extracted",
            file_id=str(file_id),
            batch=batch_no,
            chunks=len(chunks),
            returned=len(raw) if isinstance(raw, list) else None,
            points=len(points),
        )
        return points


    async def _load_chunks(self, file_id: uuid.UUID) -> list[dict]:
        async with self._session() as session:
            rows = await self._repo.list_chunks(session, file_id)
        return [row for row in rows if (row["content"] or "").strip()]

    async def _fingerprint(self, file_id: uuid.UUID) -> str:
        async with self._session() as session:
            return await _chunk_fingerprint(session, file_id)

    async def _load_state(
        self, file_id: uuid.UUID, notebook_id: uuid.UUID
    ) -> dict | None:
        async with self._session() as session:
            return await self._repo.get_extraction_state(
                session, notebook_id=notebook_id, file_id=file_id
            )

    async def _load_point_ids(
        self, notebook_id: uuid.UUID, file_id: uuid.UUID
    ) -> list[str]:
        async with self._session() as session:
            return await self._repo.list_contributed_point_ids(
                session, notebook_id=notebook_id, file_id=file_id
            )

    async def _store(
        self,
        file_id: uuid.UUID,
        notebook_id: uuid.UUID,
        rows: list[dict],
        *,
        plan: BatchPlan,
        done: int,
        fingerprint: str,
    ) -> list[str]:
        now = datetime.now(timezone.utc)
        groups = _group_by_point(rows)

        async with self._session() as session:
            await self._repo.lock_notebook(session, notebook_id)
            await self._repo.replace_evidence(
                session, notebook_id=notebook_id, file_id=file_id
            )

            point_ids: dict[str, uuid.UUID] = {}
            for group in groups:
                for name in group.names:
                    existing = await self._repo.upsert_point(
                        session,
                        point_id=uuid.uuid4(),
                        notebook_id=notebook_id,
                        point_key=group.point_key,
                        name=name,
                        created_at=now,
                    )
                    point_ids[group.point_key] = existing["id"]
                    if existing["name"] != name:
                        logger.info(
                            "knowledge_point_merged",
                            notebook_id=str(notebook_id),
                            file_id=str(file_id),
                            point_key=group.point_key,
                            kept=existing["name"],
                            merged=name,
                        )

            for group in groups:
                for chunk_id in group.chunk_ids:
                    await self._repo.add_evidence(
                        session,
                        evidence_id=uuid.uuid4(),
                        point_id=point_ids[group.point_key],
                        chunk_id=chunk_id,
                        created_at=now,
                    )

            await self._repo.gc_orphan_points(session, notebook_id)

            await self._repo.record_success(
                session,
                notebook_id=notebook_id,
                file_id=file_id,
                status=STATUS_OK,
                extracted_at=now,
                batch_total=plan.total,
                batch_done=done,
                truncated=plan.truncated,
                fingerprint=fingerprint,
            )
            await session.commit()

        return [str(point_ids[group.point_key]) for group in groups]

    async def _write_state(
        self,
        file_id: uuid.UUID,
        notebook_id: uuid.UUID,
        *,
        status: str,
        batch_total: int,
        batch_done: int,
        truncated: bool,
        fingerprint: str | None,
        error: str | None = None,
    ) -> None:
        async with self._session() as session:
            await self._repo.overwrite_state(
                session,
                notebook_id=notebook_id,
                file_id=file_id,
                status=status,
                batch_total=batch_total,
                batch_done=batch_done,
                truncated=truncated,
                fingerprint=fingerprint,
                error_message=error,
            )
            await session.commit()

    async def _record_failure(
        self,
        file_id: uuid.UUID,
        notebook_id: uuid.UUID,
        *,
        error: str,
        batch_total: int,
        batch_done: int,
        truncated: bool,
        fingerprint: str | None,
    ) -> str:
        async with self._session() as session:
            final = await self._repo.record_failure(
                session,
                notebook_id=notebook_id,
                file_id=file_id,
                status=STATUS_FAILED,
                error_message=error,
                batch_total=batch_total,
                batch_done=batch_done,
                truncated=truncated,
                fingerprint=fingerprint,
                gave_up_status=STATUS_GAVE_UP,
                max_retries=MAX_RETRIES,
            )
            await session.commit()
        return final

    async def _record_empty(
        self,
        file_id: uuid.UUID,
        notebook_id: uuid.UUID,
        *,
        batch_total: int,
        batch_done: int,
        truncated: bool,
        fingerprint: str | None,
    ) -> None:
        await self._write_state(
            file_id,
            notebook_id,
            status=STATUS_EMPTY,
            batch_total=batch_total,
            batch_done=batch_done,
            truncated=truncated,
            fingerprint=fingerprint,
            error="模型没有提炼出任何知识点",
        )

    async def _mark_gave_up(
        self,
        file_id: uuid.UUID,
        notebook_id: uuid.UUID,
        *,
        error: str,
        fingerprint: str | None,
    ) -> None:
        async with self._session() as session:
            await self._repo.mark_gave_up(
                session,
                notebook_id=notebook_id,
                file_id=file_id,
                gave_up_status=STATUS_GAVE_UP,
                error=error,
                fingerprint=fingerprint,
            )
            await session.commit()


def _uuid_or_none(value: object) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value))
    except (ValueError, AttributeError, TypeError):
        return None




async def _chunk_fingerprint(session, file_id: object) -> str:
    fid = _uuid_or_none(file_id)
    if fid is None:
        return FINGERPRINT_EMPTY
    return await chunk_fingerprint(session, fid)


file_points_service = FilePointsService()
