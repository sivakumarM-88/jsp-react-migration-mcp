"""Coordinator stub for Phase 1.

The full process-pool coordinator lands in Phase 4. Phase 1 only needs the
file-discovery walker so the CLI ``discover`` command can populate the
database. We isolate that here so Phase 4 can replace this file with the
real coordinator without touching the CLI.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from ..db.repository import MigrationType, Repository

DEFAULT_JSP_GLOBS: tuple[str, ...] = ("*.jsp", "*.jspf", "*.tag")
DEFAULT_REACT_GLOBS: tuple[str, ...] = ("*.tsx", "*.jsx", "*.ts")


@dataclass
class DiscoveryStats:
    scanned: int = 0
    inserted: int = 0
    updated: int = 0
    skipped: int = 0


def _content_hash(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _iter_matching(root: Path, globs: Iterable[str]) -> Iterable[Path]:
    for pattern in globs:
        for p in root.rglob(pattern):
            if p.is_file() and not any(part.startswith(".") for part in p.parts):
                yield p


def discover_files(
    *,
    repo: Repository,
    source_root: Path,
    migration_type: MigrationType,
    globs: Iterable[str] | None = None,
) -> DiscoveryStats:
    """Walk ``source_root`` and register files with the repository.

    Returns simple stats. Idempotent: re-running over the same source tree
    will not duplicate rows; files whose content hash changed are reset to
    ``discovered`` so the pipeline reprocesses them.
    """
    if not source_root.exists():
        raise FileNotFoundError(f"source root not found: {source_root}")
    if not source_root.is_dir():
        raise NotADirectoryError(f"source root must be a directory: {source_root}")

    if globs is None:
        if migration_type == "jsp_to_react":
            globs = DEFAULT_JSP_GLOBS
        else:
            globs = DEFAULT_REACT_GLOBS

    stats = DiscoveryStats()
    seen_paths: set[str] = set()
    for path in _iter_matching(source_root, globs):
        rel = path.resolve().as_posix()
        if rel in seen_paths:
            continue
        seen_paths.add(rel)
        stats.scanned += 1
        try:
            content_hash = _content_hash(path)
        except OSError:
            stats.skipped += 1
            continue

        prior = repo.get_file_by_path(rel)
        repo.add_file(
            source_path=rel,
            migration_type=migration_type,
            content_hash=content_hash,
        )
        if prior is None:
            stats.inserted += 1
        elif prior.content_hash != content_hash:
            stats.updated += 1
        else:
            stats.skipped += 1
    return stats
