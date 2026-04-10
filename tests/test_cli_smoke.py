"""Smoke tests for the CLI commands using Click's test runner."""
from __future__ import annotations

import shutil
from pathlib import Path

from click.testing import CliRunner

from src.cli import cli

FIXTURES = Path(__file__).parent / "fixtures"


def _make_workspace(tmp_path: Path) -> Path:
    ws = tmp_path / "ws"
    (ws / "knowledge-base").mkdir(parents=True)
    (ws / "source").mkdir(parents=True)
    (ws / "logs").mkdir()
    (ws / "state").mkdir()
    (ws / "output").mkdir()
    (ws / "reports" / "validation").mkdir(parents=True)

    # Copy KB fixture into workspace
    shutil.copytree(FIXTURES / "kb", ws / "knowledge-base", dirs_exist_ok=True)
    # Copy a few JSPs
    shutil.copytree(FIXTURES / "jsps", ws / "source", dirs_exist_ok=True)

    (ws / "config.yaml").write_text(
        f"workspace_root: {ws}\n"
        f"source_dir: source\n"
        f"output_dir: output\n"
        f"kb_dir: knowledge-base\n"
        f"state_dir: state\n"
        f"reports_dir: reports\n"
        f"logs_dir: logs\n"
        f"db_path: state/migration.db\n"
        f"workers: 2\n"
        f"log_level: INFO\n"
        f"log_json: true\n",
        encoding="utf-8",
    )
    return ws


def test_kb_check_ok(tmp_path: Path) -> None:
    ws = _make_workspace(tmp_path)
    runner = CliRunner()
    result = runner.invoke(
        cli, ["--config", str(ws / "config.yaml"), "kb-check"]
    )
    assert result.exit_code == 0, result.output
    assert "kb-check OK" in result.output


def test_discover_then_status(tmp_path: Path) -> None:
    ws = _make_workspace(tmp_path)
    runner = CliRunner()

    r1 = runner.invoke(
        cli, ["--config", str(ws / "config.yaml"), "discover", "--type", "jsp_to_react"]
    )
    assert r1.exit_code == 0, r1.output
    assert "scanned" in r1.output

    r2 = runner.invoke(
        cli, ["--config", str(ws / "config.yaml"), "status", "--type", "all"]
    )
    assert r2.exit_code == 0, r2.output
    assert "discovered" in r2.output
    assert "total" in r2.output


def test_doctor_runs(tmp_path: Path) -> None:
    ws = _make_workspace(tmp_path)
    runner = CliRunner()
    result = runner.invoke(
        cli, ["--config", str(ws / "config.yaml"), "doctor"]
    )
    assert result.exit_code == 0, result.output
    assert "DB integrity OK" in result.output
