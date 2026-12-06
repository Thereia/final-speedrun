
from __future__ import annotations

import asyncio
import json
import threading
import time
import uuid
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from conftest import requires_db, unique_user
from notebook_test_utils import cleanup_user, execute, make_db
from modules.quiz import generation as module
from modules.notebook.service import NotebookService
from modules.quiz.generation import QuizGenerationService
from modules.quiz.set_service import QuizSetService




@asynccontextmanager
async def _bounded_pool(pool_size: int):
    """一个带**小连接池**的 session 工厂（语义与 storage.database.get_session 一致）。

    造它的唯一理由：`make_db` 用 NullPool，连接不设上限，测不出「池被占满」。
    """
    from config import get_settings

    engine = create_async_engine(
        get_settings().database_url,
        pool_size=pool_size,
        max_overflow=0,
        pool_timeout=5,
    )
    maker = async_sessionmaker(engine, expire_on_commit=False)

    @asynccontextmanager
    async def session_factory():
        async with maker() as session:
            try:
                yield session
                await session.commit()
            except BaseException:
                await session.rollback()
                raise

    try:
        yield engine, session_factory
    finally:
        await engine.dispose()


def _quiz_payload(index: int) -> str:
    return json.dumps(
        {
            "question": f"第 {index} 题：LR(1) 项目集的闭包如何计算？",
            "correct_answer": "对点后为非终结符的项目加入其产生式的新项目",
            "options": ["A) 直接照抄", "B) 加入产生式的新项目", "C) 求交集"],
            "explanation": "闭包按 FOLLOW 集的思路扩展。",
        },
        ensure_ascii=False,
    )


class _BlockingChat:

    def __init__(self) -> None:
        self.release = threading.Event()
        self.calls = 0
        self._lock = threading.Lock()

    def text_with_finish_reason(
        self, messages, *, session_id=None, temperature=None, max_tokens=None,
        deadline_at=None, stage=None
    ):
        with self._lock:
            self.calls += 1
            index = self.calls
        self.release.wait(30)
        return _quiz_payload(index), "stop"


class _SignallingChat:

    def __init__(self) -> None:
        self.entered = threading.Event()
        self.go = threading.Event()
        self.calls = 0
        self._lock = threading.Lock()

    def text_with_finish_reason(
        self, messages, *, session_id=None, temperature=None, max_tokens=None,
        deadline_at=None, stage=None
    ):
        with self._lock:
            self.calls += 1
            index = self.calls
        self.entered.set()
        self.go.wait(30)
        return _quiz_payload(index), "stop"


async def _plain_query(session_factory) -> int:
    async with session_factory() as session:
        return (await session.execute(text("SELECT 1"))).scalar_one()


async def _new_set(factory, user: str, requested_count: int = 3) -> tuple[str, int]:
    notebook_id = (
        await NotebookService(session_factory=factory).create(
            user_id=user, title="事务外调用"
        )
    )["notebook_id"]
    sets = QuizSetService(session_factory=factory)
    created = await sets.create(
        notebook_id=notebook_id,
        user_id=user,
        requested_count=requested_count,
    )
    claim = await sets.claim(
        created["id"], owner="test:1:aaaaaaaa", lease_seconds=60, auto_retry_limit=1
    )
    assert claim is not None, "这张卡本该可认领"
    return created["id"], claim["lease_token"]


async def _wait_for(predicate, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        await asyncio.sleep(0.02)
    return predicate()




@requires_db
@pytest.mark.asyncio
async def test_concurrent_generation_does_not_starve_the_pool(monkeypatch):
    """池只有 2 条、起了 3 个生成：普通查询仍必须 1 秒内返回。

    改前：每个生成从「确认套卡」到「commit」一直持着连接，第 3 个生成与普通查询
    一起排队，普通查询只能等到 pool_timeout（这里 5s）——用户侧表现就是整站卡死。
    """
    user = unique_user("t_r1_pool")
    chat = _BlockingChat()
    async with _bounded_pool(pool_size=2) as (engine, factory):
        tasks: list[asyncio.Task] = []
        try:
            set_id, lease_token = await _new_set(factory, user)

            monkeypatch.setattr(module, "get_chat_client", lambda: chat)
            service = QuizGenerationService(session_factory=factory)

            tasks = [
                asyncio.ensure_future(
                    service.generate_quiz_with_verification(
                        set_id=set_id,
                        slot=index,
                        lease_token=lease_token,
                    )
                )
                for index in range(3)
            ]
            all_in_llm = await _wait_for(lambda: chat.calls >= 3, timeout=3)

            try:
                value = await asyncio.wait_for(_plain_query(factory), timeout=1.0)
            except (TimeoutError, asyncio.TimeoutError):
                pytest.fail(
                    "生成在飞时普通查询 1s 内拿不到连接："
                    f"checkedout={engine.pool.checkedout()}，"
                    f"进入 LLM 的生成数={chat.calls}/3（all_in_llm={all_in_llm}）"
                )
            assert value == 1
        finally:
            chat.release.set()
            if tasks:
                await asyncio.wait_for(
                    asyncio.gather(*tasks, return_exceptions=True), timeout=30
                )
            async with make_db() as cleanup:
                await cleanup_user(cleanup, user)




@requires_db
@pytest.mark.asyncio
async def test_no_connection_is_held_while_the_llm_runs(monkeypatch):
    """LLM 挂起期间 checkedout 必须是 0，另一个会话能立刻查库。

    池只有 1 条：只要生成还攥着连接，这条断言就不可能过。
    """
    user = unique_user("t_r1_hold")
    chat = _BlockingChat()
    async with _bounded_pool(pool_size=1) as (engine, factory):
        tasks: list[asyncio.Task] = []
        try:
            set_id, lease_token = await _new_set(factory, user, requested_count=1)

            monkeypatch.setattr(module, "get_chat_client", lambda: chat)
            service = QuizGenerationService(session_factory=factory)

            tasks = [
                asyncio.ensure_future(
                    service.generate_quiz_with_verification(
                        set_id=set_id,
                        slot=0,
                        lease_token=lease_token,
                    )
                )
            ]
            assert await _wait_for(lambda: chat.calls >= 1, timeout=10), (
                "生成没有走到 LLM 调用"
            )

            assert engine.pool.checkedout() == 0, (
                f"LLM 调用期间仍有 {engine.pool.checkedout()} 条连接被占住"
            )
            started = time.monotonic()
            assert await asyncio.wait_for(_plain_query(factory), timeout=2.0) == 1
            assert time.monotonic() - started < 1.0

            chat.release.set()
            await asyncio.wait_for(asyncio.gather(*tasks), timeout=30)
            assert engine.pool.checkedout() == 0
        finally:
            chat.release.set()
            if tasks:
                await asyncio.wait_for(
                    asyncio.gather(*tasks, return_exceptions=True), timeout=30
                )
            async with make_db() as cleanup:
                await cleanup_user(cleanup, user)




@requires_db
@pytest.mark.asyncio
async def test_deleting_the_set_midway_is_a_404_without_retry(monkeypatch):
    """生成途中套卡被删 → NotFoundException（404），不是 422/500，且不重试。

    改前：整个生成在一个事务里，`quizzes.set_id` 外键违例被 `except Exception`
    接住、按「生成失败」重试三次，最后抛 ValidationError（422）——用户看到的是
    「参数错误」，而且白烧了三次额度。
    """
    from exceptions import NotFoundException

    user = unique_user("t_r1_deleted")
    chat = _SignallingChat()
    async with make_db() as db:
        try:
            notebook_id = (
                await NotebookService(session_factory=db).create(
                    user_id=user, title="途中删卡"
                )
            )["notebook_id"]
            sets = QuizSetService(session_factory=db)
            created = await sets.create(
                notebook_id=notebook_id,
                user_id=user,
                requested_count=1,
            )
            set_id = created["id"]
            claim = await sets.claim(
                set_id, owner="test:1:aaaaaaaa", lease_seconds=60, auto_retry_limit=1
            )
            assert claim is not None, "这张卡本该可认领"

            monkeypatch.setattr(module, "get_chat_client", lambda: chat)
            service = QuizGenerationService(session_factory=db)

            task = asyncio.ensure_future(
                service.generate_quiz_with_verification(
                    set_id=set_id,
                    slot=0,
                    lease_token=claim["lease_token"],
                )
            )
            assert await asyncio.to_thread(chat.entered.wait, 10), "生成没有走到 LLM"
            await execute(
                db, "DELETE FROM quiz_sets WHERE id = :id", {"id": uuid.UUID(set_id)}
            )
            chat.go.set()

            with pytest.raises(NotFoundException) as raised:
                await asyncio.wait_for(task, timeout=60)

            assert "试题集不存在" in str(raised.value.detail)
            assert chat.calls == 1
        finally:
            chat.go.set()
            async with make_db() as cleanup:
                await cleanup_user(cleanup, user)
