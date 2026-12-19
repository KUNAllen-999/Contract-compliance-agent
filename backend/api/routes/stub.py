from fastapi import APIRouter

from backend.api.deps import SettingsDep
from backend.schemas.stub import StubInfoResponse

router = APIRouter(prefix="/api/v1", tags=["stub"])


@router.get("/info", response_model=StubInfoResponse)
def stub_info(settings: SettingsDep) -> StubInfoResponse:
    """最小可运行范例：后续可改为真实 chat／ingest 端点。"""
    return StubInfoResponse(message="stub", api_version=settings.api_version)
