"""Knowledge-base loader.

Walks the ``knowledge-base/`` folder structure and produces a typed
``KnowledgeBase``. The loader is intentionally strict: a malformed file
fails fast with a clear, file-pointing error so KB curators get fast
feedback.

Layout (from CLAUDE.md):

    knowledge-base/
    ├── components/<component-name>/
    │   ├── component.md           # YAML front-matter + markdown body
    │   ├── examples.tsx
    │   └── jsp-mappings.yaml
    ├── v3-to-v4-migration/
    │   ├── breaking-changes.md
    │   ├── api-mappings.yaml
    │   └── examples/<file>.tsx
    └── v3-changelogs/
        └── v3.x-to-v3.y.md
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from .models import (
    ComponentProp,
    ComponentSpec,
    JspMapping,
    JspMappingEntry,
    KnowledgeBase,
    MigrationRule,
    V3Changelog,
    V4MigrationBundle,
)

# YAML front-matter pattern: ---\n<yaml>\n---\n<body>
FRONT_MATTER_RE = re.compile(
    r"^---\s*\n(?P<yaml>.*?)\n---\s*\n?(?P<body>.*)$",
    re.DOTALL,
)

# Filename pattern for changelogs, e.g. ``v3.2-to-v3.3.md``
CHANGELOG_NAME_RE = re.compile(
    r"^v(?P<from>[\d.]+)-to-v(?P<to>[\d.]+)\.md$",
    re.IGNORECASE,
)


@dataclass
class KbIssue:
    """A non-fatal validation issue. Loader collects these for ``kb-check``."""

    path: str
    severity: str   # "error" | "warning"
    message: str


@dataclass
class KbLoadResult:
    knowledge_base: KnowledgeBase
    issues: list[KbIssue] = field(default_factory=list)

    @property
    def errors(self) -> list[KbIssue]:
        return [i for i in self.issues if i.severity == "error"]

    @property
    def warnings(self) -> list[KbIssue]:
        return [i for i in self.issues if i.severity == "warning"]


class KbLoadError(Exception):
    """Raised when the KB cannot be loaded at all (missing root, etc.)."""


def load_knowledge_base(
    kb_root: Path, *, strict: bool = True
) -> KbLoadResult:
    """Load the entire knowledge base.

    ``strict=True`` raises ``KbLoadError`` if any errors are found *after*
    the full walk completes (so you see all problems at once). ``strict=False``
    returns the partial result with issues attached, used by ``kb-check``.
    """
    if not kb_root.exists():
        raise KbLoadError(f"Knowledge base root not found: {kb_root}")
    if not kb_root.is_dir():
        raise KbLoadError(f"Knowledge base root is not a directory: {kb_root}")

    issues: list[KbIssue] = []

    components, jsp_mappings = _load_components(kb_root / "components", issues)
    v4_bundle = _load_v4_bundle(kb_root / "v3-to-v4-migration", issues)
    changelogs = _load_changelogs(kb_root / "v3-changelogs", issues)

    # Cross-reference: every JSP mapping must point at a known component.
    known_names = {c.name for c in components}
    for jm in jsp_mappings:
        for entry in jm.mappings:
            if entry.component not in known_names:
                issues.append(
                    KbIssue(
                        path=jm.source_path,
                        severity="error",
                        message=(
                            f"jsp-mapping references unknown component "
                            f"{entry.component!r} (pattern={entry.jsp_pattern!r})"
                        ),
                    )
                )

    kb = KnowledgeBase(
        components=components,
        jsp_mappings=jsp_mappings,
        v4_bundle=v4_bundle,
        changelogs=changelogs,
        version_hash=_compute_version_hash(kb_root),
    )

    result = KbLoadResult(knowledge_base=kb, issues=issues)
    if strict and result.errors:
        joined = "\n".join(f"  {e.path}: {e.message}" for e in result.errors)
        raise KbLoadError(f"KB has {len(result.errors)} error(s):\n{joined}")
    return result


# ---------- components/ ----------

def _load_components(
    components_root: Path, issues: list[KbIssue]
) -> tuple[list[ComponentSpec], list[JspMapping]]:
    components: list[ComponentSpec] = []
    mappings: list[JspMapping] = []
    if not components_root.exists():
        issues.append(
            KbIssue(
                path=str(components_root),
                severity="warning",
                message="components/ directory does not exist",
            )
        )
        return components, mappings

    for entry in sorted(components_root.iterdir()):
        if not entry.is_dir():
            continue
        if entry.name.startswith("."):
            continue

        component_md = entry / "component.md"
        if not component_md.exists():
            issues.append(
                KbIssue(
                    path=str(entry),
                    severity="error",
                    message="missing component.md",
                )
            )
            continue

        spec = _parse_component_md(component_md, issues)
        if spec is not None:
            components.append(spec)

        jm_yaml = entry / "jsp-mappings.yaml"
        if jm_yaml.exists():
            jm = _parse_jsp_mappings(jm_yaml, issues)
            if jm is not None:
                mappings.append(jm)

    return components, mappings


def _parse_component_md(
    path: Path, issues: list[KbIssue]
) -> ComponentSpec | None:
    raw = _read_text(path, issues)
    if raw is None:
        return None

    match = FRONT_MATTER_RE.match(raw)
    if not match:
        issues.append(
            KbIssue(
                path=str(path),
                severity="error",
                message="component.md missing YAML front-matter (--- ... ---)",
            )
        )
        return None

    try:
        front: dict[str, Any] = yaml.safe_load(match.group("yaml")) or {}
    except yaml.YAMLError as exc:
        issues.append(
            KbIssue(
                path=str(path),
                severity="error",
                message=f"invalid YAML front-matter: {exc}",
            )
        )
        return None

    if not isinstance(front, dict):
        issues.append(
            KbIssue(
                path=str(path),
                severity="error",
                message="YAML front-matter must be a mapping",
            )
        )
        return None

    body = match.group("body").strip()

    examples_path = path.parent / "examples.tsx"
    examples = ""
    if examples_path.exists():
        examples = _read_text(examples_path, issues) or ""

    raw_props = front.get("props", []) or []
    if not isinstance(raw_props, list):
        issues.append(
            KbIssue(
                path=str(path),
                severity="error",
                message="`props` must be a list",
            )
        )
        return None

    props: list[ComponentProp] = []
    for i, raw_prop in enumerate(raw_props):
        if not isinstance(raw_prop, dict):
            issues.append(
                KbIssue(
                    path=str(path),
                    severity="error",
                    message=f"props[{i}] must be a mapping",
                )
            )
            continue
        try:
            props.append(ComponentProp(**raw_prop))
        except ValidationError as exc:
            issues.append(
                KbIssue(
                    path=str(path),
                    severity="error",
                    message=f"props[{i}] invalid: {exc.errors()[0]['msg']}",
                )
            )

    try:
        return ComponentSpec(
            name=str(front.get("name", "")),
            package=str(front.get("package", "")),
            version=str(front.get("version", "")),
            category=str(front.get("category", "general")),
            description=str(front.get("description", "")),
            props=props,
            examples=examples,
            docs_md=body,
            source_path=str(path),
        )
    except ValidationError as exc:
        issues.append(
            KbIssue(
                path=str(path),
                severity="error",
                message=f"component.md invalid: {exc.errors()[0]['msg']}",
            )
        )
        return None


def _parse_jsp_mappings(
    path: Path, issues: list[KbIssue]
) -> JspMapping | None:
    raw = _read_text(path, issues)
    if raw is None:
        return None
    try:
        data = yaml.safe_load(raw) or {}
    except yaml.YAMLError as exc:
        issues.append(KbIssue(str(path), "error", f"invalid YAML: {exc}"))
        return None
    if not isinstance(data, dict):
        issues.append(KbIssue(str(path), "error", "top-level must be mapping"))
        return None

    component = str(data.get("component", "")) or path.parent.name
    raw_mappings = data.get("mappings", []) or []
    if not isinstance(raw_mappings, list):
        issues.append(KbIssue(str(path), "error", "`mappings` must be a list"))
        return None

    entries: list[JspMappingEntry] = []
    for i, raw_entry in enumerate(raw_mappings):
        if not isinstance(raw_entry, dict):
            issues.append(
                KbIssue(str(path), "error", f"mappings[{i}] must be mapping")
            )
            continue
        # default the component to the folder if not provided in the entry
        raw_entry.setdefault("component", component)
        try:
            entries.append(JspMappingEntry(**raw_entry))
        except ValidationError as exc:
            issues.append(
                KbIssue(
                    str(path),
                    "error",
                    f"mappings[{i}] invalid: {exc.errors()[0]['msg']}",
                )
            )
    return JspMapping(
        component=component, mappings=entries, source_path=str(path)
    )


# ---------- v3-to-v4-migration/ ----------

def _load_v4_bundle(root: Path, issues: list[KbIssue]) -> V4MigrationBundle:
    if not root.exists():
        issues.append(
            KbIssue(str(root), "warning", "v3-to-v4-migration/ does not exist")
        )
        return V4MigrationBundle()

    bc_path = root / "breaking-changes.md"
    breaking_md = ""
    if bc_path.exists():
        breaking_md = _read_text(bc_path, issues) or ""

    rules: list[MigrationRule] = []
    api_path = root / "api-mappings.yaml"
    if api_path.exists():
        rules = _parse_rules_yaml(api_path, issues)

    examples: dict[str, str] = {}
    examples_dir = root / "examples"
    if examples_dir.exists() and examples_dir.is_dir():
        for ex in sorted(examples_dir.iterdir()):
            if ex.is_file() and not ex.name.startswith("."):
                content = _read_text(ex, issues)
                if content is not None:
                    examples[ex.name] = content

    return V4MigrationBundle(
        breaking_changes_md=breaking_md, rules=rules, examples=examples
    )


def _parse_rules_yaml(path: Path, issues: list[KbIssue]) -> list[MigrationRule]:
    raw = _read_text(path, issues)
    if raw is None:
        return []
    try:
        data = yaml.safe_load(raw) or {}
    except yaml.YAMLError as exc:
        issues.append(KbIssue(str(path), "error", f"invalid YAML: {exc}"))
        return []

    raw_rules: list[Any]
    if isinstance(data, dict):
        raw_rules = data.get("rules", []) or []
    elif isinstance(data, list):
        raw_rules = data
    else:
        issues.append(KbIssue(str(path), "error", "expected list or {rules: [...]}"))
        return []

    out: list[MigrationRule] = []
    for i, raw_rule in enumerate(raw_rules):
        if not isinstance(raw_rule, dict):
            issues.append(KbIssue(str(path), "error", f"rules[{i}] not a mapping"))
            continue
        raw_rule.setdefault("source_path", str(path))
        try:
            out.append(MigrationRule(**raw_rule))
        except ValidationError as exc:
            issues.append(
                KbIssue(
                    str(path),
                    "error",
                    f"rules[{i}] invalid: {exc.errors()[0]['msg']}",
                )
            )
    return out


# ---------- v3-changelogs/ ----------

def _load_changelogs(root: Path, issues: list[KbIssue]) -> list[V3Changelog]:
    out: list[V3Changelog] = []
    if not root.exists():
        issues.append(
            KbIssue(str(root), "warning", "v3-changelogs/ does not exist")
        )
        return out

    for path in sorted(root.iterdir()):
        if not path.is_file() or not path.name.endswith(".md"):
            continue
        m = CHANGELOG_NAME_RE.match(path.name)
        if not m:
            issues.append(
                KbIssue(
                    str(path),
                    "warning",
                    f"changelog filename does not match v<x>-to-v<y>.md",
                )
            )
            continue
        body = _read_text(path, issues) or ""

        # Parse optional embedded YAML front-matter for rules
        rules: list[MigrationRule] = []
        body_md = body
        fm = FRONT_MATTER_RE.match(body)
        if fm:
            try:
                front = yaml.safe_load(fm.group("yaml")) or {}
                if isinstance(front, dict) and isinstance(front.get("rules"), list):
                    for i, raw_rule in enumerate(front["rules"]):
                        if isinstance(raw_rule, dict):
                            raw_rule.setdefault("source_path", str(path))
                            try:
                                rules.append(MigrationRule(**raw_rule))
                            except ValidationError as exc:
                                issues.append(
                                    KbIssue(
                                        str(path),
                                        "error",
                                        f"rules[{i}] invalid: {exc.errors()[0]['msg']}",
                                    )
                                )
                body_md = fm.group("body")
            except yaml.YAMLError as exc:
                issues.append(
                    KbIssue(str(path), "error", f"invalid front-matter: {exc}")
                )

        out.append(
            V3Changelog(
                from_version=m.group("from"),
                to_version=m.group("to"),
                body_md=body_md.strip(),
                rules=rules,
                source_path=str(path),
            )
        )

    # Sort by from_version (semver-naive lexical sort over normalized tuples)
    out.sort(key=lambda c: _version_tuple(c.from_version))
    return out


def _version_tuple(v: str) -> tuple[int, ...]:
    parts: list[int] = []
    for part in v.split("."):
        try:
            parts.append(int(part))
        except ValueError:
            parts.append(0)
    return tuple(parts)


# ---------- helpers ----------

def _read_text(path: Path, issues: list[KbIssue]) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        issues.append(KbIssue(str(path), "error", f"cannot read file: {exc}"))
        return None


def _compute_version_hash(kb_root: Path) -> str:
    """sha256 over the (sorted) list of (relative_path, content_hash) for all
    files in the KB. Used as a cache key by the LLM cache so KB updates
    invalidate stale entries automatically.
    """
    h = hashlib.sha256()
    for p in sorted(kb_root.rglob("*")):
        if not p.is_file() or p.name.startswith("."):
            continue
        rel = p.relative_to(kb_root).as_posix()
        h.update(rel.encode("utf-8"))
        h.update(b"\0")
        try:
            h.update(p.read_bytes())
        except OSError:
            continue
        h.update(b"\n")
    return h.hexdigest()
