"""PropsValidator.

For every enterprise component used in the TSX:

  1. Check that every ``required`` prop from the ``ComponentSpec`` is
     either passed as an attribute or spread from an object.
  2. Light type sanity: string literals should go to ``string`` props,
     numeric literals to ``number`` props, ``true``/``false`` to
     ``boolean`` props. We do NOT try to be a type checker — tsc handles
     that. This validator catches the easy mistakes that tsc would flag
     as cryptic errors.

Severity is ``critical`` for missing required props (these will crash at
runtime) and ``warning`` for type mismatches.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from ..agents.base import AgentContext
from ..db.repository import FileRow
from ..kb.models import ComponentSpec
from .base import Severity, ValidatorReport
from .tsx_scan import JsxElement, scan


_TRUTHY_LITERALS = {"true", "false"}


class PropsValidator:
    name: str = "props"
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

        missing_required: list[dict[str, Any]] = []
        type_mismatches: list[dict[str, Any]] = []
        checked: list[str] = []

        for el in scanned.elements:
            base = el.name.split(".")[0]
            spec = ctx.index.get(base)
            if spec is None:
                continue
            checked.append(el.name)

            for prop in spec.required_props:
                if prop.name in el.props:
                    continue
                # Allow spreads — if the component has ``{...props}`` we
                # assume the caller forwards everything. This is a heuristic
                # to avoid false positives on wrapper components.
                if _has_spread(el):
                    continue
                missing_required.append(
                    {
                        "component": el.name,
                        "line": el.line,
                        "missing_prop": prop.name,
                        "prop_type": prop.type,
                    }
                )

            for prop in spec.props:
                if prop.name not in el.props:
                    continue
                value = el.props[prop.name]
                # Shorthand boolean: `<Comp enabled />`
                if value is True:
                    if prop.type not in ("boolean", "bool", "any"):
                        type_mismatches.append(
                            {
                                "component": el.name,
                                "line": el.line,
                                "prop": prop.name,
                                "expected": prop.type,
                                "got": "boolean (shorthand)",
                            }
                        )
                    continue
                mismatch = _check_literal(value, prop.type)
                if mismatch is not None:
                    type_mismatches.append(
                        {
                            "component": el.name,
                            "line": el.line,
                            "prop": prop.name,
                            "expected": prop.type,
                            "got": mismatch,
                        }
                    )

        passed = len(missing_required) == 0
        return ValidatorReport(
            validator=self.name,
            passed=passed,
            severity=self.severity,
            details={
                "missing_required": missing_required[:50],
                "missing_count": len(missing_required),
                "type_mismatches": type_mismatches[:50],
                "type_mismatch_count": len(type_mismatches),
                "components_checked": checked,
            },
        )


def _has_spread(el: JsxElement) -> bool:
    # JsxElement doesn't expose spreads directly; check raw source as fallback
    return "{..." in el.raw


def _check_literal(value: Any, expected_type: str) -> str | None:
    """Return a short description of the mismatch, or None if it looks fine."""
    if not isinstance(value, str):
        return None
    expected = expected_type.lower().strip()
    trimmed = value.strip()

    # Strings inside expression braces are left as-is — we only validate
    # literals (quoted strings, bare numbers, booleans).
    if trimmed in _TRUTHY_LITERALS:
        if "boolean" not in expected and "bool" not in expected and expected != "any":
            return "boolean literal"
        return None

    if _is_numeric(trimmed):
        if "number" not in expected and expected != "any":
            return "numeric literal"
        return None

    # A quoted string literal (the scanner strips the quotes, so any
    # non-numeric non-boolean value that came from str1/str2 lands here).
    if "string" not in expected and expected != "any":
        return "string literal"
    return None


def _is_numeric(s: str) -> bool:
    if not s:
        return False
    try:
        float(s)
        return True
    except ValueError:
        return False
