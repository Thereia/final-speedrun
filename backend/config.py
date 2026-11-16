from pydantic_settings import BaseSettings, SettingsConfigDict
from functools import lru_cache

import httpx
from zhipuai import ZhipuAI

# 与 zhipuai SDK 默认超时保持一致（connect=8s，read/write/pool=300s），
# 否则自定义 httpx.Client 会退化成 httpx 默认的 5 秒超时
ZHIPU_TIMEOUT = httpx.Timeout(300.0, connect=8.0)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        case_sensitive=False,
    )
    
    # Database
    database_url: str
    database_pool_size: int = 20
    database_max_overflow: int = 10
    
    # Redis
    redis_url: str
    
    # LLM API Keys
    zhipu_api_key: str
    
    # Security（生产环境必须用环境变量 SECRET_KEY 覆盖默认值，否则 JWT 可被伪造）
    secret_key: str = "change-me-in-production"

    # Application
    app_env: str = "development"
    log_level: str = "INFO"


@lru_cache()
def get_settings() -> Settings:
    return Settings()


def create_zhipu_client() -> ZhipuAI:
    """创建 ZhipuAI 客户端，并禁用 httpx 读取系统代理配置。

    httpx 默认 trust_env=True，构造 Client 时会调用 urllib.request.getproxies()
    读系统代理；Windows 的代理绕过列表（注册表 ProxyOverride → no_proxy）含 IPv6
    字面量 [::1]，httpx 的 URLPattern 会把它误解析成端口号，直接抛
    httpx.InvalidURL: Invalid port ':1]'。传 trust_env=False 的 Client 后，
    httpx 完全不读环境代理，规避该问题（智谱 API 为国内直连，无需代理）。
    """
    return ZhipuAI(
        api_key=get_settings().zhipu_api_key,
        http_client=httpx.Client(trust_env=False, timeout=ZHIPU_TIMEOUT),
    )
