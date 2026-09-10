"""Lazy runtime configuration with zero import-time side effects."""

from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path
from typing import Iterator, Optional

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    """Application settings loaded from environment or `.env` on demand."""

    gemini_api_key: str = Field(
        default="",
        validation_alias=AliasChoices("GEMINI_API_KEY", "gemini_api_key"),
    )
    obsidian_vault_location: str = Field(
        default="./.storage/vault",
        validation_alias=AliasChoices(
            "OBSIDIAN_VAULT_LOCATION",
            "OBSIDIAN_VAULT_PATH",
            "obsidian_vault_location",
        ),
    )
    storage_dir: str = Field(
        default="./.storage",
        validation_alias=AliasChoices("STORAGE_DIR", "storage_dir"),
    )
    ocr_provider: str = Field(
        default="gemini",
        validation_alias=AliasChoices("OCR_PROVIDER", "ocr_provider"),
    )
    gemini_model: str = Field(
        default="gemini-flash-latest",
        validation_alias=AliasChoices("GEMINI_MODEL", "gemini_model"),
    )
    embed_model: str = Field(
        default="BAAI/bge-small-en-v1.5",
        validation_alias=AliasChoices("EMBED_MODEL", "embed_model"),
    )
    ollama_base_url: str = Field(
        default="http://127.0.0.1:11434",
        validation_alias=AliasChoices("OLLAMA_BASE_URL", "ollama_base_url"),
    )

    model_config = {
        "env_file": ".env",
        "env_file_encoding": "utf-8",
        "extra": "ignore",
    }

    @property
    def vault_path(self) -> Path:
        return Path(self.obsidian_vault_location).resolve()

    @property
    def storage_path(self) -> Path:
        return Path(self.storage_dir).resolve()

    @property
    def atlas_db_path(self) -> Path:
        return self.storage_path / "atlas.db"

    @property
    def lancedb_path(self) -> Path:
        return self.storage_path / "lancedb"

    def ensure_storage_dir(self) -> Path:
        """Creates `storage_path` on disk when a caller explicitly needs to write."""
        path = self.storage_path
        path.mkdir(parents=True, exist_ok=True)
        return path

    def require_gemini_key(self) -> str:
        """Returns configured Gemini API key or raises a clear error."""
        if not self.gemini_api_key.strip():
            raise RuntimeError(
                "GEMINI_API_KEY is not configured. Set it in .env or environment variables."
            )
        return self.gemini_api_key


_override: Optional[Settings] = None


@lru_cache(maxsize=1)
def _default_settings() -> Settings:
    return Settings()


def get_settings() -> Settings:
    """Returns active settings, honoring test/runtime overrides."""
    if _override is not None:
        return _override
    return _default_settings()


def reset_settings() -> None:
    """Clears active override and cached default settings."""
    global _override
    _override = None
    _default_settings.cache_clear()


@contextmanager
def override_settings(settings: Settings) -> Iterator[Settings]:
    """Temporarily replaces active settings within a `with` block."""
    global _override
    previous = _override
    _override = settings
    try:
        yield settings
    finally:
        _override = previous
