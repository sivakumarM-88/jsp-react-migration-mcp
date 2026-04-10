"""ComponentComplianceValidator.

Every capital-letter JSX component used in the TSX output must be either:

  * a known enterprise component from the ``ComponentIndex``, or
  * declared locally in the same file (function/const component), or
  * a standard React primitive (``Fragment``, ``Suspense``, etc.)

Unknown capitalized tags are reported as violations.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from ..agents.base import AgentContext
from ..db.repository import FileRow
from .base import Severity, Validator, ValidatorReport
from .tsx_scan import scan


# React primitives that don't belong to the enterprise index
REACT_ALLOWED: frozenset[str] = frozenset(
    {"Fragment", "Suspense", "StrictMode", "Profiler", "Children"}
)

LOCAL_DECL_RE = re.compile(
    r"""(?:function|const|let|var)\s+(?P<name>[A-Z]\w*)\b"""
)


class ComponentComplianceValidator:
    name: str = "component_compliance"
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
        locally_declared = {m.group("name") for m in LOCAL_DECL_RE.finditer(source)}
        allowed_names: set[str] = set(ctx.index.names()) | REACT_ALLOWED | locally_declared

        violations: list[dict[str, Any]] = []
        used_components: set[str] = set()
        for el in scanned.elements:
            base_name = el.name.split(".")[0]  # support Namespace.Component
            used_components.add(el.name)
            if base_name in allowed_names or el.name in allowed_names:
                continue
            violations.append(
                {
                    "name": el.name,
                    "line": el.line,
                    "reason": "not in enterprise index and not declared locally",
                }
            )

        passed = len(violations) == 0
        return ValidatorReport(
            validator=self.name,
            passed=passed,
            severity=self.severity,
            details={
                "violations": violations[:50],
                "violation_count": len(violations),
                "components_used": sorted(used_components),
            },
        )
