"""套卡的认领 + 租约 + 收敛：回收、收尾、心跳、条件写（真实 PostgreSQL）。

这里的每条断言都是**外观可观测量**（库里的 status / owner / 计数 / 日志），不是
「某个内部方法被调了几次」。参数一律按比例缩小：`lease_seconds=2`，于是
心跳 0.5s、收敛 1s，整条用例不到十秒，CI 里不必等 90 秒。

LLM 全在进程内替掉（`_StubGeneration`，与 `test_quiz_set_worker.py` 同形），
一条网络请求都不发。
"""

from __future__ import annotations

import asyncio
import contextlib
import uuid

import pytest

from domain import (
    QUIZ_SET_FAILED,
    QUIZ_SET_INTERRUPTED,
    QUIZ_SET_PARTIAL,
    QUIZ_SET_PENDING,
    QUIZ_SET_RUNNING,
    QUIZ_SET_TRANSITIONS,
)
from notebook_test_utils import (
    cleanup_user,
    execute,
    fetch_all,
    make_db,
    requires_db,
    unique_user,
)


@pytest.mark.unit
def test_domain_covers_reclaim_edges():
    """回收产出的两条迁移边必须都在迁移表里，否则回收只能做「判死」。

    `reclaim_expired()` 直接写 status（不经过 transition），所以这张表是它唯一的
    「合法性检查」。少一条边，worker 会把库里写进一个状态机不认的状态。
    """
    assert (QUIZ_SET_RUNNING, QUIZ_SET_PENDING) in QUIZ_SET_TRANSITIONS
    assert (QUIZ_SET_RUNNING, QUIZ_SET_INTERRUPTED) in QUIZ_SET_TRANSITIONS


async def _fetch_one(db, sql: str, params: dict | None = None):
    return (await fetch_all(db, sql, params))[0]


async def _notebook(db, user: str) -> str:
    from services.notebook_service import NotebookService

    return (
        await NotebookService(session_factory=db).create(
            user_id=user, title="租约"
        )
    )["notebook_id"]


async def _set(db, sets, notebook_id: str, user: str, **kwargs) -> str:
    created = await sets.create(
        notebook_id=notebook_id,
        user_id=user,
        requested_count=kwargs.pop("requested_count", 1),
        difficulty=kwargs.pop("difficulty", "medium"),
        **kwargs,
    )
    return created["id"]


async def _status(db, set_id: str) -> str:
    row = await _fetch_one(
        db, "SELECT status FROM quiz_sets WHERE id = :id", {"id": uuid.UUID(set_id)}
    )
    return row["status"]


async def _claim(sets, set_id: str, owner: str = "test:1:aaaaaaaa") -> int:
    """测试用认领助手：拿到令牌，避免每处都写五个参数。"""
    claim = await sets.claim(
        set_id, owner=owner, lease_seconds=60, auto_retry_limit=1
    )
    assert claim is not None, "这张卡本该可认领"
    return claim["lease_token"]
