"""Structured logging.

structlog renders to two sinks at once:

  * ``logs/migration.jsonl`` — newline-delimited JSON for machine consumption
  * console — pretty (Rich) output for humans, only at INFO+

The Anthropic API key (and any field whose name contains ``api_key`` or
``secret``) is redacted before any sink sees it.
"""
from __future__ import annotations

import logging
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import structlog
from structlog.types import EventDict, Processor

_REDACT_KEYS = ("api_key", "secret", "token", "password")
_CONFIGURED = False


def _redact(_: Any, __: str, event_dict: EventDict) -> EventDict:
    for key in list(event_dict.keys()):
        lower = key.lower()
        if any(needle in lower for needle in _REDACT_KEYS):
            event_dict[key] = "<redacted>"
    return event_dict


def _add_iso_timestamp(_: Any, __: str, event_dict: EventDict) -> EventDict:
    event_dict["ts"] = datetime.now(timezone.utc).isoformat()
    return event_dict


def configure_logging(
    *,
    logs_dir: Path,
    level: str = "INFO",
    json_to_file: bool = True,
) -> None:
    """Idempotent global logging setup."""
    global _CONFIGURED
    if _CONFIGURED:
        return

    logs_dir.mkdir(parents=True, exist_ok=True)

    numeric_level = getattr(logging, level.upper(), logging.INFO)

    # Clean any pre-existing handlers (pytest captures, etc. play nicer)
    root = logging.getLogger()
    root.handlers.clear()
    root.setLevel(numeric_level)

    # File sink (JSON)
    if json_to_file:
        file_handler = logging.FileHandler(
            logs_dir / "migration.jsonl", encoding="utf-8"
        )
        file_handler.setLevel(numeric_level)
        file_handler.setFormatter(logging.Formatter("%(message)s"))
        root.addHandler(file_handler)

    # Console sink (pretty), only when stderr is a TTY or explicitly forced
    console_handler = logging.StreamHandler(sys.stderr)
    console_handler.setLevel(numeric_level)
    console_handler.setFormatter(logging.Formatter("%(message)s"))
    root.addHandler(console_handler)

    is_tty = sys.stderr.isatty() and os.environ.get("MIG_FORCE_PLAIN_LOG") != "1"

    shared_processors: list[Processor] = [
        structlog.contextvars.merge_contextvars,
        structlog.processors.add_log_level,
        _add_iso_timestamp,
        _redact,
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
    ]

    structlog.configure(
        processors=shared_processors
        + [
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.make_filtering_bound_logger(numeric_level),
        cache_logger_on_first_use=True,
    )

    json_renderer = structlog.processors.JSONRenderer(sort_keys=True)
    pretty_renderer = (
        structlog.dev.ConsoleRenderer(colors=True)
        if is_tty
        else structlog.processors.JSONRenderer(sort_keys=True)
    )

    file_formatter = structlog.stdlib.ProcessorFormatter(
        processor=json_renderer,
        foreign_pre_chain=shared_processors,
    )
    console_formatter = structlog.stdlib.ProcessorFormatter(
        processor=pretty_renderer,
        foreign_pre_chain=shared_processors,
    )

    if json_to_file:
        file_handler.setFormatter(file_formatter)
    console_handler.setFormatter(console_formatter)

    _CONFIGURED = True


def get_logger(name: str | None = None) -> structlog.stdlib.BoundLogger:
    return structlog.get_logger(name)
