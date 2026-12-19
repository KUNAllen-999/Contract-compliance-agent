from __future__ import annotations

import logging
import os
from functools import lru_cache

import httpx
from fastapi import APIRouter

from backend.api.deps import SettingsDep
from backend.schemas.health import HealthResponse

logger = logging.getLogger(__name__)

router = APIRouter(tags=["health"])


def _check_ollama() -> bool:
    """探测 Ollama /api/tags，确认服务可达。"""
    base = os.getenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434").rstrip("/")
    # 移除 /v1 后缀，Ollama 原生 API 在根路径
    if base.endswith("/v1"):
        base = base[:-3].rstrip("/")
    try:
        r = httpx.get(f"{base}/api/tags", timeout=3.0)
        return r.status_code == 200
    except Exception as e:
        logger.info("Ollama health probe failed: %s", e)
        return False


@lru_cache(maxsize=1)
def _get_pinecone_client(api_key: str):
    """快取 Pinecone client，避免每次 /health 都重新建连线。

    lru_cache 以 api_key 为 key；若 key 变动会自然重建。
    """
    from pinecone import Pinecone
    return Pinecone(api_key=api_key)


def _check_pinecone() -> bool:
    """尝试列出 Pinecone indexes，确认 API key 有效且服务可达。"""
    try:
        api_key = os.getenv("PINECONE_API_KEY", "")
        if not api_key:
            return False
        pc = _get_pinecone_client(api_key)
        pc.list_indexes()
        return True
    except Exception as e:
        logger.info("Pinecone health probe failed: %s", e)
        return False


@router.get("/health", response_model=HealthResponse)
def health(settings: SettingsDep) -> HealthResponse:
    provider = os.getenv("CHAT_PROVIDER", "").strip().lower()
    deps: dict[str, str] = {}

    # 只在使用 Ollama 时才探测（Gemini/Groq 不在本机）
    if provider in ("ollama", "local", ""):
        deps["ollama"] = "ok" if _check_ollama() else "unreachable"

    if os.getenv("PINECONE_API_KEY", ""):
        deps["pinecone"] = "ok" if _check_pinecone() else "unreachable"

    overall = "ok" if all(v == "ok" for v in deps.values()) else "degraded"
    return HealthResponse(
        status=overall,
        service="agent-demo-api",
        version=settings.api_version,
        deps=deps,
    )
