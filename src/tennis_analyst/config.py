"""Application configuration loaded from environment variables and .env."""

from __future__ import annotations

from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime settings for tennis-analyst."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    gemini_api_key: str | None = Field(default=None, alias="GEMINI_API_KEY")
    gemini_model: str = Field(default="gemini-helium", alias="GEMINI_MODEL")
    llm_provider: str = Field(default="gemini", alias="LLM_PROVIDER")
    db_path: Path = Field(default=Path("data/tennis.duckdb"), alias="TENNIS_ANALYST_DB_PATH")
    raw_dir: Path = Field(default=Path("data/raw"), alias="TENNIS_ANALYST_RAW_DIR")
    outputs_dir: Path = Field(default=Path("outputs"), alias="TENNIS_ANALYST_OUTPUTS_DIR")
    traces_dir: Path = Field(default=Path("traces"), alias="TENNIS_ANALYST_TRACES_DIR")
    tml_years: list[int] | None = Field(default=None)
    tours: list[str] = Field(default_factory=lambda: ["ATP", "WTA"])


def get_settings() -> Settings:
    """Return a freshly loaded Settings instance."""
    return Settings()
