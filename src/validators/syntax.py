"""SyntaxValidator — shells out to ``npx tsc --noEmit``.

If ``node`` / ``npx`` are unavailable, or the project template hasn't been
set up yet, the validator records itself as ``skipped`` with a reason.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from ..agents.base import AgentContext
from ..db.repository import FileRow
from .base import Severity, Validator, ValidatorReport
from .project_template import ensure_output_project
from .subprocess_sandbox import run_command, which


class SyntaxValidator:
    name: str = "syntax"
    severity: Severity = "critical"

    def validate(self, file: FileRow, ctx: AgentContext) -> ValidatorReport:
        if not file.output_path:
            return ValidatorReport(
                validator=self.name,
                passed=False,
                severity=self.severity,
                details={"reason": "no output_path"},
            )

        if which("node") is None or which("npx") is None:
            return ValidatorReport(
                validator=self.name,
                passed=True,
                severity=self.severity,
                skipped=True,
                skip_reason="node/npx not available on PATH",
            )

        project_dir = ensure_output_project(ctx.settings.output_path)

        result = run_command(
            argv=["npx", "--yes", "tsc", "--noEmit", str(Path(file.output_path))],
            cwd=project_dir,
            timeout_s=120.0,
        )

        passed = result.returncode == 0 and not result.timed_out
        details: dict[str, Any] = {
            "returncode": result.returncode,
            "timed_out": result.timed_out,
            "stdout": result.stdout[-4000:],
            "stderr": result.stderr[-4000:],
        }
        return ValidatorReport(
            validator=self.name,
            passed=passed,
            severity=self.severity,
            details=details,
        )
