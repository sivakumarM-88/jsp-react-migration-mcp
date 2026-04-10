"""EslintValidator — shells out to ``npx eslint``.

Non-critical: an eslint failure warns but does not block the pipeline. This
matches real-world migrations where you want lint issues in the report but
don't want to park a file in ``needs_human`` over stylistic nits.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from ..agents.base import AgentContext
from ..db.repository import FileRow
from .base import Severity, Validator, ValidatorReport
from .project_template import ensure_output_project
from .subprocess_sandbox import run_command, which


class EslintValidator:
    name: str = "eslint"
    severity: Severity = "warning"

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
            argv=["npx", "--yes", "eslint", "--format", "json", str(Path(file.output_path))],
            cwd=project_dir,
            timeout_s=90.0,
        )

        # eslint returns 0 for clean, 1 for lint errors, other for crashes
        passed = result.returncode in (0,)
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
