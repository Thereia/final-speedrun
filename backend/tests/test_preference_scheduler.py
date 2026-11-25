"""ReviewScheduler 的到期判断与窗口推进（内存替身，不连库/不调模型）。

接缝是 ``on_turn_completed`` / ``maybe_review_on_open``：调用方只负责「回答落库后
/ 打开笔记本时」叫一声，这里决定要不要复盘、喂哪段窗口、游标推到哪。

到期口径：游标之后的 ``role='user'`` 消息 ≥ 6 条。窗口口径：(created_at, id)
升序，字符预算 8000，游标只推进到**实际喂入**的最后一条——预算截断时不能把
没喂过的消息算作已复盘。
"""

import asyncio
import uuid
from datetime import datetime, timedelta

import pytest

from preferences.scheduler import ReviewScheduler
from preferences.store import PreferenceCursor

pytestmark = pytest.mark.unit


class _Reader:
    """内存窗口读取器：行为与真实实现一致（按游标过滤、按时间升序）。"""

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
    """count 轮问答（每轮 user + assistant），时间按顺序递增。"""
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


# --------------------------------------------------------------------------
# 到期判断
# --------------------------------------------------------------------------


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
    # provider 需要会话级请求头；复盘必须带按笔记本稳定的 session_id
    assert reviewer.calls[0]["session_id"] == "prefs-review:nb-1"
    assert len(store.commits) == 1
    assert store.commits[0]["notebook_id"] == "nb-1"
    assert store.commits[0]["content"] == "- 新偏好"
    # 窗口喂的是游标之后的全部消息；游标推到实际喂入的最后一条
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


# --------------------------------------------------------------------------
# 窗口预算：只推进到实际喂入处
# --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_window_stops_at_char_budget_and_cursor_follows_last_fed():
    messages = _turn_pairs(6)  # 6 条 user ≥ 6：到期成立
    # 每条 1000 字：预算 8000 只喂得下前 8 条，后面的不许算作已复盘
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


# --------------------------------------------------------------------------
# 失败与并发
# --------------------------------------------------------------------------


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

    await _run(scheduler)  # 不抛出来：后台任务失败只记日志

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
    # provider 需要会话级请求头；复盘必须带按笔记本稳定的 session_id
    assert reviewer.calls[0]["session_id"] == "prefs-review:nb-concurrent"
    assert len(store.commits) == 1
