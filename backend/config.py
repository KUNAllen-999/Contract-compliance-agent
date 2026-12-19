from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

# 专案根目录（backend/ 的上一层），供载入根目录 .env
_PROJECT_ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    """API 设定；机密与 LLM／Pinecone 等沿用专案根目录 .env（GOOGLE_API_KEY、PINECONE_* 等）。"""

    model_config = SettingsConfigDict(
        env_file=str(_PROJECT_ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    api_title: str = Field(default="agent-demo API", validation_alias="API_TITLE")
    api_version: str = Field(default="1.0.0", validation_alias="API_VERSION")
    api_host: str = Field(default="0.0.0.0", validation_alias="API_HOST")
    api_port: int = Field(default=8000, validation_alias="API_PORT")

    # 逗号分隔，例如：http://localhost:5173,http://127.0.0.1:5173
    api_cors_origins: str = Field(
        default="http://localhost:5173,http://127.0.0.1:5173",
        validation_alias="API_CORS_ORIGINS",
    )
    api_cors_origin_regex: str | None = Field(default=None, validation_alias="API_CORS_ORIGIN_REGEX")

    def cors_origin_list(self) -> list[str]:
        raw = (self.api_cors_origins or "").strip()
        if not raw:
            return []
        return [x.strip() for x in raw.split(",") if x.strip()]

    # 上传灌入（与 Streamlit 同步处理；超大档可另做背景 job）
    ingest_max_file_mb: float = Field(default=32.0, validation_alias="INGEST_MAX_FILE_MB")
    ingest_max_total_mb: float = Field(default=128.0, validation_alias="INGEST_MAX_TOTAL_MB")
    ingest_max_files: int = Field(default=20, ge=1, validation_alias="INGEST_MAX_FILES")
    # 预设仅记忆体处理；若设为路径，未来可将超大档 spill 至此并于完成后删除。
    # 目前 `ingest_service` 尚未读取此栏位（保留给背景 job 规格，参见 backend/README.md）。
    ingest_temp_dir: str | None = Field(
        default=None,
        validation_alias="INGEST_TEMP_DIR",
        description="保留栏位，目前未使用；规划作为未来背景 ingest job 的 spill-to-disk 路径。",
    )

    # 上传档案的原始档落地目录（供 /sources/download 端点使用）
    upload_store_dir: str = Field(
        default=str(_PROJECT_ROOT / "uploads"),
        validation_alias="UPLOAD_STORE_DIR",
    )

    # Admin API 保护用 Bearer token；若未设定则不验证（向后相容）
    admin_api_token: str | None = Field(
        default=None,
        validation_alias="ADMIN_API_TOKEN",
        description="若设定，/api/v1/admin/* 端点须以 Bearer token 认证",
    )


@lru_cache
def get_settings() -> Settings:
    return Settings()
