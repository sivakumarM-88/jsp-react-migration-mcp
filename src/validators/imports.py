"""ImportValidator.

Rule: every import in the generated TSX must resolve to either

  1. A package declared by an enterprise component in the KB
     (e.g. ``@bank/ui-core`` from button's ``package`` field), or
  2. A standard allow-listed package (``react``, ``react-dom``, etc.), or
  3. A local relative import (``./`` or ``../``).

Anything else is flagged as a violation — the LLM invented a package
name or pulled in a non-approved dependency.

Severity is ``critical`` because an unapproved dependency will never
pass build review.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from ..agents.base import AgentContext
from ..db.repository import FileRow
from .base import Severity, ValidatorReport
from .tsx_scan import scan


_STANDARD_ALLOWED: frozenset[str] = frozenset(
    {
        "react",
        "react-dom",
        "react-dom/client",
        "react/jsx-runtime",
    }
)


class ImportValidator:
    name: str = "imports"
    severity: Severity = "critical"

    def validate(self, file: FileRow, ctx: AgentContext) -> ValidatorReport:
        if not file.output_path:
            return ValidatorReport(
                validator=self.name, passed=False, severity=self.severity,
                details={"reason": "no output_path"},
            )
        try:
            source = Path(file.output_path).read_text(encoding="utf-8")
        except OSError as exc:
            return ValidatorReport(
                validator=self.name, passed=False, severity=self.severity,
                details={"reason": f"cannot read output: {exc}"},
            )

        scanned = scan(source)

        allowed_packages = _allowed_packages(ctx)
        violations: list[dict[str, Any]] = []
        seen_packages: list[str] = []

        for imp in scanned.imports:
            pkg = imp.pkg
            seen_packages.append(pkg)
            if _is_local(pkg):
                continue
            if pkg in _STANDARD_ALLOWED:
                continue
            if _matches_allowed(pkg, allowed_packages):
                continue
            violations.append(
                {
                    "package": pkg,
                    "names": list(imp.names),
                    "default_name": imp.default_name,
                    "namespace_alias": imp.namespace_alias,
                    "reason": "not an enterprise package and not on the standard allowlist",
                }
            )

        passed = len(violations) == 0
        return ValidatorReport(
            validator=self.name,
            passed=passed,
            severity=self.severity,
            details={
                "violations": violations,
                "violation_count": len(violations),
                "packages_seen": sorted(set(seen_packages)),
                "allowed_packages": sorted(allowed_packages),
            },
        )


def _is_local(pkg: str) -> bool:
    return pkg.startswith("./") or pkg.startswith("../") or pkg.startswith("/")


def _allowed_packages(ctx: AgentContext) -> set[str]:
    return {spec.package for spec in ctx.kb.components if spec.package}


def _matches_allowed(pkg: str, allowed: set[str]) -> bool:
    """Allow ``@bank/ui-core`` AND its subpath imports like
    ``@bank/ui-core/icons`` — subpath imports resolve to the same package."""
    if pkg in allowed:
        return True
    for approved in allowed:
        if pkg.startswith(approved + "/"):
            return True
    return False
