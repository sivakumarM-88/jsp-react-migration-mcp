"""Application configuration.

Settings are loaded from (in increasing precedence):
  1. Defaults defined here
  2. ``config.yaml`` in the workspace root (if present)
  3. Environment variables prefixed ``MIG_``

This tool does NOT call any LLM provider directly. All LLM reasoning is
driven by GitHub Copilot Chat (or another MCP client) through the MCP
server exposed by :mod:`src.mcp_server`. There is therefore no API key
to configure — the developer's existing Copilot subscription is the only
credential.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Frozen-after-load settings object passed throughout the app."""

    model_config = SettingsConfigDict(
        env_prefix="MIG_",
        env_file=".env",
        extra="ignore",
        case_sensitive=False,
    )

    # Filesystem layout (relative paths resolve against ``workspace_root``)
    workspace_root: Path = Field(default_factory=Path.cwd)
    source_dir: Path = Path("source")
    output_dir: Path = Path("output")
    kb_dir: Path = Path("knowledge-base")
    state_dir: Path = Path("state")
    reports_dir: Path = Path("reports")
    logs_dir: Path = Path("logs")
    db_path: Path = Path("state/migration.db")

    # Model hints (recorded in run metadata + shown in reports, not used to
    # call an API). Useful when a migration run needs to note which Copilot
    # model the developer had selected.
    preferred_model: str = "claude-sonnet-4-5"
    fallback_model: str = "claude-opus-4-6"

    # Worker / orchestration (deterministic stages only: parse, analyze,
    # validate. The migrate stage is driven externally via MCP.)
    workers: int = 4
    worker_heartbeat_s: int = 30
    stale_claim_threshold_s: int = 300
    max_attempts: int = 3

    # Migration payload caps
    max_prompt_source_bytes: int = 20_000
    max_candidate_components: int = 12

    # Validator timeouts
    tsc_timeout_s: float = 120.0
    eslint_timeout_s: float = 90.0

    # Logging
    log_level: str = "INFO"
    log_json: bool = True

    @field_validator("workers", "max_attempts")
    @classmethod
    def _positive(cls, v: int) -> int:
        if v <= 0:
            raise ValueError("must be > 0")
        return v

    # ---- Resolved (absolute) path helpers ----

    def _abs(self, p: Path) -> Path:
        return p if p.is_absolute() else (self.workspace_root / p).resolve()

    @property
    def source_path(self) -> Path:
        return self._abs(self.source_dir)

    @property
    def output_path(self) -> Path:
        return self._abs(self.output_dir)

    @property
    def kb_path(self) -> Path:
        return self._abs(self.kb_dir)

    @property
    def state_path(self) -> Path:
        return self._abs(self.state_dir)

    @property
    def reports_path(self) -> Path:
        return self._abs(self.reports_dir)

    @property
    def logs_path(self) -> Path:
        return self._abs(self.logs_dir)

    @property
    def db_file(self) -> Path:
        return self._abs(self.db_path)

    def ensure_dirs(self) -> None:
        for p in (
            self.source_path,
            self.output_path,
            self.kb_path,
            self.state_path,
            self.reports_path / "validation",
            self.logs_path,
            self.db_file.parent,
        ):
            p.mkdir(parents=True, exist_ok=True)


def load_settings(config_file: Path | None = None) -> Settings:
    """Load settings from ``config.yaml`` (optional) + ``MIG_*`` env vars."""
    yaml_data: dict[str, Any] = {}
    cfg = config_file or Path("config.yaml")
    if cfg.exists():
        with cfg.open("r", encoding="utf-8") as fh:
            loaded = yaml.safe_load(fh) or {}
            if not isinstance(loaded, dict):
                raise ValueError(f"{cfg} must be a YAML mapping at the top level")
            yaml_data = loaded

    return Settings(**yaml_data)
