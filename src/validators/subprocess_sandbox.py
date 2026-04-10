"""Helpers for running subprocess-based validators (tsc, eslint) safely.

Constraints (from CLAUDE.md):

  * hard timeout (default 60s)
  * captured stdout + stderr
  * clean, bounded cwd
  * failures don't crash workers

The helpers also gracefully detect missing executables so the pipeline
degrades to "skipped" instead of exploding.
"""
from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path


@dataclass
class SubprocessResult:
    returncode: int
    stdout: str
    stderr: str
    timed_out: bool = False
    missing_exe: bool = False
    executable: str = ""


def which(exe: str) -> str | None:
    return shutil.which(exe)


def run_command(
    *,
    argv: list[str],
    cwd: Path,
    timeout_s: float = 60.0,
    env: dict[str, str] | None = None,
) -> SubprocessResult:
    """Run a subprocess with full isolation semantics."""
    if not argv:
        return SubprocessResult(returncode=1, stdout="", stderr="empty argv", missing_exe=True)
    exe = argv[0]
    if which(exe) is None:
        return SubprocessResult(
            returncode=127,
            stdout="",
            stderr=f"{exe} not found on PATH",
            missing_exe=True,
            executable=exe,
        )
    try:
        proc = subprocess.run(
            argv,
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=timeout_s,
            env=env,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        return SubprocessResult(
            returncode=124,
            stdout=exc.stdout or "",
            stderr=(exc.stderr or "") + f"\n<timeout after {timeout_s}s>",
            timed_out=True,
            executable=exe,
        )
    except OSError as exc:
        return SubprocessResult(
            returncode=1,
            stdout="",
            stderr=f"OSError: {exc}",
            executable=exe,
        )
    return SubprocessResult(
        returncode=proc.returncode,
        stdout=proc.stdout or "",
        stderr=proc.stderr or "",
        executable=exe,
    )
