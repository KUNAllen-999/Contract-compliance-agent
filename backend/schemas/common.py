from typing import Any

from pydantic import BaseModel, Field


class ErrorDetail(BaseModel):
    """与 HTTP 状态分开描述的应用层错误本文（供前端与日志一致处理）。"""

    code: str = Field(..., description="稳定错误码，例如 VALIDATION_ERROR、NOT_FOUND")
    message: str = Field(..., description="给使用者／开发者阅读的说明")
    details: Any | None = Field(default=None, description="额外结构化资讯（验证栏位、追踪 id 等）")


class ErrorResponse(BaseModel):
    """统一错误外壳：与成功回应区隔，避免混用。"""

    error: ErrorDetail


def ok_response(data: BaseModel | dict[str, Any]) -> BaseModel | dict[str, Any]:
    """成功回应维持纯资料模型或 dict；错误一律走 ErrorResponse。"""
    return data
