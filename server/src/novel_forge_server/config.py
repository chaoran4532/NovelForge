from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_prefix="NOVEL_FORGE_",
        extra="ignore",
    )

    openai_api_key: str | None = None
    openai_model: str = "gpt-4.1-mini"
    openai_base_url: str | None = None
    trace_dir: Path = Field(default=Path("traces"))
    index_db_path: Path = Field(default=Path("data/novel_forge.sqlite"))
    vector_index_enabled: bool = True
    chroma_path: Path = Field(default=Path("data/chroma"))
    chroma_collection: str = "novel_forge_chunks"
    embedding_api_key: str | None = None
    embedding_base_url: str | None = None
    embedding_model: str = "text-embedding-3-small"
    embedding_batch_size: int = 64
    api_key: str | None = None
    max_output_tokens: int = 1200
    cors_allow_origins: list[str] = Field(default_factory=lambda: ["app://obsidian.md", "http://localhost"])


@lru_cache
def get_settings() -> Settings:
    return Settings()
