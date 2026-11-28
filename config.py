"""Central, typed configuration for DataPilot.

Values come from environment variables (or a local `.env` file). Nothing secret
is hard-coded. `get_settings()` is cached so every module sees one instance.
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parent


def _clean_key(text: str) -> str:
    """Accept the common ways a key gets pasted into the key file:
    'sk-...', 'OPENAI_API_KEY=sk-...', 'OPENAI_API_KEY = "sk-..."', with stray spaces/newlines."""
    key = text.strip()
    if "=" in key and key.split("=", 1)[0].strip().upper() in {"OPENAI_API_KEY", "OPENAI_KEY", "API_KEY"}:
        key = key.split("=", 1)[1]
    return key.strip().strip("\"'").strip()


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # LLM provider
    llm_provider: Literal["openai"] = "openai"
    # The key is read from a separate, git-ignored file (default: secrets/openai_api_key.txt; in Docker
    # Compose it is mounted as a secret at /run/secrets/openai_api_key). If that file is missing or empty,
    # the OPENAI_API_KEY environment variable is used as a fallback. Never put the key in code.
    openai_api_key_file: Path = PROJECT_ROOT / "secrets" / "openai_api_key.txt"
    openai_api_key: SecretStr | None = None
    openai_model: str = "gpt-4.1-mini"
    openai_base_url: str | None = None
    llm_temperature: float = Field(0.1, ge=0.0, le=2.0)

    # Workflow limits
    max_agent_messages: int = Field(12, ge=4, le=100)
    max_execution_attempts: int = Field(4, ge=1, le=20)
    max_concurrent_analyses: int = Field(3, ge=1, le=50)   # across all users of this server
    human_approval_timeout_s: int = Field(7200, ge=60)      # waiting for Approve/Request changes
    max_questions_per_hour: int = Field(30, ge=1, le=10_000)  # per browser session (LLM cost control)

    # Access control: when set, the whole app requires this password (strongly recommended on a VPS)
    app_password: SecretStr | None = None

    # Sandbox
    sandbox_mode: Literal["local", "remote"] = "local"
    sandbox_image: str = "datapilot-sandbox:latest"
    sandbox_runner_url: str = "http://sandbox-runner:8800"
    sandbox_runner_token: SecretStr | None = None
    execution_timeout: int = Field(60, ge=5, le=600)
    sandbox_memory_limit: str = "512m"
    sandbox_cpu_limit: float = Field(1.0, gt=0.0, le=8.0)

    # Uploads
    max_upload_size_mb: int = Field(25, ge=1, le=500)
    max_upload_rows: int = Field(1_000_000, ge=1)

    # Paths / logging
    output_dir: Path = PROJECT_ROOT / "outputs"
    log_level: str = "INFO"

    @field_validator("openai_base_url", "openai_api_key", "sandbox_runner_token", "app_password", mode="before")
    @classmethod
    def _blank_to_none(cls, v):
        # `OPENAI_API_KEY=` (as copied from .env.example) must count as "not configured".
        if v is None or (isinstance(v, str) and not v.strip()):
            return None
        return v

    @model_validator(mode="after")
    def _load_key_from_file(self) -> "Settings":
        path = self.openai_api_key_file
        if not path.is_absolute():
            path = (PROJECT_ROOT / path).resolve()
        if path.is_file():
            try:
                key = _clean_key(path.read_text(encoding="utf-8-sig"))
            except OSError as exc:
                # e.g. a Docker secret mounted with the host file's owner (root, 600) while the app runs as
                # uid 10000. Never crash the app over this: fall back to OPENAI_API_KEY and say what to fix.
                import logging
                logging.getLogger(__name__).warning(
                    "Cannot read the OpenAI key file %s (%s). Fix: on the host run "
                    "'chown 10000:10000 secrets/openai_api_key.txt && chmod 600 secrets/openai_api_key.txt'.",
                    path, type(exc).__name__)
                key = ""
            if key:
                self.openai_api_key = SecretStr(key)
        return self

    @field_validator("output_dir", mode="after")
    @classmethod
    def _absolute_output_dir(cls, v: Path) -> Path:
        return v if v.is_absolute() else (PROJECT_ROOT / v).resolve()

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_size_mb * 1024 * 1024

    @property
    def sessions_dir(self) -> Path:
        return self.output_dir / "sessions"

    def ensure_dirs(self) -> None:
        for sub in ("charts", "reports", "scripts", "sessions"):
            (self.output_dir / sub).mkdir(parents=True, exist_ok=True)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    settings = Settings()
    settings.ensure_dirs()
    return settings
