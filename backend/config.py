from pydantic_settings import BaseSettings, SettingsConfigDict
from functools import lru_cache

import httpx
from zhipuai import ZhipuAI

ZHIPU_TIMEOUT = httpx.Timeout(300.0, connect=8.0)

ZHIPU_OPENAI_BASE_URL = "https://open.bigmodel.cn/api/paas/v4"
ZHIPU_DEFAULT_CHAT_MODEL = "glm-4-flash"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        case_sensitive=False,
    )
    
    database_url: str
    database_pool_size: int = 20
    database_max_overflow: int = 10
    db_echo: bool = False
    
    redis_url: str
    
    zhipu_api_key: str

    chat_base_url: str = ZHIPU_OPENAI_BASE_URL
    chat_api_key: str = ""
    chat_model: str = ZHIPU_DEFAULT_CHAT_MODEL
    chat_session_header: str = ""
    chat_headers: dict[str, str] = {}

    chat_vision_model: str = ""

    secret_key: str = "change-me-in-production"

    chat_history_max_tokens: int = 6000
    chat_history_min_messages: int = 4

    chat_first_token_timeout_s: float = 90
    chat_chunk_timeout_s: float = 90
    chat_total_timeout_s: float = 240

    app_env: str = "development"
    log_level: str = "INFO"

    quiz_worker_enabled: bool = True
    quiz_worker_poll_interval_s: float = 5
    quiz_worker_lease_seconds: int = 60
    quiz_worker_max_concurrency: int = 1


@lru_cache()
def get_settings() -> Settings:
    return Settings()


MODEL_OVERRIDE_KEYS = (
    "chat_base_url",
    "chat_api_key",
    "chat_model",
    "chat_vision_model",
    "zhipu_api_key",
)

_overrides: dict[str, str] = {}


def model_overrides() -> dict[str, str]:
    return dict(_overrides)


def set_model_overrides(values: dict[str, str]) -> None:
    global _overrides
    _overrides = {k: v for k, v in values.items() if k in MODEL_OVERRIDE_KEYS and v}
    for cached in (get_chat_client, get_vision_client):
        cache_clear = getattr(cached, "cache_clear", None)
        if cache_clear is not None:
            cache_clear()


def _effective(name: str, fallback: str) -> str:
    return _overrides.get(name) or fallback


def is_local_mode() -> bool:
    return get_settings().database_url.startswith("sqlite")


def create_chat_client(
    *,
    base_url: str | None = None,
    api_key: str | None = None,
    model: str | None = None,
) -> "ChatClient":
    from infra.llm.chat import ChatClient

    s = get_settings()
    if base_url or api_key or model:
        return ChatClient(
            base_url=base_url or ZHIPU_OPENAI_BASE_URL,
            api_key=api_key or s.zhipu_api_key,
            model=model or ZHIPU_DEFAULT_CHAT_MODEL,
        )
    api_key = _effective("chat_api_key", s.chat_api_key)
    if api_key:
        return ChatClient(
            base_url=_effective("chat_base_url", s.chat_base_url),
            api_key=api_key,
            model=_effective("chat_model", s.chat_model),
            session_header=s.chat_session_header or None,
            default_headers=s.chat_headers or None,
        )
    return ChatClient(
        base_url=ZHIPU_OPENAI_BASE_URL,
        api_key=_effective("zhipu_api_key", s.zhipu_api_key),
        model=ZHIPU_DEFAULT_CHAT_MODEL,
    )


@lru_cache()
def get_chat_client() -> "ChatClient":
    """进程级单例：复用底层连接池。"""
    return create_chat_client()


@lru_cache()
def get_vision_client() -> "ChatClient | None":
    """视觉模型客户端；`chat_vision_model` 为空时返回 None（= 视觉不可用）。

    端点、base_url、api_key **以及请求头**全部沿用 chat 那套，只换模型名：试卷切题与
    问答用的是同一个 OpenAI 兼容端点，另立一套地址、密钥与请求头只会多出几处会静默
    配错、且没人测的配置。

    **会话级请求头必须一起继承**（`chat_session_header` + `chat_headers`）：有些转发
    通道（opencode zen）对**每一条**请求都要求 `x-opencode-session`，缺了直接 400。
    第一版这里走 `create_chat_client(model=...)` 的显式分支，把这两个头丢掉了，于是
    「配了模型名却永远 401/400」——真卷 eval 第一次跑就撞上了。现在与 chat 那条装配
    逐项对齐：同一个 `ChatClient` 构造，只有 model 不同。

    为什么不是「在 ChatClient 上加一个 model 参数」：`llm/chat.py` 一行不改（P2 §1）——
    多模态的 `content` 数组本来就原样透传，客户端不需要知道这条消息里有图。换模型是
    **装配**的事，装配在这一层。
    """
    from infra.llm.chat import ChatClient

    s = get_settings()
    vision_model = _effective("chat_vision_model", s.chat_vision_model)
    api_key = _effective("chat_api_key", s.chat_api_key)
    if not vision_model:
        return None
    if api_key:
        return ChatClient(
            base_url=_effective("chat_base_url", s.chat_base_url),
            api_key=api_key,
            model=vision_model,
            session_header=s.chat_session_header or None,
            default_headers=s.chat_headers or None,
        )
    return ChatClient(
        base_url=ZHIPU_OPENAI_BASE_URL,
        api_key=_effective("zhipu_api_key", s.zhipu_api_key),
        model=vision_model,
    )



def create_zhipu_client(timeout: httpx.Timeout | None = None) -> ZhipuAI:
    return ZhipuAI(
        api_key=_effective("zhipu_api_key", get_settings().zhipu_api_key),
        http_client=httpx.Client(trust_env=False, timeout=timeout or ZHIPU_TIMEOUT),
    )
