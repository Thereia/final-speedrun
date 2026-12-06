
from __future__ import annotations

import pytest

import config


@pytest.fixture(autouse=True)
def _clean_overrides():
    """每个用例前后都清空覆盖层，免得上一条的 key 漏到下一条。"""
    config.set_model_overrides({})
    yield
    config.set_model_overrides({})


def test_override_beats_env(monkeypatch):
    monkeypatch.setattr(config.get_settings(), "chat_api_key", "env-key")
    monkeypatch.setattr(config.get_settings(), "chat_base_url", "https://env.example/v1")
    monkeypatch.setattr(config.get_settings(), "chat_model", "env-model")

    config.set_model_overrides(
        {"chat_api_key": "ui-key", "chat_model": "ui-model"}
    )
    client = config.create_chat_client()

    assert client._client.api_key == "ui-key"
    assert str(client._client.base_url).rstrip("/") == "https://env.example/v1"


def test_empty_override_falls_back(monkeypatch):
    monkeypatch.setattr(config.get_settings(), "zhipu_api_key", "env-zhipu")
    config.set_model_overrides({})
    assert config._effective("zhipu_api_key", "env-zhipu") == "env-zhipu"


def test_unknown_keys_are_dropped():
    config.set_model_overrides({"chat_api_key": "k", "whatever": "x"})
    assert config.model_overrides() == {"chat_api_key": "k"}


def test_saving_clears_client_cache(monkeypatch):
    config.set_model_overrides({"chat_api_key": "first"})
    first = config.get_chat_client()
    config.set_model_overrides({"chat_api_key": "second"})
    second = config.get_chat_client()
    assert first is not second


def test_vision_client_respects_override(monkeypatch):
    monkeypatch.setattr(config.get_settings(), "chat_vision_model", "")
    assert config.get_vision_client() is None

    config.set_model_overrides({"chat_vision_model": "glm-4v", "chat_api_key": "k"})
    client = config.get_vision_client()
    assert client is not None and client._model == "glm-4v"
