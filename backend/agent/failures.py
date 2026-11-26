"""失败分类与用户文案：异常 → 三个错误码 → 一句 ≤200 字的中文说明。

失败要同时喂给三个读者：

    messages.status / error_code     用户点「重试」时看到哪条失败了
    generation_runs.error_code       失败率按什么口径聚合
    SSE error 帧的 code              前端据此选提示与重试策略

三处各自判异常类型，迟早出现「前端看到 upstream_timeout、库里记 internal」这种
自相矛盾。所以分类与文案都只在这里定义一次：runner 取 error_code_for 写运行记录，
服务层取 failure_message 拼失败行的正文（顺带用的是同一个 error_code）。

对外只暴露三个码（ADR-002 切片三 B1 的契约）：

    upstream_error     上游模型服务返回错误（5xx / 连接失败 / 鉴权失败 …）
    upstream_timeout   上游超时（含未来用 asyncio.timeout 包出来的 TimeoutError，
                       以及客户端自己的 DeadlineExceeded：用户看到的都是「等太久了」）
    internal           本进程内的异常（节点 bug、数据库、序列化 …）

判断顺序必须是「先超时、再上游、最后内部」：httpx.ReadTimeout 是 httpx 模块的
异常，也属于上游，但它更该被报成超时——用户看到的建议不一样（重试 vs 检查服务）。
"""

from __future__ import annotations

from exceptions import DeadlineExceeded, UpstreamError

ERROR_CODE_UPSTREAM = "upstream_error"
ERROR_CODE_UPSTREAM_TIMEOUT = "upstream_timeout"
ERROR_CODE_INTERNAL = "internal"
# 取消不是错误分类（error_code_for 永远不返回它）；这里只给「已中断」记录一个
# 固定码，避免执行器和服务层各写一遍字面量。
ERROR_CODE_CANCELLED = "cancelled"

# 上游 SDK 的顶层包名。按模块名判而不是 import 它们：agent/ 这一层不认识
# Postgres / LangChain / 具体厂商 SDK（ADR-002 §二.1 的依赖方向），而且换一个
# 网关（openai → anthropic → 自建）不该改执行器所在层的代码。
_UPSTREAM_MODULES = frozenset(
    {"openai", "httpx", "httpcore", "langchain_openai", "anthropic", "zhipuai"}
)

# 失败说明总长上限（agent-plan-v1 §5-2：≤200 字中文文案，原文只进日志）。
FAILURE_MESSAGE_MAX_CHARS = 200

# 内部错误最多带多长的「短原因」。再长就说明它不是一句人话，而是报文/堆栈。
_FAILURE_REASON_MAX_CHARS = 60

# 出现这些字符就当作「原始报文」：整段 JSON、URL、带引号的字段、多行堆栈。
# 少透一个字符，就少一次把网关响应渲染给用户的机会。
_PAYLOAD_MARKERS = (
    "{",
    "}",
    "[",
    "]",
    "<",
    ">",
    '"',
    "'",
    "\\",
    "\n",
    "\r",
    "\t",
    "http://",
    "https://",
)

_GENERIC_REASONS = {
    ERROR_CODE_UPSTREAM: "上游服务返回错误",
    ERROR_CODE_UPSTREAM_TIMEOUT: "上游响应超时",
    ERROR_CODE_INTERNAL: "处理时出现内部错误",
}


def error_code_for(exc: BaseException) -> str:
    """把一个异常归到前端认识的三码之一。

    ``asyncio.timeout`` 内部抛 CancelledError、外层抛内建 ``TimeoutError``；
    py3.11+ 它和 ``asyncio.TimeoutError`` 是同一个类型，所以一个 isinstance
    就覆盖「手写的超时」与「以后用 asyncio.timeout 加的超时」。

    只沿**显式** ``__cause__`` 往上找（``raise X from e``）：节点常把上游异常包一层
    再抛，只看最外层会把上游错误记成 internal，污染失败率口径。
    不跟 ``__context__``：在 except 块里新抛的内部错误会带上隐式 context，跟下去会
    把「我们的 bug」误记成上游错误，方向正好反了。
    """
    for candidate in _exception_chain(exc):
        code = _classify_single(candidate)
        if code is not None:
            return code
    return ERROR_CODE_INTERNAL


def _exception_chain(exc: BaseException, depth: int = 3) -> list[BaseException]:
    """从外层往里取最多三层异常（防环）。"""
    chain: list[BaseException] = []
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen and len(chain) < depth:
        chain.append(current)
        seen.add(id(current))
        current = current.__cause__
    return chain


def _classify_single(exc: BaseException) -> str | None:
    """单个异常的分类；认不出来返回 None，交给链上的下一层。"""
    if isinstance(exc, DeadlineExceeded):
        # 我们自己的预算到点：是「等太久了」，不是「上游回错了」。它继承
        # AppException，既不是内建 TimeoutError 也不属于任何上游模块，不在链上
        # 单认一次就会按 __cause__ 落进两种错桶——调用前就没时间时 cause 为空，
        # 用户看到「处理时出现内部错误」（把超时说成我们的 bug）；重试耗尽才超时
        # 时 cause 是 SDK 异常，用户被建议去「检查服务」而不是「重试」。
        return ERROR_CODE_UPSTREAM_TIMEOUT
    if isinstance(exc, UpstreamError):
        # 客户端抛给业务层的唯一「上游坏了」类型：类型本身就是结论，不用翻 cause。
        # 形状校验用尽时 cause 是 ValueError（上游回了个没有 choices 的响应），
        # 只看 cause 会把「上游协议坏了」说成「我们的 bug」。
        return ERROR_CODE_UPSTREAM
    if isinstance(exc, TimeoutError):
        return ERROR_CODE_UPSTREAM_TIMEOUT
    module = type(exc).__module__.split(".", 1)[0]
    if module in _UPSTREAM_MODULES:
        # 上游 SDK 的超时类型类名里带 Timeout（httpx.ReadTimeout / openai.APITimeoutError）
        if "timeout" in type(exc).__name__.lower():
            return ERROR_CODE_UPSTREAM_TIMEOUT
        return ERROR_CODE_UPSTREAM
    return None


def failure_message(exc: BaseException) -> str:
    """异常 → 用户看到的那句失败说明（永远 ≤200 字、永远不含上游报文）。

    只对内部错误尝试复用一句短原因：这时异常是我们自己的代码抛的，读起来是人话
    的概率高；上游错误的 str() 基本就是网关报文，一律换成通用文案。
    """
    code = error_code_for(exc)
    reason = _short_reason(exc) if code == ERROR_CODE_INTERNAL else None
    text = f"生成失败：{reason or _GENERIC_REASONS[code]}，请稍后重试"
    return text[:FAILURE_MESSAGE_MAX_CHARS]


def _short_reason(exc: BaseException) -> str | None:
    """从异常里取一句安全短原因；取不到（空 / 太长 / 像报文）就返回 None。"""
    text = str(exc).strip()
    if not text:
        return None
    first_line = text.splitlines()[0].strip()
    if not first_line or len(first_line) > _FAILURE_REASON_MAX_CHARS:
        return None
    if any(marker in first_line for marker in _PAYLOAD_MARKERS):
        return None
    return first_line
