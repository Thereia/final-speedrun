from pydantic_settings import BaseSettings, SettingsConfigDict
from functools import lru_cache

import httpx
from zhipuai import ZhipuAI

# 与 zhipuai SDK 默认超时保持一致（connect=8s，read/write/pool=300s），
# 否则自定义 httpx.Client 会退化成 httpx 默认的 5 秒超时
ZHIPU_TIMEOUT = httpx.Timeout(300.0, connect=8.0)

# 智谱也提供 OpenAI 兼容端点，未配置 CHAT_API_KEY 时回落到这里，
# 这样"问答客户端"始终只有一条代码路径，不需要在调用处做分支
ZHIPU_OPENAI_BASE_URL = "https://open.bigmodel.cn/api/paas/v4"
ZHIPU_DEFAULT_CHAT_MODEL = "glm-4-flash"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        case_sensitive=False,
    )
    
    # Database
    database_url: str
    database_pool_size: int = 20
    database_max_overflow: int = 10
    # SQL 日志开关：默认关闭，排查慢 SQL 时再显式打开。
    # 不能跟着 APP_ENV 走——开发环境会把带 2048 维向量的 SELECT 整条打进日志，
    # 一条语句几十 KB，淹掉真正有用的业务日志。
    db_echo: bool = False
    
    # Redis
    redis_url: str
    
    # LLM API Keys
    zhipu_api_key: str

    # 问答端点（任何 OpenAI 兼容服务）。留空则回落到智谱 OpenAI 兼容端点
    chat_base_url: str = ZHIPU_OPENAI_BASE_URL
    chat_api_key: str = ""
    chat_model: str = ZHIPU_DEFAULT_CHAT_MODEL
    # 会话级请求头的头名：某些转发通道（如 opencode zen）要求按对话区分，
    # 缺失会 400。留空表示该端点不需要此类头。
    chat_session_header: str = ""
    # 全局静态请求头，JSON 形式，例如 {"x-some-app": "final-speedrun"}
    chat_headers: dict[str, str] = {}

    # 视觉模型（P2 试卷切题）：空 = 视觉不可用，试卷一律按页。
    #
    # 为什么是**独立一个设置**而不是 `chat_model` 加一个「是不是多模态」的开关：
    # 问答用的推理模型常常不支持图片，而看得懂图的那几个（glm-4v-flash 等）出题质量
    # 明显不如推理模型。两个用途各配一个模型名，换哪个都不影响另一个。
    #
    # 端点 / base_url / api_key 沿用 chat 那套（见 `get_vision_client`）：只有模型名
    # 是这条链路独有的，多一份地址与密钥就是多一处会配错的地方。
    chat_vision_model: str = ""

    # Security（生产环境必须用环境变量 SECRET_KEY 覆盖默认值，否则 JWT 可被伪造）
    secret_key: str = "change-me-in-production"

    # 对话上下文窗口：存全部消息，喂模型时只取最近一段
    #
    # 为什么不是越多越好：本网关首字延迟随 prompt 长度陡增（实测 12 字 1.6s、
    # 760 字 18s、1027 字出现过 54s），上下文大小直接影响用户等待。
    chat_history_max_tokens: int = 6000
    # 至少保留的最近消息条数（2 轮问答）。单条超长消息也不许被截成 0 条，
    # 否则模型当场失忆。
    chat_history_min_messages: int = 4

    # 对话链路的三级超时（秒）：首字、相邻分片、整轮。只影响流式生成。
    # 走 Settings 而不是 os.getenv：.env / docker-compose 的配置才真的生效。
    # 首字 90s：长回答（如一次写三道题）上游可能想很久，60s 实测会误杀；
    # 整轮 240s 给「首字 90 + 正文继续」留出余量，但不能无限等。
    chat_first_token_timeout_s: float = 90
    chat_chunk_timeout_s: float = 90
    chat_total_timeout_s: float = 240

    # Application
    app_env: str = "development"
    log_level: str = "INFO"

    # 出题 worker：常驻轮询器由 main.py 的 lifespan 拉起。
    # 默认开；测试、一次性脚本、只读调试实例用 QUIZ_WORKER_ENABLED=false 关掉，
    # 否则进程一起来就会去抢 pending 套卡（测试库里不该发生这种后台写）。
    quiz_worker_enabled: bool = True
    # 轮询间隔（秒）：出题一道要十几秒，5 秒的粒度足够，也不至于空转太多
    quiz_worker_poll_interval_s: float = 5
    # 租约（秒）：这是唯一的旋钮，心跳（lease/4）与收敛周期（lease/2）都由它推导，
    # 不单独配——三个数各配一次，改一个忘一个就是整批误判。默认 60s 对应恢复上界
    # 90s；调大打性价比的是「卡挂住时别的卡等多久」，不是「恢复多快」。
    quiz_worker_lease_seconds: int = 60
    # 本进程同时跑几张卡。默认 1 与改造前等价；翻倍就是翻倍的上游并发。
    quiz_worker_max_concurrency: int = 1


@lru_cache()
def get_settings() -> Settings:
    return Settings()


# ---------------------------------------------------------------------------
# 界面上填的模型配置（运行时覆盖层）
#
# 优先级：这里（数据库里的 app_settings）> .env > 代码里的默认值。
#
# 为什么是一层内存字典而不是每次去查库：`get_chat_client` / `get_zhipu_client`
# 这些是同步函数，调用点散在同步路径上（工具函数、embedding 的线程池）。启动时
# 从库里读一次放进内存，保存时再写一次，就把「异步读库」和「同步取配置」解开了。
#
# 键名只认这几个，别的写不进来（白名单在 services/settings_service.py）。
# ---------------------------------------------------------------------------
MODEL_OVERRIDE_KEYS = (
    "chat_base_url",
    "chat_api_key",
    "chat_model",
    "chat_vision_model",
    "zhipu_api_key",
)

_overrides: dict[str, str] = {}


def model_overrides() -> dict[str, str]:
    """当前生效的覆盖值（只读副本）。"""
    return dict(_overrides)


def set_model_overrides(values: dict[str, str]) -> None:
    """替换覆盖层并清掉所有缓存，让下一次调用按新值装配客户端。

    必须清缓存：`get_chat_client` 是 `lru_cache` 单例，不清的话界面上填完
    「看起来保存成功、实际还在用旧的」——与网页搜索设置「改了没保存」是同一类坑。
    """
    global _overrides
    _overrides = {k: v for k, v in values.items() if k in MODEL_OVERRIDE_KEYS and v}
    for cached in (get_chat_client, get_vision_client):
        cache_clear = getattr(cached, "cache_clear", None)
        if cache_clear is not None:
            cache_clear()


def _effective(name: str, fallback: str) -> str:
    return _overrides.get(name) or fallback


def is_local_mode() -> bool:
    """本地化形态：库是 SQLite，缓存走进程内。

    这是「本地 / 线上」的**唯一开关**，与 ``storage.dialect`` 用的是同一个信号
    （``DATABASE_URL`` 的 scheme）。再开一个 ``APP_MODE`` 只会让两处慢慢不同步。

    本地形态下不要求登录：单用户，``auth.dependencies`` 那套 JWT 仍然在（线上用），
    但入口换成 ``auth.gate``，它按这里的结果二选一。
    """
    return get_settings().database_url.startswith("sqlite")


def create_chat_client(
    *,
    base_url: str | None = None,
    api_key: str | None = None,
    model: str | None = None,
) -> "ChatClient":
    """按配置装配问答客户端。

    配置了 CHAT_API_KEY 就用它指向的端点（DeepSeek / opencode zen / 任意兼容服务），
    否则回落到智谱的 OpenAI 兼容端点，行为与改造前一致。

    厂商差异（地址、模型名、私有请求头）全部来自配置，此处不含任何厂商分支。

    Args:
        base_url / api_key / model: 显式覆盖（三个都给才是「另一个端点」）。
            用例是一处独立校验调用：它打智谱官方端点 + `glm-4`，而 `get_chat_client()` 指向的
            可能是转发通道（Settings.chat_base_url），那里不一定有这个模型名。
            走同一个 ChatClient 而不是再包一层的原因是：智谱本身就提供 OpenAI 兼容
            端点，另写一个客户端等于把分类/退避/预算再抄一遍。
    """
    from llm.chat import ChatClient

    s = get_settings()
    if base_url or api_key or model:
        # 显式端点：不继承对话通道的会话级请求头与静态头（那是给转发通道用的，
        # 校验调用不带 session_id，注进去只会让报文多两个无用字段）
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
    from llm.chat import ChatClient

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
    """创建 ZhipuAI 客户端，并禁用 httpx 读取系统代理配置。

    httpx 默认 trust_env=True，构造 Client 时会调用 urllib.request.getproxies()
    读系统代理；Windows 的代理绕过列表（注册表 ProxyOverride → no_proxy）含 IPv6
    字面量 [::1]，httpx 的 URLPattern 会把它误解析成端口号，直接抛
    httpx.InvalidURL: Invalid port ':1]'。传 trust_env=False 的 Client 后，
    httpx 完全不读环境代理，规避该问题（智谱 API 为国内直连，无需代理）。

    Args:
        timeout: 单独的超时。不传就是 SDK 默认量级（连接 8s、读写 300s）。
            embedding 传短超时：它是同步调用、跑在线程池里，一条 300s 的慢请求
            会长期占住一个线程（见 parsers/embedding.py 的 EMBED_TIMEOUT）。
    """
    return ZhipuAI(
        api_key=_effective("zhipu_api_key", get_settings().zhipu_api_key),
        http_client=httpx.Client(trust_env=False, timeout=timeout or ZHIPU_TIMEOUT),
    )
