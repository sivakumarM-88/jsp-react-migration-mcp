"""Validation report rendering — HTML, JSON, and Markdown.

Given a ``run_id`` (or the latest run), collect all files with a
``validate`` stage output and render:

  * ``summary.html``  — human-friendly, offline-viewable
  * ``summary.json``  — machine-readable (CI / dashboards)
  * ``failures.md``   — concise list of failures for human review

The HTML uses an inline Jinja2 template (no separate template file) so
this module is self-contained and works from any working directory.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from jinja2 import Template

from ..db.repository import Repository
from ..orchestrator.pipeline import STAGE_VALIDATE


@dataclass
class FileReportRow:
    file_id: int
    source_path: str
    output_path: str | None
    state: str
    migration_type: str
    summary: dict[str, Any] = field(default_factory=dict)
    reports: list[dict[str, Any]] = field(default_factory=list)

    @property
    def overall_pass(self) -> bool:
        return self.summary.get("failed", 0) == 0

    @property
    def critical_failed(self) -> int:
        return int(self.summary.get("critical_failed", 0))

    @property
    def warning_failed(self) -> int:
        return int(self.summary.get("warning_failed", 0))


@dataclass
class RenderedReport:
    out_dir: Path
    html_path: Path
    json_path: Path
    failures_md_path: Path
    file_count: int
    files_passing: int
    files_failing: int


def render_reports(
    *,
    repo: Repository,
    reports_root: Path,
    run_id: int | None = None,
) -> RenderedReport:
    """Collect validation outputs and render the three report artifacts."""
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    label = f"run-{run_id}" if run_id else f"latest-{ts}"
    out_dir = reports_root / "validation" / label
    out_dir.mkdir(parents=True, exist_ok=True)

    files = _collect_rows(repo)
    files_passing = sum(1 for f in files if f.overall_pass)
    files_failing = len(files) - files_passing

    html = _render_html(files, label=label, generated_at=ts)
    html_path = out_dir / "summary.html"
    html_path.write_text(html, encoding="utf-8")

    json_path = out_dir / "summary.json"
    json_path.write_text(
        json.dumps(
            {
                "label": label,
                "generated_at": ts,
                "file_count": len(files),
                "files_passing": files_passing,
                "files_failing": files_failing,
                "files": [_row_to_dict(f) for f in files],
            },
            indent=2,
            default=str,
        ),
        encoding="utf-8",
    )

    failures_md = _render_failures_md(files, label=label)
    failures_md_path = out_dir / "failures.md"
    failures_md_path.write_text(failures_md, encoding="utf-8")

    return RenderedReport(
        out_dir=out_dir,
        html_path=html_path,
        json_path=json_path,
        failures_md_path=failures_md_path,
        file_count=len(files),
        files_passing=files_passing,
        files_failing=files_failing,
    )


# ---------- data collection ----------

def _collect_rows(repo: Repository) -> list[FileReportRow]:
    rows: list[FileReportRow] = []
    # Every file that has a validate stage output gets a row
    for state in ("done", "validated", "migrated", "needs_human"):
        for f in repo.list_files(state=state, limit=100_000):  # type: ignore[arg-type]
            stage = repo.get_stage_output(file_id=f.id, stage=STAGE_VALIDATE)
            if stage is None:
                continue
            rows.append(
                FileReportRow(
                    file_id=f.id,
                    source_path=f.source_path,
                    output_path=f.output_path,
                    state=f.state,
                    migration_type=f.migration_type,
                    summary=stage.output.get("summary", {}),
                    reports=list(stage.output.get("reports", [])),
                )
            )
    return rows


def _row_to_dict(row: FileReportRow) -> dict[str, Any]:
    return {
        "file_id": row.file_id,
        "source_path": row.source_path,
        "output_path": row.output_path,
        "state": row.state,
        "migration_type": row.migration_type,
        "summary": row.summary,
        "reports": row.reports,
    }


# ---------- html (inline Jinja2 template) ----------

_HTML_TEMPLATE = Template(
    """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<title>JSP migration — validation report · {{ label }}</title>
<style>
  body { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
         margin: 2rem; background: #fafafa; color: #222; }
  h1 { margin: 0 0 0.5rem 0; }
  .meta { color: #666; margin-bottom: 1.5rem; }
  .kpi { display: inline-block; padding: 0.5rem 1rem; margin-right: 0.5rem;
         border-radius: 6px; background: #fff; border: 1px solid #ddd; }
  .kpi.pass { border-left: 4px solid #2c9c4c; }
  .kpi.fail { border-left: 4px solid #c43a3a; }
  table { border-collapse: collapse; width: 100%; background: #fff; }
  th, td { border: 1px solid #ddd; padding: 6px 10px; text-align: left;
           font-size: 13px; vertical-align: top; }
  th { background: #f0f0f0; }
  tr.pass td:first-child { border-left: 4px solid #2c9c4c; }
  tr.fail td:first-child { border-left: 4px solid #c43a3a; }
  .badge { display: inline-block; padding: 1px 6px; border-radius: 10px;
           font-size: 11px; margin-right: 4px; }
  .badge.crit { background: #c43a3a; color: #fff; }
  .badge.warn { background: #e6a700; color: #fff; }
  .badge.ok   { background: #2c9c4c; color: #fff; }
  .badge.skip { background: #888; color: #fff; }
  details summary { cursor: pointer; color: #0a6; }
  pre { background: #f6f6f6; padding: 8px; border-radius: 4px;
        white-space: pre-wrap; font-size: 11px; max-height: 18em; overflow: auto; }
</style>
</head>
<body>
<h1>Validation report · {{ label }}</h1>
<div class="meta">Generated {{ generated_at }} · {{ file_count }} files</div>

<div>
  <span class="kpi pass">Passing: <b>{{ files_passing }}</b></span>
  <span class="kpi fail">Failing: <b>{{ files_failing }}</b></span>
</div>

<h2>Files</h2>
<table>
  <thead>
    <tr>
      <th>#</th>
      <th>source</th>
      <th>state</th>
      <th>validators</th>
      <th>details</th>
    </tr>
  </thead>
  <tbody>
  {% for f in files %}
    <tr class="{{ 'pass' if f.overall_pass else 'fail' }}">
      <td>{{ f.file_id }}</td>
      <td><code>{{ f.source_path }}</code></td>
      <td>{{ f.state }}</td>
      <td>
        {% for r in f.reports %}
          {% if r.skipped %}
            <span class="badge skip" title="{{ r.skip_reason }}">{{ r.validator }}</span>
          {% elif r.passed %}
            <span class="badge ok">{{ r.validator }}</span>
          {% elif r.severity == 'critical' %}
            <span class="badge crit">{{ r.validator }}</span>
          {% else %}
            <span class="badge warn">{{ r.validator }}</span>
          {% endif %}
        {% endfor %}
      </td>
      <td>
        <details>
          <summary>inspect</summary>
          <pre>{{ f.reports | tojson(indent=2) }}</pre>
        </details>
      </td>
    </tr>
  {% endfor %}
  </tbody>
</table>
</body>
</html>
"""
)


def _render_html(
    files: list[FileReportRow], *, label: str, generated_at: str
) -> str:
    return _HTML_TEMPLATE.render(
        label=label,
        generated_at=generated_at,
        file_count=len(files),
        files_passing=sum(1 for f in files if f.overall_pass),
        files_failing=sum(1 for f in files if not f.overall_pass),
        files=files,
    )


def _render_failures_md(files: list[FileReportRow], *, label: str) -> str:
    failing = [f for f in files if not f.overall_pass]
    lines: list[str] = [
        f"# Migration validation failures — {label}",
        "",
        f"Total failing files: **{len(failing)}** / {len(files)}",
        "",
    ]
    if not failing:
        lines.append("_No failures — all files passed validation._")
        return "\n".join(lines)

    for f in failing:
        lines.append(f"## {f.source_path} _(id={f.file_id}, state={f.state})_")
        lines.append("")
        for r in f.reports:
            if r.get("passed"):
                continue
            if r.get("skipped"):
                continue
            sev = r.get("severity", "info")
            details = r.get("details", {})
            lines.append(f"- **{r['validator']}** [{sev}]")
            for key, value in details.items():
                if isinstance(value, (list, dict)):
                    snippet = json.dumps(value, default=str)[:400]
                    lines.append(f"    - `{key}`: `{snippet}`")
                else:
                    lines.append(f"    - `{key}`: {value}")
        lines.append("")
    return "\n".join(lines)
