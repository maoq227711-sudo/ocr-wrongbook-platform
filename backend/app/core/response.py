"""统一 RESTful 响应信封与标准化业务异常定义。"""

from typing import Any, Generic, Optional, TypeVar

from pydantic import BaseModel

T = TypeVar("T")

# 标准化业务错误码定义
CODE_OK = 0
ERR_VALIDATION = 40001
ERR_UNAUTHORIZED = 40101
ERR_FORBIDDEN = 40301
ERR_NOT_FOUND = 40401
ERR_CONFLICT = 40901
ERR_PAYLOAD_TOO_LARGE = 41301
ERR_INTERNAL = 50001


class ApiResponse(BaseModel, Generic[T]):
    """统一接口响应信封结构。"""

    code: int = CODE_OK
    message: str = "ok"
    data: Optional[T] = None


class BusinessException(Exception):
    """可预期业务异常，由全局异常处理器转换为统一 JSON 信封返回。"""

    def __init__(self, message: str, code: int = ERR_VALIDATION, http_status: int = 400):
        super().__init__(message)
        self.message = message
        self.code = code
        self.http_status = http_status


def ok(data: Any = None, message: str = "ok") -> dict[str, Any]:
    """构造标准成功响应字典。"""
    return {"code": CODE_OK, "message": message, "data": data}
