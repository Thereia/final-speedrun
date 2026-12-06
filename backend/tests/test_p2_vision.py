"""P2 c0：视觉前置（`docs/archive/spec-p2-exam-bank.md` §1）。

钉住三件事，一条用例一个面：

1. **只加了一个设置**：`chat_vision_model` 为空 → 视觉不可用，且一条网络请求都不发；
2. **调用点拼 content parts**：`messages` 原样透传给客户端，`llm/chat.py` 一行不改
   （结构测试 S1–S6 仍绿，这里只断言拼出来的形状）；
3. **能力探测**：每个进程只探一次；失败 → `exam_vision_unavailable` + 视为不可用。

全是内存用例（客户端是替身，不联网）。
"""

from __future__ import annotations

import asyncio
import base64
import types

import pytest

from modules.exam import vision as exam_vision

pytestmark = pytest.mark.unit


def _caplog_stub() -> tuple[object, list[str]]:
    """structlog 直接写 stdout，pytest 的 caplog 收不到：装一个观测点收事件名。

    `llm.policy.set_listener` 只在模型调用那一条链上生效，这里要收的是
    `exam_vision` 自己发的日志，所以换成 monkeypatch structlog 的 logger 太重。
    做法：把模块的 logger 换成记录器（只实现 warning/info 两个用到的方法）。
    """
    events: list[str] = []

    class _Recorder:
        def warning(self, event: str, **_: object) -> None:
            events.append(event)

        def info(self, event: str, **_: object) -> None:
            events.append(event)

        def error(self, event: str, **_: object) -> None:  # pragma: no cover
            events.append(event)

    return _Recorder(), events


class _Client:
    """记录调用的视觉客户端替身：返回 canned 正文，或按脚本抛异常。"""

    def __init__(self, content: str = "好", error: Exception | None = None) -> None:
        self.calls: list[dict] = []
        self._content = content
        self._error = error

    def text_with_finish_reason(
        self,
        messages,
        *,
        session_id=None,
        temperature=None,
        max_tokens=None,
        deadline_at=None,
        stage=None,
    ):
        self.calls.append(
            {
                "messages": messages,
                "session_id": session_id,
                "temperature": temperature,
                "max_tokens": max_tokens,
                "deadline_at": deadline_at,
                "stage": stage,
            }
        )
        if self._error is not None:
            raise self._error
        return self._content, "stop"


@pytest.fixture
def probe(monkeypatch):
    """每个用例一份全新的探测状态 + 一个可换的「配置」。"""
    exam_vision.reset_probe()
    yield
    exam_vision.reset_probe()


def _settings(monkeypatch, model: str) -> None:
    """把 `chat_vision_model` 换掉（设置是 lru_cache 的，直接换读设置的入口）。"""
    monkeypatch.setattr(
        exam_vision,
        "get_settings",
        lambda: types.SimpleNamespace(chat_vision_model=model),
    )


def _client(monkeypatch, client: _Client | None) -> None:
    monkeypatch.setattr(exam_vision, "get_vision_client", lambda: client)


def test_unset_model_means_unavailable_without_any_call(probe, monkeypatch):
    """没配模型 → 不可用，而且连客户端都不建（探测一次网络请求都不发）。"""
    _settings(monkeypatch, "")

    def _boom():  # pragma: no cover - 走到这里就是用例失败
        raise AssertionError("没配视觉模型却去取了客户端")

    monkeypatch.setattr(exam_vision, "get_vision_client", _boom)

    assert exam_vision.configured() is False
    assert asyncio.run(exam_vision.vision_available()) is False


@pytest.mark.asyncio
async def test_probe_runs_once_and_caches_the_answer(probe, monkeypatch):
    """探测只发一次：第二次问的是缓存，不再花一次调用。"""
    _settings(monkeypatch, "glm-4v-flash")
    client = _Client()
    _client(monkeypatch, client)

    assert await exam_vision.vision_available() is True
    assert await exam_vision.vision_available() is True
    assert len(client.calls) == 1
    assert client.calls[0]["stage"] == "exam_vision_probe"
    # 探测本身就是一次带图的请求：没图等于没探
    assert client.calls[0]["messages"][0]["content"][1]["type"] == "image_url"


@pytest.mark.asyncio
async def test_probe_failure_marks_unavailable_and_logs(probe, monkeypatch):
    """探测失败 → 记 `exam_vision_unavailable`，并且这个进程以后都按不可用走。"""
    _settings(monkeypatch, "glm-4v-flash")
    _client(monkeypatch, _Client(error=RuntimeError("400 model not found")))
    recorder, events = _caplog_stub()
    monkeypatch.setattr(exam_vision, "logger", recorder)

    assert await exam_vision.vision_available() is False
    # 判定落进缓存：再问一次不重探
    assert await exam_vision.vision_available() is False
    assert "exam_vision_unavailable" in events


@pytest.mark.asyncio
async def test_probe_with_empty_body_still_counts_as_available(probe, monkeypatch):
    """正文为空（`finish=length` + content None）是**这一页**的失败，不是部署没视觉。

    150dpi 实测就是这条：请求成功、正文 None。把它当成「视觉不可用」会让配置正确的
    部署永远退回按页；逐页判定才是对的位置（§4.5）。
    """
    _settings(monkeypatch, "glm-4v-flash")
    shape_error = RuntimeError("上游返回的正文为 None")
    shape_error.__cause__ = ValueError("上游返回的正文为 None")
    _client(monkeypatch, _Client(error=shape_error))
    recorder, events = _caplog_stub()
    monkeypatch.setattr(exam_vision, "logger", recorder)

    assert await exam_vision.vision_available() is True
    assert "exam_vision_probe_empty" in events


@pytest.mark.asyncio
async def test_probe_without_client_object_is_unavailable(monkeypatch):
    """模型名配了、客户端却拿不到（端点不一致）→ 不可用，不抛。"""
    exam_vision.reset_probe()
    _settings(monkeypatch, "glm-4v-flash")
    _client(monkeypatch, None)

    assert await exam_vision.vision_available() is False
    exam_vision.reset_probe()


def test_image_message_carries_text_then_inline_png():
    """文字在前、图在后，图走 data URI（试卷是本机私有文件，没有公网 URL）。"""
    png = b"\x89PNG\r\n\x1a\nrest"
    messages = exam_vision.image_message("这是第 1 页", png)

    assert len(messages) == 1
    assert messages[0]["role"] == "user"
    parts = messages[0]["content"]
    assert parts[0] == {"type": "text", "text": "这是第 1 页"}
    assert parts[1]["type"] == "image_url"
    url = parts[1]["image_url"]["url"]
    assert url.startswith("data:image/png;base64,")
    assert base64.b64decode(url.split(",", 1)[1]) == png


@pytest.mark.asyncio
async def test_ask_json_passes_messages_through_unchanged(probe, monkeypatch):
    """调用点只拼消息，不改客户端：`messages` 原样交给 `text_with_finish_reason`。

    这条是「`llm/chat.py` 一行不改」的行为面：客户端收到的就是那条多模态数组，
    没有第二层包装、没有把图拆成另一个字段。
    """
    _settings(monkeypatch, "glm-4v-flash")
    client = _Client(content='{"page_role":"questions","questions":[]}')
    _client(monkeypatch, client)

    content, finish = await exam_vision.ask_json(
        b"png-bytes", "第 1 页", deadline_at=1e9
    )

    assert finish == "stop"
    assert content.startswith('{"page_role"')
    call = client.calls[0]
    assert call["stage"] == "exam_split"
    assert call["max_tokens"] == exam_vision.PAGE_MAX_TOKENS
    assert call["max_tokens"] >= 8000, "150dpi 实测把预算全花在思考上，下限 8000"
    parts = call["messages"][0]["content"]
    assert [part["type"] for part in parts] == ["text", "image_url"]


@pytest.mark.asyncio
async def test_ask_json_without_client_raises_unavailable(monkeypatch):
    """模型没配时 `ask_json` 抛 `VisionUnavailable`，让调用方整卷退回按页。"""
    _settings(monkeypatch, "")
    _client(monkeypatch, None)

    with pytest.raises(exam_vision.VisionUnavailable):
        await exam_vision.ask_json(b"x", "p", deadline_at=1e9)


def test_chat_client_modules_are_untouched():
    """`llm/chat.py` 里不许出现视觉/多模态分支（P2 §1 的硬承诺）。"""
    from pathlib import Path

    source = (
        Path(__file__).resolve().parents[1] / "llm" / "chat.py"
    ).read_text(encoding="utf-8")
    for forbidden in ("image_url", "chat_vision_model", "vision"):
        assert forbidden not in source, f"llm/chat.py 里出现了 {forbidden}"


def test_vision_client_inherits_the_chat_session_header(monkeypatch):
    """视觉客户端必须继承 chat 的会话级请求头（真卷 eval 撞出来的回归）。

    转发通道（opencode zen）对**每一条**请求都要求 `x-opencode-session`，缺了直接
    400。第一版用 `create_chat_client(model=...)` 的显式分支装配，把 `session_header`
    与静态头丢掉了，于是「配了视觉模型名却永远 400」——而探针会把它记成
    `exam_vision_unavailable`，看起来像「这个部署没有视觉」。
    """
    import config

    settings = types.SimpleNamespace(
        chat_vision_model="hungerg-free",
        chat_base_url="https://gateway.example/v1",
        chat_api_key="k",
        chat_model="chat-model",
        chat_session_header="x-opencode-session",
        chat_headers={"x-app": "final-speedrun"},
        zhipu_api_key="z",
    )
    monkeypatch.setattr(config, "get_settings", lambda: settings)
    config.get_vision_client.cache_clear()
    try:
        client = config.get_vision_client()
        assert client is not None
        assert client._session_header == "x-opencode-session", (
            "视觉客户端丢了会话头：转发通道会 400"
        )
        assert client._model == "hungerg-free", "模型名必须是 chat_vision_model"
    finally:
        config.get_vision_client.cache_clear()


@pytest.mark.asyncio
async def test_ask_json_forwards_the_session_id(probe, monkeypatch):
    """`session_id` 一路传到客户端：一张卷一个网关会话，缺了会被通道 400。"""
    _settings(monkeypatch, "glm-4v-flash")
    client = _Client()
    _client(monkeypatch, client)

    await exam_vision.ask_json(
        b"png", "第 1 页", deadline_at=1e9, session_id="exam-abc"
    )

    assert client.calls[0]["session_id"] == "exam-abc"
