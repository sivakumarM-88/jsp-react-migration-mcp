"""StructuralParityValidator.

Heuristic comparison between the source JSP and the generated TSX:

  * form count:   JSP forms vs. TSX ``<form>`` or equivalent components
  * input count:  JSP form inputs vs. TSX inputs (or enterprise
                  input components: any component with category "form")
  * include count:  JSP ``<jsp:include>`` targets vs. TSX imports of
                    local relative modules

If the TSX is missing structure, we warn — it's a heuristic, not a proof.
Severity is ``warning`` so a parity gap doesn't block the pipeline.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from ..agents.base import AgentContext
from ..db.repository import FileRow
from .base import Severity, ValidatorReport
from .tsx_scan import scan


# Enterprise components whose category marks them as form/input. These are
# looked up dynamically from the KB index, not hard-coded.
_FORM_CATEGORIES = {"form", "input", "select", "button"}


class StructuralParityValidator:
    name: str = "structural_parity"
    severity: Severity = "warning"

    def validate(self, file: FileRow, ctx: AgentContext) -> ValidatorReport:
        if not file.output_path:
            return ValidatorReport(
                validator=self.name, passed=False, severity=self.severity,
                details={"reason": "no output_path"},
            )
        if file.migration_type != "jsp_to_react":
            return ValidatorReport(
                validator=self.name, passed=True, severity=self.severity,
                skipped=True, skip_reason="only applies to jsp_to_react",
            )

        try:
            tsx_source = Path(file.output_path).read_text(encoding="utf-8")
        except OSError as exc:
            return ValidatorReport(
                validator=self.name, passed=False, severity=self.severity,
                details={"reason": f"cannot read output: {exc}"},
            )

        jsp_counts = _jsp_structure_counts(file, ctx)
        tsx_counts = _tsx_structure_counts(tsx_source, ctx)

        # A "parity gap" is any TSX count strictly less than the JSP count.
        gaps: list[dict[str, Any]] = []
        for key in ("forms", "inputs", "includes"):
            jsp_v = jsp_counts[key]
            tsx_v = tsx_counts[key]
            if tsx_v < jsp_v:
                gaps.append(
                    {
                        "kind": key,
                        "jsp_count": jsp_v,
                        "tsx_count": tsx_v,
                        "missing": jsp_v - tsx_v,
                    }
                )

        passed = len(gaps) == 0
        return ValidatorReport(
            validator=self.name,
            passed=passed,
            severity=self.severity,
            details={
                "jsp_counts": jsp_counts,
                "tsx_counts": tsx_counts,
                "gaps": gaps,
            },
        )


def _jsp_structure_counts(file: FileRow, ctx: AgentContext) -> dict[str, int]:
    nodes = ctx.repo.get_ast_nodes(file.id)
    forms = sum(1 for n in nodes if n.node_type == "form")
    inputs = sum(1 for n in nodes if n.node_type == "form_input")
    includes = sum(1 for n in nodes if n.node_type == "include")
    return {"forms": forms, "inputs": inputs, "includes": includes}


def _tsx_structure_counts(source: str, ctx: AgentContext) -> dict[str, int]:
    scanned = scan(source)

    form_like = 0
    input_like = 0

    for el in scanned.elements:
        base = el.name.split(".")[0]
        if base.lower() == "form":
            form_like += 1
            continue
        spec = ctx.index.get(base)
        if spec is None:
            # Lowercase HTML element?
            if base.lower() in ("input", "select", "textarea", "button"):
                input_like += 1
            continue
        if spec.category.lower() == "form":
            form_like += 1
        if spec.category.lower() in _FORM_CATEGORIES:
            input_like += 1

    # Local relative imports approximate JSP includes.
    includes = 0
    for imp in scanned.imports:
        if imp.pkg.startswith("./") or imp.pkg.startswith("../"):
            includes += 1

    return {"forms": form_like, "inputs": input_like, "includes": includes}
