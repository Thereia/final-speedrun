
import asyncio
import uuid
from datetime import datetime, timedelta

import pytest

from modules.preference.scheduler import ReviewScheduler
from modules.preference.store import PreferenceCursor

pytestmark = pytest.mark.unit


class _Reader:

    def __init__(self, messages: list[dict]) -> None:
        self.messages = messages
        self.calls = 0

    async def messages_after(self, user_id, notebook_id, cursor):
        self.calls += 1
        messages = self.messages
        if cursor is not None:
            bound = (cursor.created_at, cursor.message_id)
            messages = [
                row
                for row in messages
                if (row["created_at"], row["id"]) > bound
            ]
        return [dict(row) for row in messages]


class _Store:
    def __init__(self, current: str = "", cursor=None, commit_result: bool = True) -> None:
        self.current = current
        self.cursor_value = cursor
        self.commit_result = commit_result
        self.loads = 0
        self.commits: list[dict] = []

    async def load(self, user_id):
        self.loads += 1
        return self.current

    async def cursor(self, user_id, notebook_id):
        return self.cursor_value

    async def commit(
        self, user_id, notebook_id, content, through_message_id, through_created_at
    ):
        if not self.commit_result:
            return False
        self.current = content
        self.cursor_value = PreferenceCursor(
            message_id=str(through_message_id), created_at=through_created_at
        )
        self.commits.append(
            {
                "user_id": user_id,
                "notebook_id": notebook_id,
                "content": content,
                "message_id": str(through_message_id),
                "created_at": through_created_at,
            }
        )
        return True


class _Reviewer:
    def __init__(self, result: str | None = "- 新偏好", error: Exception | None = None):
        self.result = result
        self.error = error
        self.calls: list[dict] = []

    def review(self, current_markdown, window_messages, *, session_id=None):
        self.calls.append(
            {
                "current": current_markdown,
                "window": list(window_messages),
                "session_id": session_id,
            }
        )
        if self.error is not None:
            raise self.error
        return self.result


def _message(role: str, content: str, minute: int) -> dict:
    return {
        "id": str(uuid.uuid4()),
        "role": role,
        "content": content,
        "created_at": datetime(2026, 1, 1, 12, 0) + timedelta(minutes=minute),
    }


def _turn_pairs(count: int) -> list[dict]:
    messages: list[dict] = []
    for index in range(count):
        messages.append(_message("user", f"第 {index} 问", index * 2))
        messages.append(_message("assistant", f"第 {index} 答", index * 2 + 1))
    return messages


def _scheduler(messages, store=None, reviewer=None) -> tuple[ReviewScheduler, _Store, _Reviewer, _Reader]:
    store = store or _Store()
    reviewer = reviewer or _Reviewer()
    reader = _Reader(messages)
    return ReviewScheduler(store=store, reviewer=reviewer, reader=reader), store, reviewer, reader


async def _run(scheduler, user="alice", notebook=None) -> None:
    task = scheduler.on_turn_completed(user, notebook or str(uuid.uuid4()))
    assert task is not None, "调度器必须给出后台任务（调用方不 await）"
    await task




@pytest.mark.asyncio
async def test_five_user_messages_do_not_trigger_review():
    scheduler, store, reviewer, _ = _scheduler(_turn_pairs(5))

    await _run(scheduler)

    assert reviewer.calls == []
    assert store.commits == []


@pytest.mark.asyncio
async def test_six_user_messages_trigger_exactly_one_review():
    messages = _turn_pairs(6)
    scheduler, store, reviewer, _ = _scheduler(messages)

    await _run(scheduler, notebook="nb-1")

    assert len(reviewer.calls) == 1
    assert reviewer.calls[0]["session_id"] == "prefs-review:nb-1"
    assert len(store.commits) == 1
    assert store.commits[0]["notebook_id"] == "nb-1"
    assert store.commits[0]["content"] == "- 新偏好"
    assert [m["id"] for m in reviewer.calls[0]["window"]] == [
        m["id"] for m in messages
    ]
    assert store.commits[0]["message_id"] == messages[-1]["id"]


@pytest.mark.asyncio
async def test_no_messages_after_cursor_means_no_review():
    scheduler, store, reviewer, _ = _scheduler([], store=_Store())

    await _run(scheduler)

    assert reviewer.calls == []
    assert store.commits == []


@pytest.mark.asyncio
async def test_maybe_review_on_open_uses_the_same_due_rule():
    scheduler, store, reviewer, _ = _scheduler(_turn_pairs(6))

    task = scheduler.maybe_review_on_open("alice", "nb-open")
    assert task is not None
    await task

    assert len(reviewer.calls) == 1
    assert store.commits[0]["notebook_id"] == "nb-open"




@pytest.mark.asyncio
async def test_window_stops_at_char_budget_and_cursor_follows_last_fed():
    messages = _turn_pairs(6)
    for index, message in enumerate(messages):
        message["content"] = ("问" if message["role"] == "user" else "答") * 1000
        message["created_at"] = datetime(2026, 1, 1, 12, 0) + timedelta(minutes=index)

    scheduler, store, reviewer, _ = _scheduler(
        messages, store=_Store(), reviewer=_Reviewer()
    )

    await _run(scheduler)

    assert len(reviewer.calls) == 1
    fed = reviewer.calls[0]["window"]
    assert len(fed) == 8, "预算没有截断"
    assert sum(len(m["content"]) for m in fed) == 8000
    assert store.commits[0]["message_id"] == fed[-1]["id"]
    assert store.commits[0]["message_id"] != messages[-1]["id"]




@pytest.mark.asyncio
async def test_reviewer_none_does_not_commit():
    scheduler, store, reviewer, _ = _scheduler(
        _turn_pairs(6), reviewer=_Reviewer(result=None)
    )

    await _run(scheduler)

    assert len(reviewer.calls) == 1
    assert store.commits == []


@pytest.mark.asyncio
async def test_reviewer_exception_is_swallowed():
    scheduler, store, reviewer, _ = _scheduler(
        _turn_pairs(6), reviewer=_Reviewer(error=TimeoutError("boom"))
    )

    await _run(scheduler)

    assert store.commits == []


@pytest.mark.asyncio
async def test_same_notebook_reviews_once_under_concurrency():
    """同一本笔记本并发触发：单本锁互斥，先进的那个推进游标后第二个不再复盘。"""
    scheduler, store, reviewer, _ = _scheduler(_turn_pairs(6))
    notebook_id = "nb-concurrent"

    first = scheduler.on_turn_completed("alice", notebook_id)
    second = scheduler.on_turn_completed("alice", notebook_id)
    await asyncio.gather(first, second)

    assert len(reviewer.calls) == 1
    assert reviewer.calls[0]["session_id"] == "prefs-review:nb-concurrent"
    assert len(store.commits) == 1
