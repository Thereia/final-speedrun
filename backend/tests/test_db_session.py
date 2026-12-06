import asyncio

import pytest

import storage.database as db


class FakeSession:

    def __init__(self, raise_on_execute: BaseException | None = None) -> None:
        self.calls: list[str] = []
        self._raise = raise_on_execute

    async def __aenter__(self):
        self.calls.append("enter")
        return self

    async def __aexit__(self, exc_type, exc, tb):
        self.calls.append("exit")
        return False

    async def execute(self, *a, **kw):
        if self._raise is not None:
            raise self._raise
        self.calls.append("execute")

    async def commit(self):
        self.calls.append("commit")

    async def rollback(self):
        self.calls.append("rollback")

    async def close(self):
        self.calls.append("close")


def _install(monkeypatch, session: FakeSession) -> None:
    monkeypatch.setattr(db, "async_session_maker", lambda: session)


@pytest.mark.asyncio
async def test_cancellation_rolls_back_and_closes(monkeypatch):
    """请求被取消时：必须 rollback，且仍然 close。"""
    session = FakeSession(raise_on_execute=asyncio.CancelledError())
    _install(monkeypatch, session)

    with pytest.raises(asyncio.CancelledError):
        async with db.get_session() as s:
            await s.execute("select 1")

    assert "rollback" in session.calls, f"取消时没有回滚：{session.calls}"
    assert "close" in session.calls, f"取消时没有关闭会话：{session.calls}"


@pytest.mark.asyncio
async def test_normal_path_commits(monkeypatch):
    session = FakeSession()
    _install(monkeypatch, session)

    async with db.get_session() as s:
        await s.execute("select 1")

    assert session.calls == ["enter", "execute", "commit", "close", "exit"], session.calls


@pytest.mark.asyncio
async def test_error_path_rolls_back(monkeypatch):
    session = FakeSession(raise_on_execute=ValueError("boom"))
    _install(monkeypatch, session)

    with pytest.raises(ValueError):
        async with db.get_session() as s:
            await s.execute("select 1")

    assert "rollback" in session.calls
    assert "commit" not in session.calls
    assert "close" in session.calls


pytestmark = pytest.mark.unit
