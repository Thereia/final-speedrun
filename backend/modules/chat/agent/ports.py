
from __future__ import annotations

from typing import Any, AsyncIterator, Protocol

from domain import MESSAGE_STATUS_OK


class TurnExecutor(Protocol):

    def astream(
        self,
        state: dict[str, Any],
        *,
        stream_mode: list[str] | str | None = ...,
    ) -> AsyncIterator[tuple[str, Any]]:
        ...


class TurnStore(Protocol):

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
        ...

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
        ...
