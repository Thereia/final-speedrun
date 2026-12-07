
import json
import time
from typing import Any, Iterator

import httpx
from openai import OpenAI

from infra.llm import policy

CHAT_TIMEOUT = httpx.Timeout(300.0, connect=8.0)


def _make_http_client() -> httpx.Client:
    return httpx.Client(trust_env=False, timeout=CHAT_TIMEOUT)


def _expect_message(response: Any) -> None:
    choices = getattr(response, "choices", None)
    if not choices:
        raise ValueError("上游返回的 choices 为空")
    message = getattr(choices[0], "message", None)
    if getattr(message, "content", None) is None:
        raise ValueError("上游返回的正文为 None")


def _iter_events(response: Any) -> Iterator[tuple[str, object]]:
    calls: dict[int, dict[str, str]] = {}
    for chunk in response:
        if not chunk.choices:
            continue
        delta = chunk.choices[0].delta
        text = getattr(delta, "content", None)
        if text:
            yield "text", text
        for tc in getattr(delta, "tool_calls", None) or []:
            index = getattr(tc, "index", 0) or 0
            acc = calls.setdefault(index, {"id": "", "name": "", "arguments": ""})
            if getattr(tc, "id", None):
                acc["id"] = tc.id
            fn = getattr(tc, "function", None)
            if fn is not None:
                if getattr(fn, "name", None):
                    acc["name"] = fn.name
                if getattr(fn, "arguments", None):
                    acc["arguments"] += fn.arguments
    if calls:
        yield "tool_calls", [calls[i] for i in sorted(calls)]


class ChatClient:

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        session_header: str | None = None,
        default_headers: dict[str, str] | None = None,
        http_client: httpx.Client | None = None,
    ) -> None:
        self._model = model
        self._session_header = session_header or None
        self._client = OpenAI(
            base_url=base_url,
            api_key=api_key,
            default_headers=default_headers or None,
            http_client=http_client or _make_http_client(),
            max_retries=0,
        )

    def _session_headers(self, session_id: str | None) -> dict[str, str] | None:
        if session_id and self._session_header:
            return {self._session_header: session_id}
        return None

    def _request(
        self,
        *,
        deadline_at: float,
        stage: str,
        validate: Any = None,
        **payload: Any,
    ) -> Any:

        def attempt() -> Any:
            return self._client.chat.completions.create(
                **payload,
                timeout=max(1.0, deadline_at - time.monotonic()),
            )

        return policy.call_with_policy(
            attempt, deadline_at=deadline_at, stage=stage, validate=validate
        )

    def text(
        self,
        messages: list,
        *,
        session_id: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        deadline_at: float,
        stage: str,
    ) -> str:
        content, _finish_reason = self.text_with_finish_reason(
            messages,
            session_id=session_id,
            temperature=temperature,
            max_tokens=max_tokens,
            deadline_at=deadline_at,
            stage=stage,
        )
        return content

    def text_with_finish_reason(
        self,
        messages: list,
        *,
        session_id: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        deadline_at: float,
        stage: str,
    ) -> tuple[str, str | None]:
        sampling: dict[str, Any] = {}
        if temperature is not None:
            sampling["temperature"] = temperature
        if max_tokens is not None:
            sampling["max_tokens"] = max_tokens
        response = self._request(
            model=self._model,
            messages=messages,
            extra_headers=self._session_headers(session_id),
            **sampling,
            deadline_at=deadline_at,
            stage=stage,
            validate=_expect_message,
        )
        choice = response.choices[0]
        return choice.message.content, getattr(choice, "finish_reason", None)

    def stream_with_tools(
        self,
        messages: list,
        tools: list[dict],
        *,
        session_id: str | None = None,
        deadline_at: float,
        first_token_deadline_at: float | None = None,
        stage: str,
    ) -> Iterator[tuple[str, object]]:
        first_deadline = (
            deadline_at
            if first_token_deadline_at is None
            else min(first_token_deadline_at, deadline_at)
        )

        started_at = time.monotonic()
        attempts = 0

        def open_and_pull_first() -> tuple[Iterator[tuple[str, object]], tuple[str, object] | None]:
            nonlocal attempts
            attempts += 1
            response = self._client.chat.completions.create(
                model=self._model,
                messages=messages,
                stream=True,
                tools=tools,
                extra_headers=self._session_headers(session_id),
                timeout=max(1.0, deadline_at - time.monotonic()),
            )
            iterator = _iter_events(response)
            for event in iterator:
                return iterator, event
            return iterator, None

        iterator, first = policy.call_with_policy(
            open_and_pull_first, deadline_at=first_deadline, stage=stage
        )

        outcome = "ok"
        try:
            if first is not None:
                yield first
            yield from iterator
        except Exception as exc:  # noqa: BLE001 —— 首字之后没有第二次机会
            outcome = "error"
            policy.translate(exc, stage=stage, attempts=attempts)
        except BaseException:
            outcome = "closed"
            raise
        finally:
            policy.observe_span(
                stage=stage,
                started_at=started_at,
                outcome=outcome,
                attempts=attempts,
                deadline_at=deadline_at,
            )

    def json(
        self,
        messages: list | str,
        *,
        session_id: str | None = None,
        deadline_at: float,
        stage: str,
    ) -> dict[str, Any]:
        if isinstance(messages, str):
            messages = [{"role": "user", "content": messages}]
        response = self._request(
            model=self._model,
            messages=messages,
            response_format={"type": "json_object"},
            extra_headers=self._session_headers(session_id),
            deadline_at=deadline_at,
            stage=stage,
            validate=_expect_message,
        )
        return json.loads(response.choices[0].message.content)
