from pydantic import BaseModel, Field


class StubInfoResponse(BaseModel):
    """最小范例端点：确认路由与设定载入。"""

    message: str = Field(default="stub")
    api_version: str
