"""``app_settings`` 的存取与「不回显明文」口径（SQLite 上真跑）。"""

from __future__ import annotations

import pytest
import pytest_asyncio
from sqlalchemy import event
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from config import set_model_overrides
from modules.settings import service as settings_service
from storage.models import Base
from modules.settings.repository import SettingRepository


@pytest_asyncio.fixture
async def session():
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

    from storage.sqlite_bind import install

    install(engine)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as instance:
        yield instance
    await engine.dispose()


@pytest.mark.asyncio
async def test_replace_writes_and_clears(session):
    repo = SettingRepository()

    await repo.replace(session, {"chat_api_key": "abc12345", "chat_model": "m1"})
    await session.commit()
    assert await repo.all(session) == {"chat_api_key": "abc12345", "chat_model": "m1"}

    # 空串 = 删掉这一项，别的键不受影响
    await repo.replace(session, {"chat_api_key": ""})
    await session.commit()
    assert await repo.all(session) == {"chat_model": "m1"}


def test_describe_never_returns_secrets(monkeypatch):
    set_model_overrides({"chat_api_key": "sk-live-1234567890", "zhipu_api_key": "zp-abcdefgh"})
    try:
        view = settings_service.describe()
    finally:
        set_model_overrides({})

    assert view["fields"]["chat_api_key"]["hint"] == "****7890"
    assert "sk-live" not in str(view)
    assert view["fields"]["zhipu_api_key"]["hint"] == "****efgh"
    # 非密钥字段直接给值（地址和模型名不是秘密）
    assert view["chat_ready"] is True and view["embedding_ready"] is True


def test_describe_uses_env_when_no_override(monkeypatch):
    settings = settings_service.get_settings()
    monkeypatch.setattr(settings, "chat_api_key", "env-key-0001")
    monkeypatch.setattr(settings, "zhipu_api_key", "")
    set_model_overrides({})
    view = settings_service.describe()

    assert view["fields"]["chat_api_key"]["source"] == "env"
    assert view["chat_ready"] is True
    assert view["embedding_ready"] is False
    assert view["ready"] is False


def test_describe_marks_app_settings_source():
    set_model_overrides({"chat_api_key": "ui-key-9999"})
    try:
        view = settings_service.describe()
    finally:
        set_model_overrides({})
    assert view["fields"]["chat_api_key"]["source"] == "app_settings"
