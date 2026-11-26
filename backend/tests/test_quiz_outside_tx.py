"""出题管线：外部调用（LLM / GLM）不在数据库事务里。

接缝 = 连接池的 checkedout 计数与「另一个会话能不能立刻查库」，都是用户能观测到
的事实：点 20 张卡时对话会不会 500、或者整站卡住。

三条用例：

1. `test_concurrent_generation_does_not_starve_the_pool`（**改前红**）
   生成在飞的时候，另一个普通查询必须 1 秒内拿到连接。改前 `generate_quiz_with_
   verification` 从入口一直攥着连接调 LLM，池被占满后普通查询只能等 pool_timeout。
2. `test_no_connection_is_held_while_the_llm_runs`（改后契约）
   LLM 挂起期间 `checkedout` 必须是 0：外部调用的整段时间都不持有连接。
3. `test_deleting_the_set_midway_is_a_404_without_retry`（**改前红**）
   生成途中套卡被删 → 404「试题集不存在」，不是 422/500，也不该重试三次。

池的大小：施工单 §5.2 写的是「并发 25 > 池 20」，但生产配的是
`DATABASE_POOL_SIZE=20` + `DATABASE_MAX_OVERFLOW=10`（合计 30 条），25 个并发
占不满，那条断言在真配置下压根不会红。这里仍是同一台真库、同一个引擎参数，
只把池缩到 2 且 `max_overflow=0`（静态池就是全部），并发 3 个生成——同一个缺陷
（生成期间持连接）在更小的规模上确定性复现，断言一字未改。

LLM / GLM 全部替掉：不联网、不烧额度。
"""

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
from services import quiz_generation_service as module
from services.notebook_service import NotebookService
from services.quiz_generation_service import QuizGenerationService
from services.quiz_set_service import QuizSetService


# --------------------------------------------------------------------------
# 引擎 / 造数 / 替身
# --------------------------------------------------------------------------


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
    """每道题题干都不同：本题集要验的是连接，不是「重复题被查重挡住」。"""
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
    """挂起的问答客户端：每次调用先记账，再等用例放行。

    改前它挂在**事务里**，所以它一挂住，池里的连接就少一条——这正是要复现的场景。
    """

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
        # 用例断言完再放行；超时兜底，别把线程池永久占住
        self.release.wait(30)
        return _quiz_payload(index), "stop"


class _SignallingChat:
    """第一次被调用就举手（entered），然后等用例放行（go）：用来做「途中删卡」。"""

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


class _FakeVerdictChat:
    """难度校验替身：只实现 text()，一律判 medium（不联网）。"""

    def __init__(self, verdict: str = "medium") -> None:
        self._verdict = verdict

    def text(
        self,
        messages,
        *,
        session_id=None,
        temperature=None,
        max_tokens=None,
        deadline_at,
        stage,
    ):
        return self._verdict


async def _plain_query(session_factory) -> int:
    """一条与出题无关的普通查询（对话链路每一步都要它）。"""
    async with session_factory() as session:
        return (await session.execute(text("SELECT 1"))).scalar_one()


async def _new_set(factory, user: str, requested_count: int = 3) -> tuple[str, int]:
    """建一个笔记本 + 一张 running 的套卡（worker 抢到卡之后就是这个状态）。

    返回 `(set_id, lease_token)`：产物行写入要带「我还持有这张卡的租约」这个条件
    （R3），手工 `transition` 推成 running 的行没有租约，写不进去。
    """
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
        difficulty="medium",
    )
    claim = await sets.claim(
        created["id"], owner="test:1:aaaaaaaa", lease_seconds=60, auto_retry_limit=1
    )
    assert claim is not None, "这张卡本该可认领"
    return created["id"], claim["lease_token"]


async def _wait_for(predicate, timeout: float) -> bool:
    """轮询到 predicate() 为真或超时；返回是否等到。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        await asyncio.sleep(0.02)
    return predicate()


# --------------------------------------------------------------------------
# 1. 连接池压力（改前红）
# --------------------------------------------------------------------------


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
            monkeypatch.setattr(module, "_glm_verify_client", lambda: _FakeVerdictChat())
            service = QuizGenerationService(session_factory=factory)

            # 三个并发各占一个位置：同一位置会撞 ux_quizzes_set_slot，那时测的就不是
            # 连接池了
            tasks = [
                asyncio.ensure_future(
                    service.generate_quiz_with_verification(
                        set_id=set_id,
                        difficulty="medium",
                        slot=index,
                        lease_token=lease_token,
                    )
                )
                for index in range(3)
            ]
            # 等到三个生成都进了 LLM。改前第 3 个卡在等连接上，永远等不到 → 超时后
            # 继续往下走，由下面那条断言把问题暴露出来。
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


# --------------------------------------------------------------------------
# 2. 出题不持连接（改后契约）
# --------------------------------------------------------------------------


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
            monkeypatch.setattr(module, "_glm_verify_client", lambda: _FakeVerdictChat())
            service = QuizGenerationService(session_factory=factory)

            tasks = [
                asyncio.ensure_future(
                    service.generate_quiz_with_verification(
                        set_id=set_id,
                        difficulty="medium",
                        slot=0,
                        lease_token=lease_token,
                    )
                )
            ]
            assert await _wait_for(lambda: chat.calls >= 1, timeout=10), (
                "生成没有走到 LLM 调用"
            )

            # 外部调用正在进行：这时候一条连接都不该被这单生成占着
            assert engine.pool.checkedout() == 0, (
                f"LLM 调用期间仍有 {engine.pool.checkedout()} 条连接被占住"
            )
            started = time.monotonic()
            assert await asyncio.wait_for(_plain_query(factory), timeout=2.0) == 1
            assert time.monotonic() - started < 1.0

            chat.release.set()
            await asyncio.wait_for(asyncio.gather(*tasks), timeout=30)
            # 写完一条题之后连接也必须还回去
            assert engine.pool.checkedout() == 0
        finally:
            chat.release.set()
            if tasks:
                await asyncio.wait_for(
                    asyncio.gather(*tasks, return_exceptions=True), timeout=30
                )
            async with make_db() as cleanup:
                await cleanup_user(cleanup, user)


# --------------------------------------------------------------------------
# 3. 套卡中途被删（改前红）
# --------------------------------------------------------------------------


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
                difficulty="medium",
            )
            set_id = created["id"]
            claim = await sets.claim(
                set_id, owner="test:1:aaaaaaaa", lease_seconds=60, auto_retry_limit=1
            )
            assert claim is not None, "这张卡本该可认领"

            monkeypatch.setattr(module, "get_chat_client", lambda: chat)
            monkeypatch.setattr(module, "_glm_verify_client", lambda: _FakeVerdictChat())
            service = QuizGenerationService(session_factory=db)

            task = asyncio.ensure_future(
                service.generate_quiz_with_verification(
                    set_id=set_id,
                    difficulty="medium",
                    slot=0,
                    lease_token=claim["lease_token"],
                )
            )
            assert await asyncio.to_thread(chat.entered.wait, 10), "生成没有走到 LLM"
            # 生成已经开始（LLM 在飞），这时套卡被删
            await execute(
                db, "DELETE FROM quiz_sets WHERE id = :id", {"id": uuid.UUID(set_id)}
            )
            chat.go.set()

            with pytest.raises(NotFoundException) as raised:
                await asyncio.wait_for(task, timeout=60)

            assert "试题集不存在" in str(raised.value.detail)
            # 套卡都没了，重试三次没有任何意义：只调了一次 LLM
            assert chat.calls == 1
        finally:
            chat.go.set()
            async with make_db() as cleanup:
                await cleanup_user(cleanup, user)
