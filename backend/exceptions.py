"""业务异常。

都继承 FastAPI 的 HTTPException，因此路由里直接 raise 就会被
`middleware.error_handler` 统一渲染成 {code, message, trace_id}，
路由代码不用自己拼 JSONResponse。
"""

from fastapi import HTTPException, status

# starlette 新版把 HTTP_422_UNPROCESSABLE_ENTITY 改名为 CONTENT 并标了弃用，
# 这里优先用新名字，老版本回退到旧名字（getattr 的默认值会被立即求值，故分两步）
_HTTP_422 = getattr(status, "HTTP_422_UNPROCESSABLE_CONTENT", None)
if _HTTP_422 is None:  # pragma: no cover - 仅老版本 starlette 走到
    _HTTP_422 = status.HTTP_422_UNPROCESSABLE_ENTITY


class AppException(HTTPException):
    """所有业务异常的基类，便于上层用一个 except 兜住。"""


class AuthException(AppException):
    def __init__(self, detail: str = "认证失败"):
        super().__init__(status_code=status.HTTP_401_UNAUTHORIZED, detail=detail)


class PermissionException(AppException):
    def __init__(self, detail: str = "无权限"):
        super().__init__(status_code=status.HTTP_403_FORBIDDEN, detail=detail)


class NotFoundException(AppException):
    def __init__(self, detail: str = "资源不存在"):
        super().__init__(status_code=status.HTTP_404_NOT_FOUND, detail=detail)


class ValidationError(AppException):
    def __init__(self, detail: str = "请求参数错误"):
        super().__init__(status_code=_HTTP_422, detail=detail)


class BadRequestError(AppException):
    """400：参数或状态不合规，且契约要求「坏请求」而不是「无法处理的实体」。

    与 ValidationError（422）的区别只是状态码，分开是因为试题集接口的规格
    （docs/quiz-set-design.md §4）明确写了 400，而其他模块沿用 422，两边都不能改。
    """

    def __init__(self, detail: str = "请求参数错误"):
        super().__init__(status_code=status.HTTP_400_BAD_REQUEST, detail=detail)


class ConflictError(AppException):
    """409：请求本身合法，但**当前状态**不允许这个动作（例如重判一个已判完的行）。

    与 400 的分界：400 是「这么传就不对」，409 是「传得对，但现在不行」。用户看到
    的是「已判完或正在判卷」，刷新一下就能知道该不该点——把这种状态冲突报成 400 会让
    前端把它当成参数错误，连重试入口都藏起来。
    """

    def __init__(self, detail: str = "当前状态不允许这个操作"):
        super().__init__(status_code=status.HTTP_409_CONFLICT, detail=detail)


class UpstreamError(AppException):
    """上游（LLM / embedding / 任何外部接口）调用失败：对用户就是 503。

    单独开一个类型，是为了让业务层能用 `except UpstreamError` 把「上游挂了」和
    自己的 4xx 分开；它仍是 AppException，所以中间件会把它渲染成
    {code, message, trace_id}，不会冒出 SDK 的异常族变成英文 500。

    只由 `llm.policy.call_with_policy` 抛（重试用尽或不可重试），别处不要手工造。
    """

    def __init__(self, detail: str = "上游服务暂时不可用，请稍后重试"):
        super().__init__(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=detail)


class DeadlineExceeded(AppException):
    """整次外部调用的时间预算用完了：调之前就没时间，或者退避会睡过预算。

    刻意**不是** UpstreamError 的子类：日志与告警里「上游回错了」和「我们没时间了」
    是两种故障（前者重试、后者加预算或减并发），混成一个类型就分不出来了。
    对外同样是可读的 5xx（504），不是 500。
    """

    def __init__(self, detail: str = "上游调用超出时间预算"):
        super().__init__(status_code=status.HTTP_504_GATEWAY_TIMEOUT, detail=detail)
