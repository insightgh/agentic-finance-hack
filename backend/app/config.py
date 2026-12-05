"""Application configuration.

Environment variable names are Rewind application conventions; adapters map them onto
each sponsor SDK's own configuration.  Secrets are never logged or sent to the frontend.
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_ROOT = Path(__file__).resolve().parents[1]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(str(REPO_ROOT / ".env"), str(BACKEND_ROOT / ".env")),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_env: str = "development"
    demo_mode: bool = True

    mongodb_uri: str = "mongodb://127.0.0.1:27017/?replicaSet=rs0&directConnection=true"
    mongodb_database: str = "rewind"

    gemini_api_key: str = ""
    gemini_model: str = "gemini-4-hydrogen"
    gemini_thinking_level: str = "low"
    gemini_timeout_s: float = 45.0
    gemini_embedding_model: str = "gemini/gemini-embedding-001"

    cognee_api_key: str = ""
    cognee_base_url: str = ""
    # Self-hosted Cognee SDK (embedded) uses its own LLM; we point it at Gemini by default.
    cognee_mode: str = "auto"  # auto | sdk | cloud | off
    cognee_data_dir: str = str(REPO_ROOT / ".local" / "cognee")

    archil_api_key: str = ""
    archil_region: str = ""
    archil_base_url: str = ""
    sandbox_timeout_s: float = 60.0

    # Nimble (live web data): pins real market context (SOFR, Fed holiday calendar) into simulation snapshots.
    nimble_api_key: str = ""
    nimble_base_url: str = ""
    nimble_timeout_s: float = 45.0
    market_context_ttl_hours: int = 12

    memory_provider: str = "cognee"     # cognee | local
    market_data_provider: str = "nimble"  # nimble | local
    sandbox_provider: str = "archil"    # archil | local
    reasoning_provider: str = "gemini"  # gemini | local
    database_provider: str = "mongodb"

    # Trusted synthetic evidence issuer (HMAC key). Only evidence signed with this key is "verified".
    evidence_signing_key: str = "rewind-demo-synthetic-issuer-key"
    trusted_evidence_sources: str = "synthetic-bank-remittance-feed"

    scenario_date: str = "2026-12-05"
    approval_ttl_minutes: int = 30
    demo_step_delay_ms: int = Field(default=0, description="Presentation pacing between recovery stages (0 in tests).")
    enable_change_streams: bool = True
    admin_token: str = "rewind-demo-admin"

    frontend_url: str = "http://localhost:5173"
    backend_port: int = 8000

    @property
    def trusted_sources(self) -> set[str]:
        return {s.strip() for s in self.trusted_evidence_sources.split(",") if s.strip()}


@lru_cache
def get_settings() -> Settings:
    return Settings()
