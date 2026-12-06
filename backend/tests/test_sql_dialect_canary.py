
from __future__ import annotations

import uuid

import pytest
import pytest_asyncio
from sqlalchemy import event, select, text, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from storage import dialect
from storage.models import Base, Notebook, Quiz, QuizSet
from modules.quiz.set_repository import QuizSetRepository

PENDING = "pending"
RUNNING = "running"
CLAIMABLE = [PENDING, "failed"]


@pytest_asyncio.fixture
async def sqlite_session():
    """内存 SQLite + 把方言固定成 sqlite（导入时选择，测试里靠 reload）。"""
    from dialect_test_utils import sqlite_dialect

    with sqlite_dialect():
        engine = create_async_engine(
            "sqlite+aiosqlite://",
            poolclass=StaticPool,
            connect_args={"check_same_thread": False},
        )

        @event.listens_for(engine.sync_engine, "connect")
        def _fk(dbapi_connection, _record):
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

        from storage.sqlite_bind import install as install_sqlite_bind

        install_sqlite_bind(engine)

        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        maker = async_sessionmaker(engine, expire_on_commit=False)
        async with maker() as session:
            yield session
        await engine.dispose()


async def _seed_set(session, *, requested: int = 2, status: str = PENDING) -> QuizSet:
    notebook = Notebook(id=uuid.uuid4(), user_id="local", title="nb")
    session.add(notebook)
    quiz_set = QuizSet(
        id=uuid.uuid4(),
        notebook_id=notebook.id,
        user_id="local",
        title="s",
        source="material",
        requested_count=requested,
        status=status,
    )
    session.add(quiz_set)
    await session.commit()
    return quiz_set


def test_models_create_all_on_sqlite(sqlite_session):
    assert len(Base.metadata.tables) >= 20


@pytest.mark.asyncio
async def test_free_slots_reads_complement(sqlite_session):
    """空位 = `0…requested-1` 减去已有位置。原来那条 `generate_series` 已去掉。"""
    session = sqlite_session
    quiz_set = await _seed_set(session, requested=4)

    session.add(
        Quiz(
            id=uuid.uuid4(),
            set_id=quiz_set.id,
            slot=1,
            question="q",
            correct_answer="a",
            quiz_type="single_choice",
        )
    )
    await session.commit()

    repo = QuizSetRepository()
    assert await repo.free_slots(session, quiz_set.id) == [0, 2, 3]


@pytest.mark.asyncio
async def test_claim_renew_reclaim_loop(sqlite_session):
    """认领 → 续租 → 回收，在 SQLite 上闭环。

    这条覆盖的正是 SQLite 上最危险的一组语句：`UPDATE … FROM (SELECT … LIMIT 1)`、
    `RETURNING`、`now()` 片段、`interval` 片段、UUID 十六进制参数。
    """
    session = sqlite_session
    quiz_set = await _seed_set(session)

    repo = QuizSetRepository()
    claimed = await repo.claim_next(
        session,
        owner="host:1:abc",
        lease_seconds=60,
        auto_retry_limit=1,
        claimable=CLAIMABLE,
    )
    assert len(claimed) == 1
    assert str(claimed[0]["id"]) == str(quiz_set.id)
    token = int(claimed[0]["lease_token"])
    assert token >= 1

    renewed = await repo.renew_leases(
        session, owner="host:1:abc", set_ids=[quiz_set.id], lease_seconds=60
    )
    assert [str(x) for x in renewed] == [str(quiz_set.id)]

    await session.execute(
        update(QuizSet)
        .where(QuizSet.id == quiz_set.id)
        .values(lease_expires_at=None, status=RUNNING)
    )
    await session.commit()
    reclaimed = await repo.reclaim_expired(session, lease_seconds=60, limit=10)
    assert reclaimed, "租约为空的 running 必须被回收"
    set_id = quiz_set.id
    session.expire_all()
    row = (
        await session.execute(select(QuizSet).where(QuizSet.id == set_id))
    ).scalar_one()
    assert row.status == PENDING
    assert row.lease_reclaims == 1


@pytest.mark.asyncio
async def test_insert_slot_conflict_is_not_an_error(sqlite_session):
    """撞槽返回 None；回库判定要能说出是「这一位被占了」而不是丢租约。"""
    session = sqlite_session
    quiz_set = await _seed_set(session, requested=1, status=RUNNING)
    repo = QuizSetRepository()

    await session.execute(
        update(QuizSet)
        .where(QuizSet.id == quiz_set.id)
        .values(lease_token=1, lease_expires_at=text("datetime('now', '+60 seconds')"))
    )
    await session.commit()

    kwargs = dict(
        set_id=quiz_set.id,
        slot=0,
        lease_token=1,
        question="q",
        correct_answer="a",
        options=["a", "b"],
        quiz_type="single_choice",
        explanation=None,
        created_at=None,
        updated_at=None,
        source_chunk_ids=None,
        source_pages=None,
        source_file_id=None,
        knowledge_point_id=None,
    )
    import datetime as _dt

    kwargs["created_at"] = _dt.datetime.utcnow()
    kwargs["updated_at"] = _dt.datetime.utcnow()

    first = await repo.insert_slot(session, quiz_id=uuid.uuid4(), **kwargs)
    assert first is not None and int(first["slot"]) == 0

    second = await repo.insert_slot(session, quiz_id=uuid.uuid4(), **kwargs)
    assert second is None

    state = await repo.insert_state(session, set_id=quiz_set.id, slot=0)
    assert state is not None
    assert bool(state["slot_taken"]) is True
    assert bool(state["lease_alive"]) is True


@pytest.mark.asyncio
async def test_finish_satisfied_returns_the_finished_set(sqlite_session):
    """收尾那条 ``UPDATE … FROM`` 在 SQLite 上跑得通。

    这条 SQL 的 ``RETURNING`` 一度写了子查询的列 ``s.n``：PostgreSQL 允许，
    SQLite 报 ``no such column: n``。所以改成返回被更新的 ``generated_count``
    （SET 里刚写成 ``s.n``，值相同）。这条用例是那次回归的护栏。
    """
    session = sqlite_session
    quiz_set = await _seed_set(session, requested=1, status=RUNNING)

    await session.execute(
        update(QuizSet)
        .where(QuizSet.id == quiz_set.id)
        .values(lease_expires_at=None, generated_count=0)
    )
    session.add(
        Quiz(
            id=uuid.uuid4(),
            set_id=quiz_set.id,
            slot=0,
            question="q",
            correct_answer="a",
            quiz_type="single_choice",
        )
    )
    await session.commit()

    repo = QuizSetRepository()
    finished = await repo.finish_satisfied(session)

    assert [str(row["id"]) for row in finished] == [str(quiz_set.id)]
    assert int(finished[0]["generated_count"]) == 1
