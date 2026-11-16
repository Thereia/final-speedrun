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
