"""Per-file deterministic pipeline.

Under the MCP architecture this pipeline runs only the **deterministic**
stages — parse, analyze, and validate. The ``migrate`` stage is driven
externally by the MCP client (Copilot Chat), which calls
``prepare_*_migration`` then ``save_migration`` on the MCP server.

State transitions driven by this module:

  discovered → parsing → parsed → analyzing → analyzed   (pre-migrate)
  migrated   → validating → validated → done             (post-migrate)

Files sit in ``analyzed`` until the client migrates them, and they sit
in ``migrated`` until the next deterministic pass (``run_validation_pipeline``
or the coordinator) picks them up.

Each stage checkpoints to ``stage_outputs`` so resume is idempotent.
"""
from __future__ import annotations

import traceback
from dataclasses import dataclass, field
from typing import Any, Callable, Protocol

from ..agents.base import AgentContext
from ..db.repository import FileRow
from ..parser.jsp_parser import parse_jsp_file

STAGE_PARSE = "parse"
STAGE_ANALYZE = "analyze"
STAGE_MIGRATE = "migrate"
STAGE_VALIDATE = "validate"

PRE_MIGRATE_STAGES: tuple[str, ...] = (STAGE_PARSE, STAGE_ANALYZE)
POST_MIGRATE_STAGES: tuple[str, ...] = (STAGE_VALIDATE,)


@dataclass
class StageOutcome:
    file_id: int
    final_state: str
    stages_run: list[str] = field(default_factory=list)
    stages_skipped: list[str] = field(default_factory=list)
    error: str | None = None


class ValidationHook(Protocol):
    def __call__(self, file: FileRow, ctx: AgentContext) -> dict[str, Any]: ...


# ---------- pre-migrate: parse + analyze ----------

def run_pre_migrate(file: FileRow, ctx: AgentContext) -> StageOutcome:
    """Run parse + analyze. Terminal state: ``analyzed`` (or ``needs_human``)."""
    outcome = StageOutcome(file_id=file.id, final_state=file.state)
    repo = ctx.repo
    max_attempts = ctx.settings.max_attempts

    try:
        _run_stage(
            outcome=outcome,
            ctx=ctx,
            file=file,
            to_progress_state="parsing",
            done_state="parsed",
            stage_name=STAGE_PARSE,
            fn=lambda: _stage_parse(file, ctx),
        )
        if outcome.error:
            _fail_or_needs_human(outcome, ctx, file, max_attempts)
            return outcome

        refreshed = repo.get_file(file.id)
        if refreshed and refreshed.state == "needs_human":
            outcome.final_state = "needs_human"
            return outcome

        _run_stage(
            outcome=outcome,
            ctx=ctx,
            file=file,
            to_progress_state="analyzing",
            done_state="analyzed",
            stage_name=STAGE_ANALYZE,
            fn=lambda: _stage_analyze(file, ctx),
        )
        if outcome.error:
            _fail_or_needs_human(outcome, ctx, file, max_attempts)
            return outcome

        outcome.final_state = "analyzed"
        repo.update_state(file.id, state="analyzed", clear_claim=True)
        return outcome

    except Exception as exc:  # noqa: BLE001
        tb = traceback.format_exc()
        ctx.logger.exception("pre_migrate.unexpected file_id=%s", file.id)
        outcome.error = f"{exc}\n{tb[:2000]}"
        _fail_or_needs_human(outcome, ctx, file, max_attempts)
        return outcome


# ---------- post-migrate: validate ----------

def run_post_migrate(
    file: FileRow,
    ctx: AgentContext,
    *,
    validation_hook: ValidationHook,
    strict_validate: bool = False,
) -> StageOutcome:
    """Run validate. Terminal state: ``done`` or ``needs_human``."""
    outcome = StageOutcome(file_id=file.id, final_state=file.state)
    repo = ctx.repo
    max_attempts = ctx.settings.max_attempts

    try:
        _run_stage(
            outcome=outcome,
            ctx=ctx,
            file=file,
            to_progress_state="validating",
            done_state="validated",
            stage_name=STAGE_VALIDATE,
            fn=lambda: validation_hook(file, ctx),
        )
        if outcome.error:
            _fail_or_needs_human(outcome, ctx, file, max_attempts)
            return outcome

        cached_val = repo.get_stage_output(file_id=file.id, stage=STAGE_VALIDATE)
        if cached_val is not None:
            summary = cached_val.output.get("summary", {})
            critical_failed = int(summary.get("critical_failed", 0))
            if critical_failed and strict_validate:
                repo.update_state(
                    file.id,
                    state="needs_human",
                    last_error=f"{critical_failed} critical validator(s) failed",
                    clear_claim=True,
                )
                outcome.final_state = "needs_human"
                return outcome

        repo.update_state(file.id, state="done", clear_claim=True)
        outcome.final_state = "done"
        return outcome

    except Exception as exc:  # noqa: BLE001
        tb = traceback.format_exc()
        ctx.logger.exception("post_migrate.unexpected file_id=%s", file.id)
        outcome.error = f"{exc}\n{tb[:2000]}"
        _fail_or_needs_human(outcome, ctx, file, max_attempts)
        return outcome


# ---------- stage helpers ----------

def _run_stage(
    *,
    outcome: StageOutcome,
    ctx: AgentContext,
    file: FileRow,
    to_progress_state: str,
    done_state: str,
    stage_name: str,
    fn: Callable[[], dict[str, Any]],
) -> None:
    repo = ctx.repo

    cached = repo.get_stage_output(file_id=file.id, stage=stage_name)
    if cached is not None:
        outcome.stages_skipped.append(stage_name)
        repo.update_state(file.id, state=done_state)  # type: ignore[arg-type]
        return

    repo.update_state(file.id, state=to_progress_state)  # type: ignore[arg-type]

    try:
        result = fn()
    except Exception as exc:  # noqa: BLE001
        outcome.error = f"{stage_name}: {exc}"
        ctx.logger.exception("stage.failed stage=%s file_id=%s", stage_name, file.id)
        return

    repo.save_stage_output(file_id=file.id, stage=stage_name, output=result)
    repo.update_state(file.id, state=done_state)  # type: ignore[arg-type]
    outcome.stages_run.append(stage_name)
    ctx.metrics.incr(f"stage.{stage_name}.ok", 1.0)


def _fail_or_needs_human(
    outcome: StageOutcome,
    ctx: AgentContext,
    file: FileRow,
    max_attempts: int,
) -> None:
    attempts = ctx.repo.increment_attempt(file.id)
    if attempts >= max_attempts:
        ctx.repo.update_state(
            file.id,
            state="needs_human",
            last_error=(outcome.error or "")[:1000],
            clear_claim=True,
        )
        outcome.final_state = "needs_human"
    else:
        ctx.repo.update_state(
            file.id,
            state="failed",
            last_error=(outcome.error or "")[:1000],
            clear_claim=True,
        )
        outcome.final_state = "failed"


# ---------- stage implementations ----------

def _stage_parse(file: FileRow, ctx: AgentContext) -> dict[str, Any]:
    if file.migration_type != "jsp_to_react":
        return {"skipped": True, "reason": f"no parse stage for {file.migration_type}"}

    result = parse_jsp_file(file.source_path)
    if result.needs_human:
        ctx.repo.update_state(
            file.id,
            state="needs_human",
            last_error="parser marked file needs_human: " + "; ".join(result.errors[:3]),
        )
        return {"needs_human": True, "errors": result.errors}

    ctx.repo.delete_ast_nodes(file.id)
    ctx.repo.add_ast_nodes_bulk(
        file.id,
        [
            {
                "node_type": n.node_type,
                "payload": n.payload,
                "parent_id": None,
                "line_number": n.line_number,
            }
            for n in result.nodes
        ],
    )
    return {
        "stats": result.stats(),
        "edges": [e.model_dump() for e in result.edges],
        "warnings": result.warnings,
    }


def _stage_analyze(file: FileRow, ctx: AgentContext) -> dict[str, Any]:
    """Compute candidate component names for later migrate-stage prompts."""
    if file.migration_type != "jsp_to_react":
        return {"skipped": True}

    nodes = ctx.repo.get_ast_nodes(file.id)
    jstl = [n.payload for n in nodes if n.node_type == "jstl_tag"]
    taglib = [n.payload for n in nodes if n.node_type == "taglib_tag"]
    form_inputs = [n.payload for n in nodes if n.node_type == "form_input"]

    candidate_names: set[str] = set()
    for p in jstl + taglib:
        pat = f"{p.get('prefix')}:{p.get('tag')}"
        for m in ctx.index.find_by_taglib(pat):
            candidate_names.add(m.component.name)
    for p in form_inputs:
        tag = str(p.get("tag", ""))
        for m in ctx.index.find_by_html_tag(tag):
            candidate_names.add(m.component.name)

    return {
        "candidates": sorted(candidate_names),
        "counts": {
            "jstl": len(jstl),
            "taglib": len(taglib),
            "form_inputs": len(form_inputs),
        },
    }
