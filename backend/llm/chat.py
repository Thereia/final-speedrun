"""LLM 问答客户端。

把"厂商差异"收口到一处：base_url / model / 私有请求头全部来自配置，
业务代码只依赖 ChatClient 的 text() 与 json() 两个方法。

会话级请求头
------------
某些转发通道（例如 opencode 的 zen 网关）要求每个请求带上按**对话**区分的
标识头，缺失会直接 400。头名由配置 session_header 声明，值由调用方传入的
session_id 决定：

    同一个会话 → 同一个 session_id → 同一个头值 → 同一份 provider 侧缓存
    不同会话   → 不同 session_id   → 不同头值

session_id 取自 agent 状态里的 state["session_id"]，它同时是 LangGraph 的
thread_id，本来就代表"一次对话"，不是每次请求的随机数。

这里刻意用**显式传参**而不是 ContextVar：agent 节点多数是同步函数，LangGraph
把它们丢进线程池执行，而 run_in_executor 不复制 ContextVar（只有
asyncio.to_thread 会），隐式注头会在同步节点里静默失效。
"""

import json
import random
import time
from functools import lru_cache
from typing import Any, Iterator

import httpx
from openai import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    OpenAI,
    RateLimitError,
)

# 与 zhipuai / openai SDK 默认超时对齐：连接 8s，读写 300s。
# 不指定的话自定义 httpx.Client 会退化成 httpx 默认的 5 秒，长回答会被掐断。
CHAT_TIMEOUT = httpx.Timeout(300.0, connect=8.0)


def _make_http_client() -> httpx.Client:
    """建一个不读系统代理的 httpx.Client。

    httpx 默认 trust_env=True，构造时会调用 urllib.request.getproxies() 读系统
    代理；Windows 的绕过列表含 IPv6 字面量 [::1]，httpx 的 URLPattern 会把它
    误解析成端口号，直接抛 httpx.InvalidURL: Invalid port ':1]'。
    """
    return httpx.Client(trust_env=False, timeout=CHAT_TIMEOUT)


class ChatClient:
    """OpenAI 兼容协议的问答客户端。

    构造参数全部显式传入（而非在内部读全局配置），这样单测可以直接装配，
    不用 monkeypatch 全局 settings。生产装配见下方的 get_chat_client()。
    """

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        session_header: str | None = None,
        default_headers: dict[str, str] | None = None,
        http_client: httpx.Client | None = None,
        max_retries: int = 2,
        retry_backoff: tuple[float, float] = (1.0, 3.0),
        retry_jitter: float = 0.3,
    ) -> None:
        self._model = model
        self._session_header = session_header or None
        self._max_retries = max_retries
        self._retry_backoff = retry_backoff
        self._retry_jitter = retry_jitter
        self._client = OpenAI(
            base_url=base_url,
            api_key=api_key,
            default_headers=default_headers or None,
            http_client=http_client or _make_http_client(),
            # 重试策略由本类统一持有：SDK 自己再重试一次会让「最多 2 次」变成 6 次，
            # 也会让流式请求被 SDK 悄悄重放。
            max_retries=0,
        )

    def _session_headers(self, session_id: str | None) -> dict[str, str] | None:
        """把 session_id 翻成会话级请求头；未配置头名或没传 id 时返回 None。"""
        if session_id and self._session_header:
            return {self._session_header: session_id}
        return None

    def _create(self, **kwargs: Any) -> Any:
        """带重试的 create：连接错误、超时、429、5xx 各重试 max_retries 次。

        只用于 text() / json()：流式一旦开始就不能重放（用户已经看到半截正文），
        所以 stream() 刻意不走这里。
        """
        last_exc: Exception | None = None
        for attempt in range(self._max_retries + 1):
            try:
                return self._client.chat.completions.create(**kwargs)
            except (RateLimitError, APIConnectionError, APITimeoutError) as exc:
                last_exc = exc
            except APIStatusError as exc:
                # 4xx（除 429）是请求本身的问题，重试没有意义
                if exc.status_code < 500:
                    raise
                last_exc = exc
            if attempt >= self._max_retries:
                # 抛原始异常（不能裸 raise：这里已经不在 except 块里），
                # 上层才能按 upstream_* 分类、保住原始错误信息
                assert last_exc is not None
                raise last_exc
            delay = self._retry_backoff[min(attempt, len(self._retry_backoff) - 1)]
            time.sleep(delay + random.uniform(0, self._retry_jitter))

    def text(
        self,
        messages: list,
        *,
        session_id: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        deadline_at: float | None = None,
        stage: str = "chat",
    ) -> str:
        """调用 LLM 返回纯文本。

        temperature / max_tokens 由调用方按用途给（例如出题要 0.7 / 2000，
        问答走端点默认值）：这两个是采样参数，不该在这里定死成一套，
        否则换了用途就只能绕过本类自己拼 HTTP。

        deadline_at 是**调用方**给的绝对预算（`time.monotonic()` 域）：
        只有调用方知道「这次是用户在等还是后台在跑」。本单（R1.5 的 c1）
        只先把参数接下来，行为改造在下一次提交。
        """
        content, _finish_reason = self.text_with_finish_reason(
            messages,
            session_id=session_id,
            temperature=temperature,
            max_tokens=max_tokens,
            deadline_at=deadline_at,
            stage=stage,
        )
        return content

    def text_with_finish_reason(
        self,
        messages: list,
        *,
        session_id: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        deadline_at: float | None = None,
        stage: str = "chat",
    ) -> tuple[str, str | None]:
        """同 text()，但同时返回 finish_reason。

        出题要判断「回答被 max_tokens 截断」（finish_reason == 'length'）：只有拿到
        这个字段才能把截断率单独记一条日志，否则截断和「模型就是不返回 JSON」
        在调用方看来一模一样。
        """
        sampling: dict[str, Any] = {}
        if temperature is not None:
            sampling["temperature"] = temperature
        if max_tokens is not None:
            sampling["max_tokens"] = max_tokens
        response = self._create(
            model=self._model,
            messages=messages,
            extra_headers=self._session_headers(session_id),
            **sampling,
        )
        choice = response.choices[0]
        return choice.message.content, getattr(choice, "finish_reason", None)

    def stream(
        self, messages: list, *, session_id: str | None = None
    ) -> Iterator[str]:
        """流式调用 LLM，逐块产出**增量文本**。

        只产出真正的内容分片，调用方拿到什么就能直接拼什么：
        - 真实端点会在末尾补一个 usage 分片，它的 choices 是空数组（不是 None），
          直接取 choices[0] 会 IndexError，所以先判空再取；
        - 首尾还有只带 role / finish_reason、content 为 None 的分片，一并跳过。

        返回同步生成器（不是 async）：与 text() / json() 一样，SDK 的底层是阻塞
        I/O。异步节点用 asyncio.to_thread 取下一个分片，避免把事件循环一起阻塞。
        """
        response = self._client.chat.completions.create(
            model=self._model,
            messages=messages,
            stream=True,
            extra_headers=self._session_headers(session_id),
        )
        for chunk in response:
            if not chunk.choices:
                # usage-only 分片：没有内容可产出
                continue
            choice = chunk.choices[0]
            delta = getattr(choice, "delta", None)
            text = getattr(delta, "content", None) if delta is not None else None
            if text:
                yield text

    def stream_with_tools(
        self,
        messages: list,
        tools: list[dict],
        *,
        session_id: str | None = None,
        deadline_at: float | None = None,
        first_token_deadline_at: float | None = None,
        stage: str = "chat",
    ) -> Iterator[tuple[str, object]]:
        """边流式出字、边收集工具调用。

        产出两类事件：
        - ("text", str)：正文增量，调用方照旧拼成回答
        - ("tool_calls", list)：流结束后若有工具调用，一次性给出攒好的
          [{id, name, arguments}]，由调用方执行后把结果作为 tool 消息追加

        OpenAI 兼容协议里工具调用是分片到达的（index 对同一个调用做累加），
        所以必须按 index 聚合参数，不能看到一块就当完整调用。
        流式不重试：重放会让用户看到重复正文（重试策略只给 text/json）。
        """
        response = self._client.chat.completions.create(
            model=self._model,
            messages=messages,
            stream=True,
            tools=tools,
            extra_headers=self._session_headers(session_id),
        )
        calls: dict[int, dict[str, str]] = {}
        for chunk in response:
            if not chunk.choices:
                continue
            delta = chunk.choices[0].delta
            text = getattr(delta, "content", None)
            if text:
                yield "text", text
            for tc in getattr(delta, "tool_calls", None) or []:
                index = getattr(tc, "index", 0) or 0
                acc = calls.setdefault(index, {"id": "", "name": "", "arguments": ""})
                if getattr(tc, "id", None):
                    acc["id"] = tc.id
                fn = getattr(tc, "function", None)
                if fn is not None:
                    # name 是「设置」不是「追加」：个别网关每片都重发 name，
                    # 累加会得到 search_evidencesearch_evidence
                    if getattr(fn, "name", None):
                        acc["name"] = fn.name
                    if getattr(fn, "arguments", None):
                        acc["arguments"] += fn.arguments
        if calls:
            yield "tool_calls", [calls[i] for i in sorted(calls)]

    def json(
        self,
        messages: list | str,
        *,
        session_id: str | None = None,
        deadline_at: float | None = None,
        stage: str = "chat",
    ) -> dict[str, Any]:
        """调用 LLM 并要求返回 JSON 对象，直接解析成 dict。"""
        if isinstance(messages, str):
            messages = [{"role": "user", "content": messages}]
        response = self._create(
            model=self._model,
            messages=messages,
            response_format={"type": "json_object"},
            extra_headers=self._session_headers(session_id),
        )
        return json.loads(response.choices[0].message.content)
