"""Application settings loaded exclusively from environment variables and .env files."""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    """Typed runtime configuration validated at process startup."""

    model_config = SettingsConfigDict(
        env_file=str(PROJECT_ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_env: Literal["local", "test", "production"] = "local"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"

    database_path: Path = Field(default=Path("data/enterprise.db"))
    checkpoints_db_path: Path = Field(default=Path("data/checkpoints.db"))
    sop_base_dir: Path = Field(default=Path("data/sops"))
    sop_max_file_bytes: int = Field(default=5_242_880, ge=1024, le=52_428_800)

    ollama_base_url: str = Field(default="http://localhost:11434")
    ollama_model: str = Field(default="qwen2.5:3b")
    ollama_num_ctx: int = Field(default=4096, ge=512, le=8192)
    ollama_num_predict: int = Field(default=512, ge=64, le=2048)
    ollama_timeout_seconds: int = Field(default=45, ge=5, le=300)
    ollama_max_concurrency: int = Field(default=1, ge=1, le=4)

    gemini_api_key: str | None = Field(default=None, repr=False)
    gemini_model: str = Field(default="gemini-3.8-flash")
    llm_primary_provider: Literal["ollama", "gemini"] = Field(default="ollama")

    cors_allow_origins: str = Field(default="http://localhost:3000,http://127.0.0.1:3000")
    cors_origin_regex: str | None = Field(default=None)

    def cors_origins_list(self) -> list[str]:
        """Parse comma-separated CORS origins into a normalized non-empty list."""
        return [
            origin.strip().rstrip("/")
            for origin in self.cors_allow_origins.split(",")
            if origin.strip()
        ]

    @field_validator("database_path", "checkpoints_db_path", "sop_base_dir", mode="after")
    @classmethod
    def _resolve_relative_to_root(cls, value: Path) -> Path:
        """Anchor relative filesystem paths to the repository root for stdio MCP safety."""
        if value.is_absolute():
            return value.resolve()
        return (PROJECT_ROOT / value).resolve()

    @field_validator("gemini_api_key", "cors_origin_regex", mode="before")
    @classmethod
    def _normalize_blank_optional_str(cls, value: object) -> str | None:
        """Treat empty string environment placeholders as unset."""
        if value is None:
            return None
        if isinstance(value, str):
            stripped = value.strip()
            return stripped if stripped else None
        raise ValueError("optional string field must be a string or None")


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached runtime settings instance."""
    return Settings()
