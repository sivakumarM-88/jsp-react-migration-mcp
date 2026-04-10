"""Command-line interface for the migration tool.

Under the MCP architecture the CLI handles **deterministic** commands
only — LLM-driven migration runs through the MCP server (``serve-mcp``)
which Copilot Chat connects to.

Commands:

  * ``discover``     — walk source/, register files in the DB
  * ``kb-check``     — validate knowledge-base/ and print a summary
  * ``status``       — print pipeline state distribution
  * ``doctor``       — sanity-check env, KB, DB
  * ``pre-migrate``  — run parse + analyze for one file (deterministic)
  * ``retry-failed`` — reset ``failed`` files back to ``discovered``
  * ``validate``     — run validators against migrated output
  * ``report``       — render HTML/JSON/Markdown reports
  * ``serve-mcp``    — run the FastMCP server over stdio for Copilot Chat
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import get_args

import click
from rich.console import Console
from rich.table import Table

from .bootstrap import bootstrap
from .config import Settings, load_settings
from .db.connection import init_db, integrity_check, open_connection
from .db.repository import MigrationType, Repository
from .kb.component_index import ComponentIndex
from .kb.loader import KbLoadError, load_knowledge_base
from .observability.logger import configure_logging, get_logger
from .orchestrator.coordinator import discover_files

console = Console()
log = get_logger(__name__)

VALID_MIGRATION_TYPES: tuple[str, ...] = get_args(MigrationType)


def _bootstrap_light(config_file: Path | None) -> tuple[Settings, Repository]:
    """Lightweight bootstrap — no KB. Used by commands that only touch the DB."""
    settings = load_settings(config_file)
    settings.ensure_dirs()
    configure_logging(
        logs_dir=settings.logs_path,
        level=settings.log_level,
        json_to_file=settings.log_json,
    )
    init_db(settings.db_file)
    conn = open_connection(settings.db_file)
    return settings, Repository(conn)


# ---------- root group ----------

@click.group()
@click.option(
    "--config",
    "config_file",
    type=click.Path(path_type=Path, dir_okay=False),
    default=None,
    help="Path to config.yaml (defaults to ./config.yaml if present).",
)
@click.pass_context
def cli(ctx: click.Context, config_file: Path | None) -> None:
    """JSP-to-React enterprise migration tool."""
    ctx.ensure_object(dict)
    ctx.obj["config_file"] = config_file


# ---------- discover ----------

@cli.command("discover")
@click.option(
    "--source",
    "source_override",
    type=click.Path(path_type=Path, file_okay=False),
    default=None,
    help="Override the source directory from config.yaml.",
)
@click.option(
    "--type",
    "migration_type",
    type=click.Choice(VALID_MIGRATION_TYPES),
    default="jsp_to_react",
    show_default=True,
)
@click.pass_context
def discover_cmd(
    ctx: click.Context,
    source_override: Path | None,
    migration_type: str,
) -> None:
    """Walk the source folder and register files in the database."""
    settings, repo = _bootstrap_light(ctx.obj["config_file"])
    source_root = source_override.resolve() if source_override else settings.source_path
    log.info("discover.start", source=str(source_root), migration_type=migration_type)
    try:
        stats = discover_files(
            repo=repo,
            source_root=source_root,
            migration_type=migration_type,  # type: ignore[arg-type]
        )
    except (FileNotFoundError, NotADirectoryError) as exc:
        console.print(f"[red]error:[/red] {exc}")
        sys.exit(2)

    table = Table(title=f"Discovery — {migration_type}", show_lines=False)
    table.add_column("metric", style="cyan")
    table.add_column("count", justify="right", style="green")
    table.add_row("scanned", str(stats.scanned))
    table.add_row("inserted", str(stats.inserted))
    table.add_row("updated", str(stats.updated))
    table.add_row("skipped", str(stats.skipped))
    console.print(table)
    log.info(
        "discover.done",
        scanned=stats.scanned,
        inserted=stats.inserted,
        updated=stats.updated,
        skipped=stats.skipped,
    )


# ---------- kb-check ----------

@cli.command("kb-check")
@click.option(
    "--kb",
    "kb_override",
    type=click.Path(path_type=Path, file_okay=False),
    default=None,
)
@click.pass_context
def kb_check_cmd(ctx: click.Context, kb_override: Path | None) -> None:
    """Validate knowledge-base/ folder structure and print summary."""
    settings, _ = _bootstrap_light(ctx.obj["config_file"])
    kb_root = kb_override.resolve() if kb_override else settings.kb_path
    try:
        result = load_knowledge_base(kb_root, strict=False)
    except KbLoadError as exc:
        console.print(f"[red]error:[/red] {exc}")
        sys.exit(2)

    kb = result.knowledge_base
    index = ComponentIndex.build(kb)

    summary = Table(title=f"Knowledge Base — {kb_root}")
    summary.add_column("section", style="cyan")
    summary.add_column("count", justify="right", style="green")
    summary.add_row("components", str(len(kb.components)))
    summary.add_row("jsp-mappings files", str(len(kb.jsp_mappings)))
    summary.add_row("v3→v4 rules", str(len(kb.v4_bundle.rules)))
    summary.add_row("v3→v4 examples", str(len(kb.v4_bundle.examples)))
    summary.add_row("v3 changelogs", str(len(kb.changelogs)))
    summary.add_row("indexed taglib keys", str(len(index.all_taglib_keys())))
    summary.add_row("indexed html keys", str(len(index.all_html_keys())))
    summary.add_row("kb version_hash", kb.version_hash[:12] + "…")
    console.print(summary)

    if kb.components:
        comps = Table(title="Components")
        comps.add_column("name", style="cyan")
        comps.add_column("package")
        comps.add_column("version", justify="right")
        comps.add_column("required props", justify="right")
        for spec in kb.components:
            comps.add_row(spec.name, spec.package, spec.version, str(len(spec.required_props)))
        console.print(comps)

    if result.warnings:
        console.print(f"[yellow]{len(result.warnings)} warning(s):[/yellow]")
        for w in result.warnings:
            console.print(f"  [yellow]•[/yellow] {w.path}: {w.message}")

    if result.errors:
        console.print(f"[red]{len(result.errors)} error(s):[/red]")
        for e in result.errors:
            console.print(f"  [red]•[/red] {e.path}: {e.message}")
        sys.exit(1)

    console.print("[green]kb-check OK[/green]")


# ---------- status ----------

@cli.command("status")
@click.option(
    "--type",
    "migration_type",
    type=click.Choice(("all", *VALID_MIGRATION_TYPES)),
    default="all",
    show_default=True,
)
@click.pass_context
def status_cmd(ctx: click.Context, migration_type: str) -> None:
    """Show count of files in each pipeline state."""
    _, repo = _bootstrap_light(ctx.obj["config_file"])
    mt: MigrationType | None = None if migration_type == "all" else migration_type  # type: ignore[assignment]
    counts = repo.count_by_state(mt)
    total = repo.count_total(mt)

    table = Table(title=f"Pipeline status — {migration_type}")
    table.add_column("state", style="cyan")
    table.add_column("count", justify="right", style="green")
    canonical_order = (
        "discovered", "parsing", "parsed", "analyzing", "analyzed",
        "migrating", "migrated", "validating", "validated", "done",
        "failed", "needs_human",
    )
    for state in canonical_order:
        table.add_row(state, str(counts.get(state, 0)))
    table.add_section()
    table.add_row("[bold]total[/bold]", f"[bold]{total}[/bold]")
    console.print(table)


# ---------- doctor ----------

@cli.command("doctor")
@click.pass_context
def doctor_cmd(ctx: click.Context) -> None:
    """Sanity-check the environment, KB and DB."""
    settings, repo = _bootstrap_light(ctx.obj["config_file"])
    ok = True

    issues = integrity_check(repo._conn)  # noqa: SLF001
    if issues:
        ok = False
        console.print("[red]DB integrity issues:[/red]")
        for issue in issues:
            console.print(f"  • {issue}")
    else:
        console.print("[green]DB integrity OK[/green]")

    try:
        result = load_knowledge_base(settings.kb_path, strict=False)
    except KbLoadError as exc:
        console.print(f"[red]KB load failed:[/red] {exc}")
        ok = False
    else:
        if result.errors:
            ok = False
            console.print(f"[red]{len(result.errors)} KB error(s)[/red]")
        else:
            console.print(
                f"[green]KB loaded:[/green] "
                f"{len(result.knowledge_base.components)} components, "
                f"{len(result.knowledge_base.changelogs)} changelogs"
            )

    for label, p in (
        ("source", settings.source_path),
        ("output", settings.output_path),
        ("logs", settings.logs_path),
        ("state", settings.state_path),
    ):
        if not p.exists():
            ok = False
            console.print(f"[red]missing dir[/red] {label}: {p}")
        else:
            console.print(f"[green]ok[/green] {label}: {p}")

    import shutil as _shutil
    if _shutil.which("node") and _shutil.which("npx"):
        console.print("[green]node + npx[/green] available (tsc/eslint validators enabled)")
    else:
        console.print("[yellow]node/npx not found — tsc + eslint validators will be skipped[/yellow]")

    sys.exit(0 if ok else 1)


# ---------- pre-migrate (deterministic parse + analyze for a single file) ----------

@cli.command("pre-migrate")
@click.argument("file_id", type=int, required=False)
@click.option(
    "--path",
    "source_path",
    type=click.Path(path_type=Path),
    default=None,
    help="Resolve file by source path instead of by numeric id.",
)
@click.pass_context
def pre_migrate_cmd(
    ctx: click.Context,
    file_id: int | None,
    source_path: Path | None,
) -> None:
    """Run the deterministic parse + analyze stages for a single file.

    The migrate stage itself is driven from Copilot Chat via the MCP
    server (``serve-mcp``); this command is useful for pilots, debugging,
    and warming the AST cache before a chat session.
    """
    from .orchestrator.pipeline import run_pre_migrate

    rt = bootstrap(config_file=ctx.obj["config_file"])
    try:
        file = _resolve_file(rt.repo, file_id=file_id, source_path=source_path)
        if file is None:
            console.print("[red]error:[/red] no such file in the DB")
            sys.exit(2)

        agent_ctx = rt.to_agent_context()
        outcome = run_pre_migrate(file=file, ctx=agent_ctx)

        console.print(
            f"[bold]file_id={outcome.file_id}[/bold] → "
            f"final_state=[cyan]{outcome.final_state}[/cyan]"
        )
        console.print(f"  stages run     : {outcome.stages_run}")
        console.print(f"  stages skipped : {outcome.stages_skipped}")
        if outcome.error:
            console.print(f"  [red]error:[/red] {outcome.error[:500]}")
    finally:
        rt.close()


def _resolve_file(repo: Repository, *, file_id: int | None, source_path: Path | None):  # type: ignore[no-untyped-def]
    if file_id is not None:
        return repo.get_file(file_id)
    if source_path is not None:
        return repo.get_file_by_path(str(source_path.resolve()))
    return None


# ---------- retry-failed ----------

@cli.command("retry-failed")
@click.option(
    "--type",
    "migration_type",
    type=click.Choice(("all", *VALID_MIGRATION_TYPES)),
    default="all",
    show_default=True,
)
@click.pass_context
def retry_failed_cmd(ctx: click.Context, migration_type: str) -> None:
    """Reset all ``failed`` files back to ``discovered``."""
    _, repo = _bootstrap_light(ctx.obj["config_file"])
    mt: MigrationType | None = None if migration_type == "all" else migration_type  # type: ignore[assignment]
    failed_files = repo.list_files(state="failed", migration_type=mt, limit=10_000)
    for f in failed_files:
        repo.update_state(f.id, state="discovered", last_error=None, clear_claim=True)
        repo.clear_stage_outputs(f.id)
    console.print(f"[green]reset {len(failed_files)} failed file(s) to discovered[/green]")


# ---------- validate ----------

@cli.command("validate")
@click.argument("file_id", type=int, required=False)
@click.pass_context
def validate_cmd(ctx: click.Context, file_id: int | None) -> None:
    """Run validators against one file (or all migrated/validated/done files)."""
    from .validators.runner import run_validators

    rt = bootstrap(config_file=ctx.obj["config_file"])
    try:
        agent_ctx = rt.to_agent_context()

        files = []
        if file_id is not None:
            f = rt.repo.get_file(file_id)
            if f is None:
                console.print("[red]no such file[/red]")
                sys.exit(2)
            files = [f]
        else:
            files = rt.repo.list_files(state="migrated", limit=10_000)
            files += rt.repo.list_files(state="validated", limit=10_000)
            files += rt.repo.list_files(state="done", limit=10_000)

        total_pass = 0
        total_fail = 0
        for f in files:
            if not f.output_path:
                continue
            result = run_validators(f, agent_ctx)
            summary = result.get("summary", {})
            passed = int(summary.get("passed", 0))
            failed = int(summary.get("failed", 0))
            total_pass += passed
            total_fail += failed
            console.print(
                f"[bold]{f.id}[/bold] {f.source_path} → "
                f"pass={passed} fail={failed}"
            )
        console.print(
            f"[green]{total_pass} validator runs passed[/green] · "
            f"[red]{total_fail} failed[/red]"
        )
    finally:
        rt.close()


# ---------- report ----------

@cli.command("report")
@click.option("--run-id", type=int, default=None, help="Target run id (defaults to latest).")
@click.pass_context
def report_cmd(ctx: click.Context, run_id: int | None) -> None:
    """Render HTML + JSON + Markdown validation reports."""
    from .validators.reports import render_reports

    rt = bootstrap(config_file=ctx.obj["config_file"])
    try:
        rendered = render_reports(
            repo=rt.repo,
            reports_root=rt.settings.reports_path,
            run_id=run_id,
        )
        console.print(f"[green]reports written:[/green] {rendered.out_dir}")
        console.print(
            f"  files: {rendered.file_count} · "
            f"[green]passing={rendered.files_passing}[/green] · "
            f"[red]failing={rendered.files_failing}[/red]"
        )
        console.print(f"  html : {rendered.html_path}")
        console.print(f"  json : {rendered.json_path}")
        console.print(f"  md   : {rendered.failures_md_path}")
    finally:
        rt.close()


# ---------- serve-mcp ----------

@cli.command("serve-mcp")
@click.pass_context
def serve_mcp_cmd(ctx: click.Context) -> None:
    """Run the FastMCP server over stdio.

    This is the integration point with Copilot Chat / Claude Desktop /
    any MCP-capable client. The server exposes deterministic tools
    (parse, analyze, validate, report), KB resources, and migration
    prompts. The client LLM is responsible for generating TSX; this
    tool never calls an LLM directly.
    """
    from .mcp_server import main as mcp_main

    # bootstrap() is called lazily inside the MCP server on first tool
    # invocation — we do not touch it here so that `serve-mcp` starts up
    # instantly even when the KB is large.
    _ = ctx  # unused
    mcp_main()


if __name__ == "__main__":
    cli()
