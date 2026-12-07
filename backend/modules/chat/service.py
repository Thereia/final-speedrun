
import json
import uuid
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import AsyncIterator, Iterable

import structlog
from langchain_core.messages import AIMessage, HumanMessage

from modules.chat.agent.failures import ERROR_CODE_CANCELLED, error_code_for, failure_message
from modules.chat.agent.graph import graph as default_graph
from modules.chat.agent.runner import TurnOutcome, TurnRunner
from modules.chat.agent.state import AgentState
from config import get_settings
from exceptions import NotFoundException, ValidationError
from modules.preference.scheduler import preference_scheduler, register_message_source
from modules.preference.store import PreferenceStore
from modules.notebook.service import NotebookService, notebook_service
from time_text import to_iso
from storage.database import get_session
from modules.chat.repository import MessageRepository
from storage.models import (
    MESSAGE_STATUS_FAILED,
    MESSAGE_STATUS_INTERRUPTED,
    MESSAGE_STATUS_OK,
)

logger = structlog.get_logger()

default_preference_store = PreferenceStore()
default_scheduler = preference_scheduler

MESSAGE_TOKEN_OVERHEAD = 4


@dataclass(frozen=True)
class ChatTurn:

    user_id: str
    notebook_id: str
    message: str
    learning_path: str = "C"
    regenerate: bool = False
    file_ids: list[str] | None = None


@dataclass(frozen=True)
class PreparedTurn:

    turn: ChatTurn
    notebook_id: str
    history: list[dict]
    replace_last_assistant: bool = False
    preference_snapshot: str = ""
    file_ids: list[str] | None = None


@dataclass(frozen=True)
class ChatResult:

    notebook_id: str
    response: str
    knowledge_points: list[str]
    selected_tools: list[str]
    sources: list[dict]




def _as_json_value(value):
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


def _heal_sources(
    sources: list[dict] | None,
    by_name: dict[str, str],
    valid_ids: set[str],
) -> tuple[list[dict] | None, int]:
    if not sources:
        return sources, 0
    fixed = 0
    for source in sources:
        file_id = source.get("file_id")
        if file_id and str(file_id) in valid_ids:
            continue
        title = source.get("doc_title")
        replacement = by_name.get(str(title)) if title else None
        if replacement and replacement != file_id:
            source["file_id"] = replacement
            fixed += 1
    return sources, fixed


class ChatRepository:

    def __init__(self, session_factory=get_session) -> None:
        self._session = session_factory
        self.messages = MessageRepository()
        from modules.notebook.service import NotebookService

        self.notebooks = NotebookService()

    async def eligible_file_ids(
        self, notebook_id: str, user_id: str, file_ids: list[str]
    ) -> list[str]:
        wanted = [parsed for parsed in map(_as_uuid, file_ids) if parsed is not None]
        if not wanted:
            return []
        async with self._session() as session:
            return await self.messages.eligible_file_ids(
                session,
                notebook_id=uuid.UUID(str(notebook_id)),
                user_id=user_id,
                file_ids=wanted,
            )

    async def recent_turns(self, session, *, notebook_id, status, limit):
        return await self.messages.recent_turns(
            session, notebook_id=notebook_id, status=status, limit=limit
        )

    async def load_messages(self, notebook_id: str) -> list[dict]:
        nid = uuid.UUID(str(notebook_id))
        async with self._session() as session:
            rows = await self.messages.load_history(session, nid)

            by_name: dict[str, str] = {}
            valid_ids: set[str] = set()
            if any(row["sources"] for row in rows):
                for file_row in await self.messages.file_index(session, nid):
                    file_id = str(file_row["file_id"])
                    valid_ids.add(file_id)
                    by_name[str(file_row["name"])] = file_id

        healed = []
        for row in rows:
            sources, fixed = _heal_sources(
                _as_json_value(row["sources"]), by_name, valid_ids
            )
            if fixed:
                logger.info("sources_healed", notebook_id=str(notebook_id), fixed=fixed)
            healed.append({**row, "sources": sources})

        rows = healed

        return [
            {
                "role": row["role"],
                "content": row["content"],
                "sources": _as_json_value(row["sources"]),
                "stages": _as_json_value(row["stages"]),
                "selected_tools": _as_json_value(row["selected_tools"]),
                "file_ids": row["file_ids"] or None,
                "status": row["status"],
                "error_code": row["error_code"],
                "created_at": row["created_at"],
            }
            for row in rows
        ]

    async def write_turn(
        self,
        *,
        notebook_id: str,
        answer: str,
        user_message: str | None = None,
        user_file_ids: list[str] | None = None,
        sources: list[dict] | None = None,
        stages: list[str] | None = None,
        selected_tools: list[str] | None = None,
        replace_last_assistant: bool = False,
        status: str = MESSAGE_STATUS_OK,
        error_code: str | None = None,
    ) -> None:
        now = datetime.utcnow()
        async with self._session() as session:
            assistant_at = await self.messages.write_turn(
                session,
                notebook_id=uuid.UUID(str(notebook_id)),
                answer=answer,
                user_message=user_message,
                user_file_ids=user_file_ids,
                sources=sources,
                stages=stages,
                selected_tools=selected_tools,
                replace_last_assistant=replace_last_assistant,
                status=status,
                error_code=error_code,
                now=now,
            )
            await self.notebooks.touch_last_message_at(
                session, uuid.UUID(str(notebook_id)), assistant_at
            )

        logger.info("chat_turn_written", notebook_id=str(notebook_id))

    async def write_run(
        self,
        *,
        notebook_id: str,
        status: str,
        attempt_no: int = 1,
        step_count: int = 1,
        message_id: str | None = None,
        error_code: str | None = None,
        first_token_ms: int | None = None,
        total_ms: int | None = None,
        frame_count: int | None = None,
    ) -> None:
        now = datetime.utcnow()
        async with self._session() as session:
            await self.messages.record_run(
                session,
                notebook_id=uuid.UUID(str(notebook_id)),
                status=status,
                error_code=error_code,
                attempt_no=attempt_no,
                step_count=step_count,
                message_id=uuid.UUID(str(message_id)) if message_id else None,
                first_token_ms=first_token_ms,
                total_ms=total_ms,
                frame_count=frame_count,
                now=now,
            )
        logger.info(
            "generation_run_written",
            notebook_id=str(notebook_id),
            status=status,
        )


def _as_uuid(value) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError):
        return None


default_repository = ChatRepository()




def estimate_tokens(text: str) -> int:
    if not text:
        return 0
    cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    others = len(text) - cjk
    return cjk + max(0, others) // 4 + MESSAGE_TOKEN_OVERHEAD


def select_recent(
    history: list[dict],
    *,
    max_tokens: int | None = None,
    min_messages: int | None = None,
) -> list[dict]:
    if not history:
        return []

    settings = get_settings()
    budget = settings.chat_history_max_tokens if max_tokens is None else max_tokens
    floor = settings.chat_history_min_messages if min_messages is None else min_messages
    floor = min(floor, len(history))

    selected: list[dict] = []
    used = 0
    for row in reversed(history):
        cost = estimate_tokens(row.get("content") or "")
        if len(selected) >= floor and used + cost > budget:
            break
        selected.append(row)
        used += cost

    selected.reverse()
    return selected


def select_for_model(history: Iterable[dict]) -> list[dict]:
    return [
        row
        for row in history
        if (row.get("status") or MESSAGE_STATUS_OK) == MESSAGE_STATUS_OK
    ]


def _iso(value) -> str | None:
    return to_iso(value)




async def load_history(
    notebook_id: str,
    user_id: str,
    *,
    repository: ChatRepository | None = None,
    notebooks: NotebookService | None = None,
) -> list[dict]:
    repo = repository or default_repository
    notebooks = notebooks or notebook_service
    notebook = await notebooks.require_notebook(notebook_id, user_id)

    rows = await repo.load_messages(notebook["notebook_id"])
    return [
        {
            "role": row["role"],
            "content": row["content"],
            "created_at": _iso(row.get("created_at")),
            "sources": row.get("sources"),
            "stages": row.get("stages"),
            "selected_tools": row.get("selected_tools"),
            "file_ids": row.get("file_ids") or None,
            "status": row.get("status") or MESSAGE_STATUS_OK,
            "error_code": row.get("error_code"),
        }
        for row in rows
    ]




async def prepare(
    turn: ChatTurn,
    *,
    repository: ChatRepository | None = None,
    notebooks: NotebookService | None = None,
    preferences: PreferenceStore | None = None,
    override_snapshot: str | None = None,
) -> PreparedTurn:
    repo = repository or default_repository
    notebooks = notebooks or notebook_service
    store = preferences or default_preference_store

    notebook = await notebooks.require_notebook(turn.notebook_id, turn.user_id)
    notebook_id = notebook["notebook_id"]
    file_ids = await _resolve_file_scope(repo, notebook_id, turn.user_id, turn.file_ids)

    if turn.regenerate:
        history, replace_last_assistant, question = await _regenerate_context(
            repo, notebook_id
        )
        turn = replace(turn, message=question)
    else:
        history = await repo.load_messages(notebook_id)
        replace_last_assistant = False

    selected = select_recent(select_for_model(history))

    if override_snapshot is not None:
        snapshot = override_snapshot
    else:
        try:
            snapshot = await store.load(turn.user_id)
        except Exception as exc:
            logger.warning(
                "preference_snapshot_failed", error=str(exc), user_id=turn.user_id
            )
            snapshot = ""

    prepared_turn = replace(turn, notebook_id=notebook_id)
    logger.info(
        "chat_turn_prepared",
        notebook_id=notebook_id,
        regenerate=turn.regenerate,
        history_total=len(history),
        history_used=len(selected),
        file_scope=len(file_ids) if file_ids else None,
    )
    return PreparedTurn(
        turn=prepared_turn,
        notebook_id=notebook_id,
        history=selected,
        replace_last_assistant=replace_last_assistant,
        preference_snapshot=snapshot,
        file_ids=file_ids,
    )


async def _resolve_file_scope(
    repo: ChatRepository,
    notebook_id: str,
    user_id: str,
    file_ids: list[str] | None,
) -> list[str] | None:
    wanted = list(dict.fromkeys(str(file_id) for file_id in (file_ids or [])))
    if not wanted:
        return None

    allowed = set(await repo.eligible_file_ids(notebook_id, user_id, wanted))
    if any(file_id not in allowed for file_id in wanted):
        raise NotFoundException("资料不存在")
    return wanted


async def _regenerate_context(
    repo: ChatRepository, notebook_id: str
) -> tuple[list[dict], bool, str]:
    rows = await repo.load_messages(notebook_id)
    last_user = next(
        (index for index in range(len(rows) - 1, -1, -1) if rows[index]["role"] == "user"),
        None,
    )
    if last_user is None:
        raise ValidationError("这个笔记本还没有可重新生成的提问")
    trailing = rows[last_user + 1 :]
    return (
        select_for_model(rows[:last_user]),
        bool(trailing) and trailing[-1]["role"] == "assistant",
        rows[last_user]["content"],
    )


def _history_messages(history: Iterable[dict]) -> list:
    messages = []
    for row in history:
        content = row.get("content") or ""
        if row.get("role") == "assistant":
            messages.append(AIMessage(content=content))
        else:
            messages.append(HumanMessage(content=content))
    return messages


def _initial_state(prepared: PreparedTurn) -> AgentState:
    turn = prepared.turn
    return {
        "user_id": turn.user_id,
        "notebook_id": prepared.notebook_id,
        "learning_path": turn.learning_path,
        "messages": [*_history_messages(prepared.history), HumanMessage(content=turn.message)],
        "retrieved_context": [],
        "knowledge_points": [],
        "understanding_gaps": [],
        "exam_points": [],
        "selected_tools": [],
        "tool_results": [],
        "preference_snapshot": prepared.preference_snapshot,
        "file_ids": prepared.file_ids,
        "final_response": "",
        "retry_count": 0,
        "pending_tool_calls": [],
        "tool_messages": [],
        "search_count": 0,
        "exam_files": [],
        "tool_rounds": 0,
        "force_final": False,
        "draft_text": "",
        "invalid_citations": [],
    }


async def stream_events(
    prepared: PreparedTurn,
    *,
    graph=None,
    repository: ChatRepository | None = None,
    scheduler=None,
) -> AsyncIterator[dict]:
    graph = default_graph if graph is None else graph
    repo = repository or default_repository
    scheduler = default_scheduler if scheduler is None else scheduler

    turn = prepared.turn

    def turn_fields() -> dict:
        return {
            "notebook_id": prepared.notebook_id,
            "user_message": None if turn.regenerate else turn.message,
            "user_file_ids": prepared.file_ids,
            "replace_last_assistant": prepared.replace_last_assistant,
        }

    def message_fields(
        *,
        answer: str,
        sources: list[dict],
        stages: list[str],
        selected_tools: list[str],
    ) -> dict:
        return {
            "answer": answer,
            "sources": sources,
            "stages": stages,
            "selected_tools": selected_tools,
        }

    def write_args(outcome: TurnOutcome) -> dict:
        return {
            **turn_fields(),
            **message_fields(
                answer=outcome.answer,
                sources=outcome.sources,
                stages=outcome.stages,
                selected_tools=outcome.final_state.get("selected_tools", []),
            ),
        }

    def interrupt_args(outcome: TurnOutcome) -> dict | None:
        if turn.regenerate and prepared.replace_last_assistant:
            return None
        return {
            **turn_fields(),
            **message_fields(
                answer=outcome.answer.strip() or "生成已中断",
                sources=outcome.sources,
                stages=outcome.stages,
                selected_tools=outcome.final_state.get("selected_tools", []),
            ),
            "status": MESSAGE_STATUS_INTERRUPTED,
            "error_code": ERROR_CODE_CANCELLED,
        }

    def fail_args(exc: Exception, outcome: TurnOutcome) -> dict | None:
        if turn.regenerate and prepared.replace_last_assistant:
            return None
        code = error_code_for(exc)
        return {
            **turn_fields(),
            **message_fields(
                answer=failure_message(exc),
                sources=outcome.sources,
                stages=outcome.stages,
                selected_tools=outcome.final_state.get("selected_tools", []),
            ),
            "status": MESSAGE_STATUS_FAILED,
            "error_code": code,
        }

    runner = TurnRunner(graph, repo)
    stream = runner.run(
        prepared,
        state_builder=_initial_state,
        persist=write_args,
        fail=fail_args,
        interrupt=interrupt_args,
    )
    try:
        async for event in stream:
            yield event

        try:
            scheduler.on_turn_completed(turn.user_id, prepared.notebook_id)
        except Exception as exc:
            logger.warning(
                "prefs_review_schedule_failed", error=str(exc), user_id=turn.user_id
            )
    finally:
        await stream.aclose()


async def run(
    turn: ChatTurn,
    *,
    graph=None,
    repository: ChatRepository | None = None,
    notebooks: NotebookService | None = None,
    preferences: PreferenceStore | None = None,
    scheduler=None,
) -> ChatResult:
    prepared = await prepare(
        turn, repository=repository, notebooks=notebooks, preferences=preferences
    )

    text_parts: list[str] = []
    sources: list[dict] = []
    done: dict = {}

    async for event in stream_events(
        prepared, graph=graph, repository=repository, scheduler=scheduler
    ):
        kind = event.get("type")
        if kind == "token":
            text_parts.append(event.get("text", ""))
        elif kind == "sources":
            sources = event.get("sources", [])
        elif kind == "done":
            done = event

    return ChatResult(
        notebook_id=prepared.notebook_id,
        response="".join(text_parts),
        knowledge_points=done.get("knowledge_points", []),
        selected_tools=done.get("selected_tools", []),
        sources=sources,
    )


class _ChatMessageSource:
    def __init__(self) -> None:
        self._repository = MessageRepository()

    async def notebook_messages(self, *, notebook_id, user_id) -> list[dict]:
        from storage.database import get_session

        async with get_session() as session:
            return await self._repository.notebook_messages_for_owner(
                session, notebook_id=uuid.UUID(str(notebook_id)), user_id=user_id
            )


register_message_source(_ChatMessageSource())
