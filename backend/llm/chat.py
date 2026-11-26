"""LLM 问答客户端。

把"厂商差异"收口到一处：base_url / model / 私有请求头全部来自配置，
业务代码只依赖 ChatClient 的 text() / json() 两个方法。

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

预算与兜底
----------
本类每个方法都经 `llm.policy.call_with_policy` 发请求：错误分类、退避、
异常翻译、协议形状校验都在那里，业务层只会看到 `UpstreamError`(503) 与
`DeadlineExceeded`(504)，看不到 SDK 的异常族。

`deadline_at` 是**调用方**给的绝对预算（`time.monotonic()` 域，keyword-only）。
预算的表达者是调用方，只有它知道「这次是用户在等还是后台在跑」，客户端读配置
等于把「对话 240s」写死给复盘任务。

每次请求都带 `timeout=max(1.0, deadline_at - time.monotonic())`：policy 只能在
调用前后检查预算，管不到「已经卡在 socket 读上」的那一次；只有交给 SDK 的
timeout 与预算对齐，那一次也有上界。
"""

import json
import time
from typing import Any, Iterator

import httpx
from openai import OpenAI

from llm import policy

# 与 zhipuai / openai SDK 默认超时对齐：连接 8s，读写 300s。
# 不指定的话自定义 httpx.Client 会退化成 httpx 默认的 5 秒，长回答会被掐断。
# 它只是「一次 HTTP 请求」的上限；「这一次调用最多允许多久」由调用方的
# deadline_at 决定，每次请求都会用剩余预算把 timeout 压下来。
CHAT_TIMEOUT = httpx.Timeout(300.0, connect=8.0)


def _make_http_client() -> httpx.Client:
    """建一个不读系统代理的 httpx.Client。

    httpx 默认 trust_env=True，构造时会调用 urllib.request.getproxies() 读系统
    代理；Windows 的绕过列表含 IPv6 字面量 [::1]，httpx 的 URLPattern 会把它
    误解析成端口号，直接抛 httpx.InvalidURL: Invalid port ':1]'。
    """
    return httpx.Client(trust_env=False, timeout=CHAT_TIMEOUT)


def _expect_message(response: Any) -> None:
    """协议形状校验：choices 非空、content 不是 None。

    只挡「上游回了个不能用但它自己认为成功了」：少了 choices 会在下面
    `choices[0]` 抛 IndexError，content 为 None 会在拼接/解析时抛 TypeError，
    两者都会变成 500。形状不对值得再试一次，所以放在 policy 的 validate 里。
    空字符串**不算**形状错误：那是业务判断（出题的 `_ask_json` 有它自己
    「同一预算再问一次」的语义），客户端再重试三次只会让一次截断变成两次计费。
    """
    choices = getattr(response, "choices", None)
    if not choices:
        raise ValueError("上游返回的 choices 为空")
    message = getattr(choices[0], "message", None)
    if getattr(message, "content", None) is None:
        raise ValueError("上游返回的正文为 None")


def _iter_events(response: Any) -> Iterator[tuple[str, object]]:
    """把 SDK 的分片流解析成两种事件：("text", str) 与 ("tool_calls", list)。

    单独抽成生成器，是因为流式调用要在**第一个事件之前**重试：开流与取首事件
    必须能被同一个函数一起交给 policy，剩下的流再由调用方继续迭代。
    """
    calls: dict[int, dict[str, str]] = {}
    for chunk in response:
        if not chunk.choices:
            # usage-only 分片：没有内容可产出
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
    ) -> None:
        self._model = model
        self._session_header = session_header or None
        self._client = OpenAI(
            base_url=base_url,
            api_key=api_key,
            default_headers=default_headers or None,
            http_client=http_client or _make_http_client(),
            # SDK 自己不重试：重试策略只由 llm.policy 持有。让 SDK 再重试一次会把
            # 「最多 3 次尝试」变成 9 次，也会让流式请求被悄悄重放。
            max_retries=0,
        )

    def _session_headers(self, session_id: str | None) -> dict[str, str] | None:
        """把 session_id 翻成会话级请求头；未配置头名或没传 id 时返回 None。"""
        if session_id and self._session_header:
            return {self._session_header: session_id}
        return None

    def _request(
        self,
        *,
        deadline_at: float | None,
        stage: str,
        validate: Any = None,
        **payload: Any,
    ) -> Any:
        """一次非流式请求：预算、分类、退避、形状校验都交给 policy。

        把 create 包成一个零参函数是为了让**每次尝试**都重算 timeout：预算在两次
        尝试之间会变少，固定值会让第二次尝试要么超时过早、要么超过预算。
        """

        def attempt() -> Any:
            if deadline_at is None:
                # 没给预算：单个请求仍由 SDK 的 CHAT_TIMEOUT 兜住
                return self._client.chat.completions.create(**payload)
            return self._client.chat.completions.create(
                **payload,
                timeout=max(1.0, deadline_at - time.monotonic()),
            )

        return policy.call_with_policy(
            attempt, deadline_at=deadline_at, stage=stage, validate=validate
        )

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
        response = self._request(
            model=self._model,
            messages=messages,
            extra_headers=self._session_headers(session_id),
            **sampling,
            deadline_at=deadline_at,
            stage=stage,
            validate=_expect_message,
        )
        choice = response.choices[0]
        return choice.message.content, getattr(choice, "finish_reason", None)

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
        所以必须按 index 聚合，不能看到一块就当完整调用。

        重试只发生在**首字之前**：「开流 + 读到第一个事件」整段交给 policy，
        失败了重发最多 3 次。此时一个字都没交出去，重发不产生用户可见的副作用。
        首字之后任何失败都只翻译不重发：前端 `appendToken` 只追加不清空，节点也把
        已吐出的字累进 `draft_text`，重放会让同一句话在界面上和入库正文里各出现两次。
        """
        # 首字闸与整段预算取小：两个都是「最晚到什么时候」，不能只认一个
        if deadline_at is None:
            first_deadline = first_token_deadline_at
        elif first_token_deadline_at is None:
            first_deadline = deadline_at
        else:
            first_deadline = min(first_token_deadline_at, deadline_at)

        started_at = time.monotonic()
        attempts = 0

        def open_and_pull_first() -> tuple[Iterator[tuple[str, object]], tuple[str, object] | None]:
            """开流并读到第一个事件；返回（剩下的流，首事件）。

            包成零参函数是为了让 policy 的重试语义成立：一次「尝试」= 一次开流 +
            拿到第一个事件。空流返回 None（调用方自己决定要不要报错）。
            """
            nonlocal attempts
            attempts += 1
            payload: dict[str, Any] = {
                "model": self._model,
                "messages": messages,
                "stream": True,
                "tools": tools,
                "extra_headers": self._session_headers(session_id),
            }
            if deadline_at is not None:
                payload["timeout"] = max(1.0, deadline_at - time.monotonic())
            response = self._client.chat.completions.create(**payload)
            iterator = _iter_events(response)
            for event in iterator:
                return iterator, event
            return iterator, None

        iterator, first = policy.call_with_policy(
            open_and_pull_first, deadline_at=first_deadline, stage=stage
        )

        outcome = "ok"
        try:
            if first is not None:
                yield first
            yield from iterator
        except Exception as exc:  # noqa: BLE001 —— 首字之后没有第二次机会
            outcome = "error"
            policy.translate(exc, stage=stage, attempts=attempts)
        except BaseException:
            # 调用方提前关掉流（用户点取消）：不是失败，但也不是「完整跑完」，
            # 混进 P99 会让「单次流要多久」这个数偏大
            outcome = "closed"
            raise
        finally:
            policy.observe_span(
                stage=stage,
                started_at=started_at,
                outcome=outcome,
                attempts=attempts,
                deadline_at=deadline_at,
            )

    def json(
        self,
        messages: list | str,
        *,
        session_id: str | None = None,
        deadline_at: float | None = None,
        stage: str = "chat",
    ) -> dict[str, Any]:
        """调用 LLM 并要求返回 JSON 对象，直接解析成 dict。

        JSON 解析失败不重试：那是业务形状（prompt 没被遵守），重发同一个请求
        只会再拿到一次同样的东西。要不要重问由调用方决定。
        """
        if isinstance(messages, str):
            messages = [{"role": "user", "content": messages}]
        response = self._request(
            model=self._model,
            messages=messages,
            response_format={"type": "json_object"},
            extra_headers=self._session_headers(session_id),
            deadline_at=deadline_at,
            stage=stage,
            validate=_expect_message,
        )
        return json.loads(response.choices[0].message.content)
