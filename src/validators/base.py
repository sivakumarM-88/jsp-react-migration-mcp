"""Validator protocol and shared types."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol

from ..agents.base import AgentContext
from ..db.repository import FileRow


Severity = Literal["critical", "warning", "info"]


@dataclass
class ValidatorReport:
    validator: str
    passed: bool
    severity: Severity = "critical"
    details: dict[str, Any] = field(default_factory=dict)
    skipped: bool = False
    skip_reason: str = ""


class Validator(Protocol):
    name: str
    severity: Severity

    def validate(self, file: FileRow, ctx: AgentContext) -> ValidatorReport: ...
