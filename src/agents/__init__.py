"""Migration context packagers.

These classes build a ``MigrationContext`` for one file, which the MCP
client (Copilot Chat) consumes and turns into TSX. No LLM calls live
in this package — the tool never touches an LLM provider directly.
"""
from .base import (
    AgentContext,
    ContextPackager,
    MigrationContext,
    SaveResult,
    source_to_output_path,
)
from .jsp_to_react import JspToReactAgent
from .v3_patch import V3PatchAgent
from .v3_to_v4 import V3ToV4Agent

__all__ = [
    "AgentContext",
    "ContextPackager",
    "MigrationContext",
    "SaveResult",
    "source_to_output_path",
    "JspToReactAgent",
    "V3PatchAgent",
    "V3ToV4Agent",
]


def build_packager(migration_type: str) -> ContextPackager:
    """Factory used by the MCP server and CLI."""
    if migration_type == "jsp_to_react":
        return JspToReactAgent()
    if migration_type == "v3_to_v4":
        return V3ToV4Agent()
    if migration_type == "v3_patch":
        return V3PatchAgent()
    raise ValueError(f"unknown migration_type: {migration_type}")
