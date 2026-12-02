"""Configuration management for Job Hunter Agent."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from dotenv import dotenv_values, load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
EXPORTS_DIR = DATA_DIR / "exports"
ENV_PATH = BASE_DIR / ".env"
DB_PATH = DATA_DIR / "job_hunter.db"

DATA_DIR.mkdir(parents=True, exist_ok=True)
EXPORTS_DIR.mkdir(parents=True, exist_ok=True)


def reload_env() -> None:
    """Reload environment variables from .env if present."""
    if ENV_PATH.exists():
        load_dotenv(ENV_PATH, override=True)


reload_env()


@dataclass
class Settings:
    """Runtime settings read from environment variables."""

    gemini_api_key: str = ""
    gemini_model: str = "gemini-2.5-flash"
    openai_api_key: str = ""
    openai_base_url: str = "https://api.openai.com/v1"
    openai_model: str = "gpt-4o-mini"
    rapidapi_key: str = ""
    adzuna_app_id: str = ""
    adzuna_app_key: str = ""
    adzuna_country: str = "in"
    port: int = 8085

    @property
    def llm_provider(self) -> str:
        """Return active LLM provider name or 'heuristic' when no key is configured."""
        if self.gemini_api_key:
            return "gemini"
        if self.openai_api_key or ("localhost" in self.openai_base_url or "127.0.0.1" in self.openai_base_url):
            return "openai"
        return "heuristic"


def get_settings() -> Settings:
    """Build current settings snapshot from environment."""
    reload_env()
    return Settings(
        gemini_api_key=os.getenv("GEMINI_API_KEY", "").strip(),
        gemini_model=os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip() or "gemini-2.5-flash",
        openai_api_key=os.getenv("OPENAI_API_KEY", "").strip(),
        openai_base_url=(os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1").strip() or "https://api.openai.com/v1").rstrip("/"),
        openai_model=os.getenv("OPENAI_MODEL", "gpt-4o-mini").strip() or "gpt-4o-mini",
        rapidapi_key=os.getenv("RAPIDAPI_KEY", "").strip(),
        adzuna_app_id=os.getenv("ADZUNA_APP_ID", "").strip(),
        adzuna_app_key=os.getenv("ADZUNA_APP_KEY", "").strip(),
        adzuna_country=os.getenv("ADZUNA_COUNTRY", "in").strip().lower() or "in",
        port=int(os.getenv("PORT", "8085") or "8085"),
    )


def save_env_updates(updates: dict[str, str]) -> Settings:
    """Persist selected configuration keys into .env and reload settings."""
    allowed_keys = {
        "GEMINI_API_KEY",
        "GEMINI_MODEL",
        "OPENAI_API_KEY",
        "OPENAI_BASE_URL",
        "OPENAI_MODEL",
        "RAPIDAPI_KEY",
        "ADZUNA_APP_ID",
        "ADZUNA_APP_KEY",
        "ADZUNA_COUNTRY",
    }
    existing = dotenv_values(ENV_PATH) if ENV_PATH.exists() else {}
    merged = {k: v for k, v in existing.items() if v is not None}
    for key, val in updates.items():
        if key in allowed_keys and val is not None:
            merged[key] = val.strip()

    lines = [f"{k}={v}" for k, v in merged.items()]
    ENV_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")
    for key, val in merged.items():
        os.environ[key] = val
    return get_settings()
