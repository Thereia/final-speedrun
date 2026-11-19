"""SQL 日志开关（DB_ECHO）与配置默认值。

背景：echo 原先跟着 APP_ENV 走，开发环境会把带 2048 维向量的 SELECT
整条打进日志。现在独立成 DB_ECHO，默认关闭，且必须有默认值，否则现有
.env（没写 DB_ECHO）会加载失败。

跑法（必须以 backend 为 cwd）：
    cd backend && .venv\\Scripts\\python.exe -m pytest tests/test_db_echo.py -v
"""

import sys
from pathlib import Path

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

_ENV_FILE = BACKEND_ROOT / ".env"
_REQUIRED = {
    "DATABASE_URL": "postgresql+asyncpg://test:test@localhost:5432/test",
    "REDIS_URL": "redis://localhost:6379/0",
    "ZHIPU_API_KEY": "test-key",
}


def _settings(**overrides):
    """构造 Settings 时显式拿掉 .env 的干扰，只看传入值和默认值。"""
    from config import Settings

    return Settings(_env_file=None, **overrides)


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    monkeypatch.delenv("DB_ECHO", raising=False)
    for key, value in _REQUIRED.items():
        monkeypatch.setenv(key, value)


def test_db_echo_defaults_to_false():
    """新增配置项必须有默认值：老的 .env 里没有 DB_ECHO 也能起来。"""
    assert _settings().db_echo is False


def test_db_echo_can_be_switched_on():
    assert _settings(db_echo=True).db_echo is True


def test_db_echo_reads_env_var(monkeypatch):
    monkeypatch.setenv("DB_ECHO", "true")

    assert _settings().db_echo is True


@pytest.mark.skipif(not _ENV_FILE.exists(), reason="仓库未放置 .env，跳过真实配置加载")
def test_existing_env_file_still_loads_with_db_echo_absent():
    """现有 .env 没写 DB_ECHO：加上新配置项后仍必须能加载。"""
    from config import Settings

    settings = Settings(_env_file=_ENV_FILE)

    assert settings.database_url
    assert settings.db_echo is False


def test_engine_echo_follows_db_echo_not_app_env():
    """开发环境（本仓库 .env 是 APP_ENV=development）也必须默认不 echo。"""
    import storage.database as db

    assert db.settings.db_echo is False
    assert db.engine.echo is False, "默认情况下引擎不应打印 SQL（含向量参数）"


def test_env_example_documents_db_echo():
    text = (BACKEND_ROOT / ".env.example").read_text(encoding="utf-8")

    assert "DB_ECHO=false" in text
    # 光有配置项不够，要写清用途，否则下一个人不知道什么时候该打开
    assert "SQL" in text


# 只依赖内存替身 / 纯函数，不连 PostgreSQL、Redis 或外部 LLM
pytestmark = pytest.mark.unit
