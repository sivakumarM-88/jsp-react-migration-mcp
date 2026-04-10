"""File state-machine for the migration pipeline.

The states mirror the SQLite ``CHECK`` constraint on ``files.state``. This
module owns the *legal transition* table so a single source of truth governs
both the worker pipeline and the resume logic.
"""
from __future__ import annotations

from ..db.repository import FileState

# State graph (forward edges only). Resume can re-enter the *previous*
# in-progress state when a worker dies — that's handled by ``reclaim_stale``
# in the repository, not by this table.
TRANSITIONS: dict[FileState, set[FileState]] = {
    "discovered":  {"parsing", "failed", "needs_human"},
    "parsing":     {"parsed", "failed", "needs_human"},
    "parsed":      {"analyzing", "failed", "needs_human"},
    "analyzing":   {"analyzed", "failed", "needs_human"},
    "analyzed":    {"migrating", "failed", "needs_human"},
    "migrating":   {"migrated", "failed", "needs_human"},
    "migrated":    {"validating", "failed", "needs_human"},
    "validating":  {"validated", "failed", "needs_human"},
    "validated":   {"done", "needs_human"},
    "done":        set(),
    "failed":      {"discovered", "needs_human"},   # retry-failed resets here
    "needs_human": {"discovered"},                  # human re-queues
}

TERMINAL: frozenset[FileState] = frozenset({"done", "needs_human"})


def is_terminal(state: FileState) -> bool:
    return state in TERMINAL


def can_transition(src: FileState, dst: FileState) -> bool:
    return dst in TRANSITIONS.get(src, set())
