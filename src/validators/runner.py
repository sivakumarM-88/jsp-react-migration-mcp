"""Validation runner.

Runs every validator in a fixed order for one ``FileRow``, records each
``ValidatorReport`` to ``validation_results``, and returns a summary
dict suitable for ``stage_outputs`` / the HTML report.

Order matters for readability of reports: cheap structural checks first,
shelled-out Node tools last.
"""
from __future__ import annotations

from typing import Any, List

from ..agents.base import AgentContext
from ..db.repository import FileRow, ValidationResult
from .base import Validator, ValidatorReport
from .component_compliance import ComponentComplianceValidator
from .eslint import EslintValidator
from .imports import ImportValidator
from .props import PropsValidator
from .structural_parity import StructuralParityValidator
from .syntax import SyntaxValidator


def default_validators() -> list[Validator]:
    return [
        ComponentComplianceValidator(),
        PropsValidator(),
        ImportValidator(),
        StructuralParityValidator(),
        SyntaxValidator(),
        EslintValidator(),
    ]


def run_validators(
    file: FileRow,
    ctx: AgentContext,
    *,
    validators: list[Validator] | None = None,
) -> dict[str, Any]:
    """Run all validators against ``file``, persisting results.

    Returns a dict with per-validator reports + a summary block. The
    pipeline's validate stage stores this directly into ``stage_outputs``.
    """
    vs = validators if validators is not None else default_validators()

    reports: list[dict[str, Any]] = []
    passed = 0
    failed = 0
    skipped = 0
    critical_failed = 0
    warning_failed = 0

    for v in vs:
        try:
            report: ValidatorReport = v.validate(file, ctx)
        except Exception as exc:  # noqa: BLE001 — validator bugs must not crash the pipeline
            ctx.logger.exception("validator.crashed name=%s file_id=%s", v.name, file.id)
            report = ValidatorReport(
                validator=v.name,
                passed=False,
                severity=v.severity,
                details={"reason": f"validator crashed: {exc}"},
            )

        if report.skipped:
            skipped += 1
        elif report.passed:
            passed += 1
        else:
            failed += 1
            if report.severity == "critical":
                critical_failed += 1
            elif report.severity == "warning":
                warning_failed += 1

        ctx.repo.add_validation_result(
            ValidationResult(
                file_id=file.id,
                validator=report.validator,
                passed=report.passed,
                details=_report_to_row(report),
            )
        )
        ctx.metrics.incr(
            f"validator.{report.validator}.{'pass' if report.passed else 'fail'}",
            1.0,
        )
        reports.append(_report_to_row(report))

    summary = {
        "passed": passed,
        "failed": failed,
        "skipped": skipped,
        "critical_failed": critical_failed,
        "warning_failed": warning_failed,
        "total": len(vs),
    }
    return {"summary": summary, "reports": reports}


def _report_to_row(report: ValidatorReport) -> dict[str, Any]:
    return {
        "validator": report.validator,
        "passed": report.passed,
        "severity": report.severity,
        "skipped": report.skipped,
        "skip_reason": report.skip_reason,
        "details": report.details,
    }
