"""MCP server — exposes the migration tool to Copilot Chat / Claude Desktop.

Run with::

    migrate serve-mcp

or directly::

    python -m src.mcp_server

The server communicates over stdio (the standard MCP transport) and
exposes three surfaces:

  * **Tools** — discover, prepare_migration, save_migration,
    validate_file, search_component, get_component_docs, mark_needs_human,
    get_status, run_reports, … (full list at the bottom of this file)
  * **Resources** — ``kb://``, ``file://source/``, ``file://output/``
  * **Prompts** — ``/migrate-file``, ``/migrate-folder``,
    ``/migrate-v3-to-v4``, ``/migrate-v3-patch``, ``/review-needs-human``

The LLM (Copilot Chat, Claude Desktop, etc.) is the "brain": it reads
the prepared migration context, generates the TSX, and calls
``save_migration`` to commit. This tool never touches an LLM provider
directly — your Copilot subscription is the only credential.
"""
from __future__ import annotations

import json
import logging
import threading
from pathlib import Path
from typing import Any

from mcp.server.fastmcp import FastMCP

from .agents import build_packager
from .agents.tools import (
    flag_for_human as _flag_for_human,
    get_component_docs as _get_component_docs,
    get_jsp_mapping as _get_jsp_mapping,
    get_migration_rule as _get_migration_rule,
    search_component as _search_component,
)
from .bootstrap import Runtime, bootstrap
from .db.repository import MigrationType
from .orchestrator.coordinator import discover_files
from .orchestrator.pipeline import run_post_migrate, run_pre_migrate
from .validators.runner import run_validators
from .validators.reports import render_reports


log = logging.getLogger("migration.mcp")

# A single runtime + lock is shared across all tool calls. SQLite in WAL
# mode is safe for concurrent reads from multiple threads; writes are
# serialized by the lock.
_STATE_LOCK = threading.RLock()
_runtime: Runtime | None = None


def _ensure_runtime() -> Runtime:
    global _runtime
    if _runtime is None:
        with _STATE_LOCK:
            if _runtime is None:
                _runtime = bootstrap(strict_kb=False)
                log.info(
                    "mcp.runtime.ready kb_components=%d kb_version=%s",
                    len(_runtime.kb.components),
                    _runtime.kb.version_hash[:12],
                )
    return _runtime


def _ctx_locked() -> tuple[Runtime, Any]:
    rt = _ensure_runtime()
    return rt, rt.to_agent_context()


# ---------- FastMCP server ----------

SERVER_INSTRUCTIONS = """\
JSP migration server. Tools let you discover JSPs, prepare a migration
context, commit the resulting TSX, and validate it. The deterministic
stages (parse, analyze, V3 rule application, validation) run on the
server. You (the LLM) are responsible for generating the TSX for
`jsp_to_react` and the deferred-rule edits for `v3_to_v4`.

Typical flow:
  1. `discover(source_path)` to populate the database.
  2. `list_files(state="analyzed")` to find files waiting for migration.
  3. `prepare_migration(file_id)` returns system prompt, user prompt,
     JSP source, AST features, and candidate enterprise components.
  4. While generating, call `search_component` / `get_component_docs`
     as needed.
  5. Call `save_migration(file_id, tsx, manifest, unresolved?)` to
     commit; this validates and advances state to 'migrated'.
  6. Call `validate_file(file_id)` or `run_reports()` to inspect.

If a migration is unsafe, call `mark_needs_human(file_id, reason)` and
move on.
"""


mcp = FastMCP(name="jsp-migration", instructions=SERVER_INSTRUCTIONS)


# ============================================================
# Discovery + status
# ============================================================

@mcp.tool()
def discover(
    source_path: str | None = None,
    migration_type: str = "jsp_to_react",
) -> dict[str, Any]:
    """Walk a source folder and register files in the database.

    If ``source_path`` is omitted, uses ``settings.source_path`` from
    config. Running this repeatedly is safe — files with an unchanged
    content hash are skipped.
    """
    rt = _ensure_runtime()
    root = Path(source_path).resolve() if source_path else rt.settings.source_path
    with _STATE_LOCK:
        stats = discover_files(
            repo=rt.repo,
            source_root=root,
            migration_type=migration_type,  # type: ignore[arg-type]
        )
    return {
        "source_root": str(root),
        "migration_type": migration_type,
        "scanned": stats.scanned,
        "inserted": stats.inserted,
        "updated": stats.updated,
        "skipped": stats.skipped,
    }


@mcp.tool()
def get_status(migration_type: str | None = None) -> dict[str, Any]:
    """Return counts of files in each pipeline state."""
    rt = _ensure_runtime()
    mt: MigrationType | None = migration_type  # type: ignore[assignment]
    with _STATE_LOCK:
        counts = rt.repo.count_by_state(mt)
        total = rt.repo.count_total(mt)
    return {"migration_type": migration_type or "all", "total": total, "counts": counts}


@mcp.tool()
def list_files(
    state: str | None = None,
    migration_type: str | None = None,
    limit: int = 100,
) -> dict[str, Any]:
    """List files, optionally filtered by state and migration_type."""
    rt = _ensure_runtime()
    with _STATE_LOCK:
        rows = rt.repo.list_files(
            state=state,  # type: ignore[arg-type]
            migration_type=migration_type,  # type: ignore[arg-type]
            limit=limit,
        )
    return {
        "count": len(rows),
        "files": [
            {
                "id": r.id,
                "source_path": r.source_path,
                "output_path": r.output_path,
                "state": r.state,
                "migration_type": r.migration_type,
                "attempt_count": r.attempt_count,
                "last_error": r.last_error,
            }
            for r in rows
        ],
    }


@mcp.tool()
def get_file(file_id: int | None = None, source_path: str | None = None) -> dict[str, Any]:
    """Fetch a file row by id or source path."""
    if file_id is None and source_path is None:
        return {"error": "provide file_id or source_path"}
    rt = _ensure_runtime()
    with _STATE_LOCK:
        row = (
            rt.repo.get_file(file_id)
            if file_id is not None
            else rt.repo.get_file_by_path(str(Path(source_path).resolve()))  # type: ignore[arg-type]
        )
    if row is None:
        return {"error": "not found"}
    return _file_to_dict(row)


# ============================================================
# Pre-migrate deterministic stages
# ============================================================

@mcp.tool()
def run_pre_migrate_stages(file_id: int) -> dict[str, Any]:
    """Run parse + analyze for one file. Advances state to 'analyzed'."""
    rt, agent_ctx = _ctx_locked()
    with _STATE_LOCK:
        row = rt.repo.get_file(file_id)
        if row is None:
            return {"error": f"no such file: {file_id}"}
        outcome = run_pre_migrate(row, agent_ctx)
    return {
        "file_id": outcome.file_id,
        "final_state": outcome.final_state,
        "stages_run": outcome.stages_run,
        "stages_skipped": outcome.stages_skipped,
        "error": outcome.error,
    }


@mcp.tool()
def run_pre_migrate_bulk(
    migration_type: str = "jsp_to_react",
    limit: int = 200,
) -> dict[str, Any]:
    """Run parse + analyze for every file in state 'discovered'. Idempotent."""
    rt, agent_ctx = _ctx_locked()
    processed = 0
    results: dict[str, int] = {}
    with _STATE_LOCK:
        files = rt.repo.list_files(
            state="discovered",
            migration_type=migration_type,  # type: ignore[arg-type]
            limit=limit,
        )
        for f in files:
            outcome = run_pre_migrate(f, agent_ctx)
            results[outcome.final_state] = results.get(outcome.final_state, 0) + 1
            processed += 1
    return {"processed": processed, "states": results}


# ============================================================
# Migration context (the core "prepare" tool)
# ============================================================

@mcp.tool()
def prepare_migration(file_id: int) -> dict[str, Any]:
    """Build the migration context for one file.

    Returns a dict containing the system prompt, user prompt, JSP source
    (or TSX source for v3 flows), AST features, candidate enterprise
    components, available sub-tools, and the JSON schema the client
    should match when calling ``save_migration``.

    For files in 'discovered' state, runs parse+analyze first.
    """
    rt, agent_ctx = _ctx_locked()
    with _STATE_LOCK:
        row = rt.repo.get_file(file_id)
        if row is None:
            return {"error": f"no such file: {file_id}"}

        # Auto-run pre-migrate if needed
        if row.state in ("discovered", "parsing", "parsed", "analyzing"):
            run_pre_migrate(row, agent_ctx)
            row = rt.repo.get_file(file_id)
            if row is None:
                return {"error": "file disappeared mid-pipeline"}

        if row.state == "needs_human":
            return {
                "error": "file is in needs_human state",
                "last_error": row.last_error,
                "file": _file_to_dict(row),
            }

        packager = build_packager(row.migration_type)
        try:
            migration_ctx = packager.build_context(row, agent_ctx)
        except RuntimeError as exc:
            return {"error": str(exc)}
        rt.repo.update_state(file_id, state="migrating")
    return migration_ctx.to_dict()


@mcp.tool()
def save_migration(
    file_id: int,
    tsx: str,
    manifest: dict[str, Any] | None = None,
    applied: list[dict[str, Any]] | None = None,
    skipped: list[dict[str, Any]] | None = None,
    unresolved: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Commit generated TSX for one file and advance to 'migrated'.

    For ``jsp_to_react`` migrations, ``manifest`` is required (with
    ``component_name`` and ``enterprise_components_used``).

    For ``v3_to_v4`` migrations, ``applied`` (and optional ``skipped``)
    describe which deferred rules the client actually applied.
    """
    rt, agent_ctx = _ctx_locked()
    with _STATE_LOCK:
        row = rt.repo.get_file(file_id)
        if row is None:
            return {"error": f"no such file: {file_id}"}

        payload: dict[str, Any] = {"tsx": tsx}
        if manifest is not None:
            payload["manifest"] = manifest
        if applied is not None:
            payload["applied"] = applied
        if skipped is not None:
            payload["skipped"] = skipped
        if unresolved is not None:
            payload["unresolved"] = unresolved

        packager = build_packager(row.migration_type)
        result = packager.save(file=row, ctx=agent_ctx, payload=payload)

    return {
        "ok": result.ok,
        "file_id": result.file_id,
        "output_path": result.output_path,
        "state": result.state,
        "error": result.error,
        "stage_output": result.stage_output,
    }


# ============================================================
# KB lookups (mirrors of agents.tools)
# ============================================================

@mcp.tool()
def search_component(
    intent: str = "",
    jsp_pattern: str = "",
    limit: int = 8,
) -> dict[str, Any]:
    """Search the enterprise component index by intent or jsp pattern."""
    _, agent_ctx = _ctx_locked()
    with _STATE_LOCK:
        return _search_component(
            agent_ctx, intent=intent, jsp_pattern=jsp_pattern, limit=limit
        )


@mcp.tool()
def get_component_docs(name: str) -> dict[str, Any]:
    """Return the full ComponentSpec for an enterprise component by name."""
    _, agent_ctx = _ctx_locked()
    with _STATE_LOCK:
        return _get_component_docs(agent_ctx, name=name)


@mcp.tool()
def get_jsp_mapping(taglib: str) -> dict[str, Any]:
    """Resolve a JSP construct to candidate enterprise components."""
    _, agent_ctx = _ctx_locked()
    with _STATE_LOCK:
        return _get_jsp_mapping(agent_ctx, taglib=taglib)


@mcp.tool()
def get_migration_rule(rule_id: str) -> dict[str, Any]:
    """Look up a V3→V4 or V3-patch rule by rule_id."""
    _, agent_ctx = _ctx_locked()
    with _STATE_LOCK:
        return _get_migration_rule(agent_ctx, rule_id=rule_id)


# ============================================================
# State transitions (human-loop)
# ============================================================

@mcp.tool()
def mark_needs_human(
    file_id: int, reason: str, snippet: str = ""
) -> dict[str, Any]:
    """Mark a file as needs_human. Use when a migration is unsafe."""
    _, agent_ctx = _ctx_locked()
    with _STATE_LOCK:
        return _flag_for_human(
            agent_ctx, file_id=file_id, reason=reason, snippet=snippet
        )


@mcp.tool()
def retry_file(file_id: int) -> dict[str, Any]:
    """Reset one file back to 'discovered' and clear its stage outputs."""
    rt = _ensure_runtime()
    with _STATE_LOCK:
        row = rt.repo.get_file(file_id)
        if row is None:
            return {"error": f"no such file: {file_id}"}
        rt.repo.update_state(file_id, state="discovered", last_error=None, clear_claim=True)
        rt.repo.clear_stage_outputs(file_id)
    return {"ok": True, "file_id": file_id, "state": "discovered"}


# ============================================================
# Validation + reports
# ============================================================

@mcp.tool()
def validate_file(file_id: int, strict: bool = False) -> dict[str, Any]:
    """Run all validators against a migrated file."""
    rt, agent_ctx = _ctx_locked()
    with _STATE_LOCK:
        row = rt.repo.get_file(file_id)
        if row is None:
            return {"error": f"no such file: {file_id}"}
        if not row.output_path:
            return {"error": "file has no output_path; run save_migration first"}
        outcome = run_post_migrate(
            row,
            agent_ctx,
            validation_hook=lambda f, c: run_validators(f, c),
            strict_validate=strict,
        )
    return {
        "file_id": outcome.file_id,
        "final_state": outcome.final_state,
        "stages_run": outcome.stages_run,
        "error": outcome.error,
    }


@mcp.tool()
def validate_bulk(limit: int = 200) -> dict[str, Any]:
    """Validate every file in 'migrated' state."""
    rt, agent_ctx = _ctx_locked()
    done = 0
    needs_human = 0
    failed = 0
    with _STATE_LOCK:
        files = rt.repo.list_files(state="migrated", limit=limit)
        for f in files:
            outcome = run_post_migrate(
                f,
                agent_ctx,
                validation_hook=lambda ff, cc: run_validators(ff, cc),
                strict_validate=True,
            )
            if outcome.final_state == "done":
                done += 1
            elif outcome.final_state == "needs_human":
                needs_human += 1
            else:
                failed += 1
    return {"processed": len(files), "done": done, "needs_human": needs_human, "failed": failed}


@mcp.tool()
def run_reports(run_id: int | None = None) -> dict[str, Any]:
    """Render summary.html / summary.json / failures.md for the latest run."""
    rt = _ensure_runtime()
    with _STATE_LOCK:
        rendered = render_reports(
            repo=rt.repo,
            reports_root=rt.settings.reports_path,
            run_id=run_id,
        )
    return {
        "out_dir": str(rendered.out_dir),
        "html_path": str(rendered.html_path),
        "json_path": str(rendered.json_path),
        "failures_md_path": str(rendered.failures_md_path),
        "file_count": rendered.file_count,
        "files_passing": rendered.files_passing,
        "files_failing": rendered.files_failing,
    }


@mcp.tool()
def get_migration_events(file_id: int) -> dict[str, Any]:
    """Return the audit trail for one file (prepared/saved/flagged events)."""
    rt = _ensure_runtime()
    with _STATE_LOCK:
        events = rt.repo.get_migration_events(file_id)
    return {"file_id": file_id, "events": events}


@mcp.tool()
def kb_check() -> dict[str, Any]:
    """Report KB health + counts without re-reading the KB from disk."""
    rt = _ensure_runtime()
    kb = rt.kb
    return {
        "components": len(kb.components),
        "jsp_mapping_files": len(kb.jsp_mappings),
        "v3_to_v4_rules": len(kb.v4_bundle.rules),
        "v3_changelogs": len(kb.changelogs),
        "version_hash": kb.version_hash,
        "component_names": [c.name for c in kb.components],
    }


# ============================================================
# Resources
# ============================================================

@mcp.resource("kb://components/index")
def kb_components_index() -> str:
    """Return a JSON list of every component with package + description."""
    rt = _ensure_runtime()
    return json.dumps(
        [
            {
                "name": c.name,
                "package": c.package,
                "version": c.version,
                "category": c.category,
                "description": c.description,
                "required_props": [p.name for p in c.required_props],
            }
            for c in rt.kb.components
        ],
        indent=2,
    )


@mcp.resource("kb://components/{name}")
def kb_component(name: str) -> str:
    """Return the full ComponentSpec for ``name`` as JSON."""
    rt = _ensure_runtime()
    spec = rt.index.get(name)
    if spec is None:
        return json.dumps({"error": f"unknown component: {name}"})
    return json.dumps(
        {
            "name": spec.name,
            "package": spec.package,
            "version": spec.version,
            "category": spec.category,
            "description": spec.description,
            "props": [p.model_dump() for p in spec.props],
            "docs_md": spec.docs_md,
            "examples": spec.examples,
        },
        indent=2,
    )


@mcp.resource("kb://v3-to-v4/breaking-changes")
def kb_v4_breaking_changes() -> str:
    """Return the V3→V4 breaking-changes markdown."""
    rt = _ensure_runtime()
    return rt.kb.v4_bundle.breaking_changes_md or "(empty)"


@mcp.resource("kb://v3-to-v4/api-mappings")
def kb_v4_rules() -> str:
    """Return the V3→V4 rule list as JSON."""
    rt = _ensure_runtime()
    return json.dumps([r.model_dump() for r in rt.kb.v4_bundle.rules], indent=2)


@mcp.resource("kb://v3-changelogs/{label}")
def kb_changelog(label: str) -> str:
    """Return one V3 changelog by label (``3.1->3.2``)."""
    rt = _ensure_runtime()
    for cl in rt.kb.changelogs:
        if cl.label == label:
            return json.dumps(
                {
                    "label": cl.label,
                    "from_version": cl.from_version,
                    "to_version": cl.to_version,
                    "body_md": cl.body_md,
                    "rules": [r.model_dump() for r in cl.rules],
                },
                indent=2,
            )
    return json.dumps({"error": f"unknown changelog: {label}"})


@mcp.resource("file://source/{path}")
def file_source(path: str) -> str:
    """Read a JSP source file by relative path (relative to source_path)."""
    rt = _ensure_runtime()
    target = (rt.settings.source_path / path).resolve()
    if not _is_within(target, rt.settings.source_path):
        return "error: path escape not allowed"
    try:
        return target.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return f"error: {exc}"


@mcp.resource("file://output/{path}")
def file_output(path: str) -> str:
    """Read a generated TSX file by relative path (relative to output_path)."""
    rt = _ensure_runtime()
    target = (rt.settings.output_path / path).resolve()
    if not _is_within(target, rt.settings.output_path):
        return "error: path escape not allowed"
    try:
        return target.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return f"error: {exc}"


def _is_within(candidate: Path, root: Path) -> bool:
    try:
        candidate.relative_to(root.resolve())
        return True
    except ValueError:
        return False


# ============================================================
# Prompts (slash commands in the chat client)
# ============================================================

@mcp.prompt()
def migrate_file(file_id: str) -> str:
    """Guide the model through migrating a single JSP file by id."""
    return (
        f"Please migrate file id {file_id}.\n\n"
        f"Steps:\n"
        f"1. Call `prepare_migration` with file_id={file_id}.\n"
        f"2. Read the returned JSP source, AST features, and candidate "
        f"components. If you need more info on a specific component, "
        f"call `get_component_docs` or `search_component`.\n"
        f"3. Generate the TSX following the system prompt's rules.\n"
        f"4. Call `save_migration` with the TSX + manifest.\n"
        f"5. Call `validate_file` to run the validators.\n"
        f"6. If anything is unsafe or unclear, call `mark_needs_human` "
        f"instead of guessing."
    )


@mcp.prompt()
def migrate_folder(path: str = "") -> str:
    """Bulk-migrate every JSP under a folder."""
    path_hint = f" under `{path}`" if path else ""
    return (
        f"Please migrate all JSP files{path_hint}.\n\n"
        f"Steps:\n"
        f"1. Call `discover(source_path={path!r})` to register files.\n"
        f"2. Call `run_pre_migrate_bulk(migration_type='jsp_to_react')` "
        f"so everything is in 'analyzed' state.\n"
        f"3. Call `list_files(state='analyzed')` and iterate.\n"
        f"4. For each file: `prepare_migration` → generate TSX → "
        f"`save_migration` → `validate_file`.\n"
        f"5. Track progress with `get_status` and finish with "
        f"`run_reports`.\n"
        f"6. When any file fails validators or a migration is unsafe, "
        f"call `mark_needs_human` and move on."
    )


@mcp.prompt()
def migrate_v3_to_v4(file_id: str) -> str:
    """Apply the V3→V4 deterministic rules then handle deferred ones."""
    return (
        f"Apply the V3→V4 migration to file id {file_id}.\n\n"
        f"1. Call `prepare_migration(file_id={file_id})`. The deterministic "
        f"rule pass has already been applied; the returned context "
        f"includes the list of `deferred_rules` that need your judgment.\n"
        f"2. Read `kb://v3-to-v4/breaking-changes` for context.\n"
        f"3. Update the TSX to apply each deferred rule. Do NOT refactor "
        f"unrelated code.\n"
        f"4. Call `save_migration` with the updated TSX, `applied` list, "
        f"and any `skipped` entries.\n"
        f"5. Call `validate_file`."
    )


@mcp.prompt()
def migrate_v3_patch(file_id: str) -> str:
    """Apply the full V3 patch chain to a file."""
    return (
        f"Apply the V3 patch chain to file id {file_id}.\n\n"
        f"Call `prepare_migration(file_id={file_id})`. The deterministic "
        f"changelog pass runs server-side across every changelog in order, "
        f"so in most cases the file is already at state 'migrated' when "
        f"the call returns. If the response lists `deferred_rules`, "
        f"review them manually and call `save_migration` only if you "
        f"actually edit the TSX."
    )


@mcp.prompt()
def review_needs_human() -> str:
    """Walk the human-review queue."""
    return (
        "Walk the needs_human queue:\n"
        "1. Call `list_files(state='needs_human')`.\n"
        "2. For each file, call `get_migration_events(file_id)` to see "
        "why it was flagged and what was tried.\n"
        "3. Read the source via the `file://source/...` resource.\n"
        "4. Decide: fix the underlying issue (edit the JSP, update the "
        "KB, or write the TSX by hand) and then call `retry_file` if "
        "you want the automated flow to re-try it, or edit "
        "the output file directly and call `save_migration`."
    )


# ============================================================
# helpers
# ============================================================

def _file_to_dict(row: Any) -> dict[str, Any]:
    return {
        "id": row.id,
        "source_path": row.source_path,
        "output_path": row.output_path,
        "state": row.state,
        "migration_type": row.migration_type,
        "attempt_count": row.attempt_count,
        "last_error": row.last_error,
        "content_hash": row.content_hash[:12],
    }


def main() -> None:
    """Entry point: run the FastMCP server over stdio."""
    _ensure_runtime()
    mcp.run()  # defaults to stdio transport


if __name__ == "__main__":
    main()
