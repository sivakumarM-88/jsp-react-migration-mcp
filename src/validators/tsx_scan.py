"""Lightweight regex-based TSX scanner.

Phase 3 uses this in place of ``tree-sitter-typescript`` so the tool runs
cleanly on locked-down corporate laptops. The scanner is deliberately narrow:

  * imports: ``import { A, B as C } from "pkg"`` and default imports
  * JSX elements: ``<Comp ...>`` / ``<Comp ... />``
  * JSX props: ``name="value"``, ``name={expr}``, shorthand ``name``

It is NOT a general TSX parser. It's calibrated for what the compliance,
props, imports, and structural-parity validators need.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any


_IMPORT_NAMED_RE = re.compile(
    r"""import\s*\{(?P<items>[^}]+)\}\s*from\s*['"](?P<pkg>[^'"]+)['"]""",
    re.DOTALL,
)
_IMPORT_DEFAULT_RE = re.compile(
    r"""import\s+(?P<name>\w+)\s+from\s*['"](?P<pkg>[^'"]+)['"]"""
)
_IMPORT_NAMESPACE_RE = re.compile(
    r"""import\s*\*\s*as\s+(?P<name>\w+)\s*from\s*['"](?P<pkg>[^'"]+)['"]"""
)

# JSX open tag (capital letter = component). Greedy up to the first self-closing
# ``/>`` or non-nested ``>``. We allow nested braces/quotes inside the attribute
# section.
_JSX_OPEN_RE = re.compile(
    r"""<
        (?P<name>[A-Z][\w.]*)
        (?P<body>(?:[^<>'"]|"[^"]*"|'[^']*'|\{[^{}]*\})*?)
        (?P<selfclose>/?)>
    """,
    re.VERBOSE | re.DOTALL,
)

# Individual JSX prop inside an attribute blob.
_PROP_RE = re.compile(
    r"""
    (?P<name>[A-Za-z_][\w-]*)            # prop name
    (?:
        = (?:
            "(?P<str1>[^"]*)" |
            '(?P<str2>[^']*)' |
            \{(?P<expr>[^{}]*)\}
        )
    )?                                    # optional =value (shorthand allowed)
    """,
    re.VERBOSE,
)


@dataclass
class ImportStmt:
    pkg: str
    names: list[str] = field(default_factory=list)   # named imports
    default_name: str | None = None
    namespace_alias: str | None = None


@dataclass
class JsxElement:
    name: str
    props: dict[str, Any] = field(default_factory=dict)
    prop_shorthand: set[str] = field(default_factory=set)
    self_closing: bool = False
    raw: str = ""
    line: int = 0


@dataclass
class TsxScan:
    imports: list[ImportStmt] = field(default_factory=list)
    elements: list[JsxElement] = field(default_factory=list)

    def imported_names(self) -> dict[str, str]:
        """Return a ``name → pkg`` map for all imported symbols."""
        out: dict[str, str] = {}
        for imp in self.imports:
            for n in imp.names:
                out[n] = imp.pkg
            if imp.default_name:
                out[imp.default_name] = imp.pkg
            if imp.namespace_alias:
                out[imp.namespace_alias] = imp.pkg
        return out


def scan(source: str) -> TsxScan:
    out = TsxScan()

    for m in _IMPORT_NAMED_RE.finditer(source):
        items = m.group("items")
        names: list[str] = []
        for raw in items.split(","):
            raw = raw.strip()
            if not raw:
                continue
            # handle ``A as B``
            parts = raw.split(" as ")
            name = parts[-1].strip()
            if name:
                names.append(name)
        out.imports.append(ImportStmt(pkg=m.group("pkg"), names=names))

    for m in _IMPORT_DEFAULT_RE.finditer(source):
        # Skip if it's actually a named import (the two patterns can overlap)
        if "{" in source[m.start(): m.end()]:
            continue
        out.imports.append(
            ImportStmt(pkg=m.group("pkg"), default_name=m.group("name"))
        )

    for m in _IMPORT_NAMESPACE_RE.finditer(source):
        out.imports.append(
            ImportStmt(pkg=m.group("pkg"), namespace_alias=m.group("name"))
        )

    for m in _JSX_OPEN_RE.finditer(source):
        name = m.group("name")
        body = m.group("body") or ""
        el = JsxElement(
            name=name,
            self_closing=bool(m.group("selfclose")),
            raw=m.group(0),
            line=source.count("\n", 0, m.start()) + 1,
        )
        _parse_props(body, el)
        out.elements.append(el)

    return out


def _parse_props(body: str, el: JsxElement) -> None:
    body = body.strip()
    if not body:
        return
    # We walk the prop regex across the body; anything unmatched (spread
    # operator ``{...rest}``, etc.) is ignored for the scanner's purposes.
    for m in _PROP_RE.finditer(body):
        name = m.group("name")
        if name in ("className",):
            # Keep className but label it as a standard HTML prop
            pass
        raw_value = m.group("str1") or m.group("str2") or m.group("expr")
        if raw_value is None:
            el.prop_shorthand.add(name)
            el.props[name] = True
        else:
            el.props[name] = raw_value
