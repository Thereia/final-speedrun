
from fastapi import HTTPException, status

_HTTP_422 = getattr(status, "HTTP_422_UNPROCESSABLE_CONTENT", None)
if _HTTP_422 is None:  # pragma: no cover - 仅老版本 starlette 走到
    _HTTP_422 = status.HTTP_422_UNPROCESSABLE_ENTITY


class AppException(HTTPException):
    pass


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

    def __init__(self, detail: str = "请求参数错误"):
        super().__init__(status_code=status.HTTP_400_BAD_REQUEST, detail=detail)


class ConflictError(AppException):

    def __init__(self, detail: str = "当前状态不允许这个操作"):
        super().__init__(status_code=status.HTTP_409_CONFLICT, detail=detail)


class UpstreamError(AppException):

    def __init__(self, detail: str = "上游服务暂时不可用，请稍后重试"):
        super().__init__(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=detail)


class DeadlineExceeded(AppException):

    def __init__(self, detail: str = "上游调用超出时间预算"):
        super().__init__(status_code=status.HTTP_504_GATEWAY_TIMEOUT, detail=detail)
