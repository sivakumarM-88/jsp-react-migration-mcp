"""Agent base types, ``AgentContext``, and the ``MigrationContext`` payload.

Under the MCP architecture, "agents" are **context packagers** — they read
the file + AST + KB and produce a serializable ``MigrationContext`` that
Copilot Chat (or any MCP client) consumes. They do NOT call an LLM.

The LLM reasoning happens in the MCP client. This module is the shared
vocabulary between the Python side (parser, DB, KB, validators) and the
external LLM.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from ..config import Settings
from ..db.repository import FileRow, Repository
from ..kb.component_index import ComponentIndex
from ..kb.models import KnowledgeBase
from ..observability.metrics import MetricsBuffer


@dataclass
class AgentContext:
    """Runtime state shared across all context-packaging operations.

    No LLM client here by design: this tool never calls an LLM API
    directly — it exposes an MCP surface and the client (Copilot Chat)
    handles the LLM side.
    """

    settings: Settings
    repo: Repository
    kb: KnowledgeBase
    index: ComponentIndex
    metrics: MetricsBuffer
    logger: logging.Logger
    run_id: int | None = None


@dataclass
class MigrationContext:
    """Everything the MCP client needs to migrate one file.

    This object is serialized to JSON and returned by the
    ``prepare_*_migration`` MCP tools. The client then generates the TSX
    and calls a ``save_*`` MCP tool to commit the result.
    """

    file_id: int
    migration_type: str                     # jsp_to_react | v3_to_v4 | v3_patch
    source_path: str
    target_output_path: str
    agent_name: str

    system_prompt: str
    user_prompt: str
    output_schema: dict[str, Any]

    # Migration-type-specific payload
    jsp_source: str | None = None           # jsp_to_react only
    ast_features: dict[str, Any] = field(default_factory=dict)
    candidate_components: list[dict[str, Any]] = field(default_factory=list)

    tsx_source: str | None = None           # v3_to_v4 / v3_patch
    applied_rules: list[dict[str, Any]] = field(default_factory=list)
    deferred_rules: list[dict[str, Any]] = field(default_factory=list)
    current_changelog: str | None = None    # v3_patch only
    remaining_changelogs: list[str] = field(default_factory=list)

    # Tools the client can call to pull more context during generation
    available_tools: list[str] = field(default_factory=list)

    # KB resources referenced in the prompt (for the client's convenience)
    kb_resource_uris: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "file_id": self.file_id,
            "migration_type": self.migration_type,
            "source_path": self.source_path,
            "target_output_path": self.target_output_path,
            "agent_name": self.agent_name,
            "system_prompt": self.system_prompt,
            "user_prompt": self.user_prompt,
            "output_schema": self.output_schema,
            "ast_features": self.ast_features,
            "candidate_components": self.candidate_components,
            "applied_rules": self.applied_rules,
            "deferred_rules": self.deferred_rules,
            "available_tools": self.available_tools,
            "kb_resource_uris": self.kb_resource_uris,
        }
        if self.jsp_source is not None:
            out["jsp_source"] = self.jsp_source
        if self.tsx_source is not None:
            out["tsx_source"] = self.tsx_source
        if self.current_changelog is not None:
            out["current_changelog"] = self.current_changelog
            out["remaining_changelogs"] = self.remaining_changelogs
        return out


@dataclass
class SaveResult:
    """Returned by the ``save_*`` MCP tools after the client commits TSX."""

    ok: bool
    file_id: int
    output_path: str | None = None
    state: str = ""
    error: str | None = None
    stage_output: dict[str, Any] = field(default_factory=dict)


class ContextPackager(Protocol):
    """Protocol implemented by the three migration-type-specific agents."""

    name: str
    migration_type: str

    def build_context(self, file: FileRow, ctx: AgentContext) -> MigrationContext: ...

    def save(
        self,
        *,
        file: FileRow,
        ctx: AgentContext,
        payload: dict[str, Any],
        actor: str = "copilot",
    ) -> SaveResult: ...


def source_to_output_path(
    *, source_path: Path, source_root: Path, output_root: Path, ext: str = ".tsx"
) -> Path:
    """Map ``source/path/to/foo_bar.jsp`` → ``output/path/to/FooBar.tsx``.

    Keeps the relative directory structure so large codebases don't collide.
    """
    source_path = source_path.resolve()
    source_root = source_root.resolve()
    try:
        rel = source_path.relative_to(source_root)
    except ValueError:
        rel = Path(source_path.name)
    stem = rel.stem
    parts = [p for p in _split_ident(stem) if p]
    pascal = "".join(p[:1].upper() + p[1:].lower() for p in parts) or "Component"
    target = output_root / rel.parent / f"{pascal}{ext}"
    return target


def _split_ident(name: str) -> list[str]:
    buf: list[str] = []
    out: list[str] = []
    for ch in name:
        if ch.isalnum():
            buf.append(ch)
        else:
            if buf:
                out.append("".join(buf))
                buf = []
    if buf:
        out.append("".join(buf))
    return out
