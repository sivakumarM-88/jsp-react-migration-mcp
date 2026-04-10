"""SQLite connection management with WAL + production pragmas.

Each process opens its own connection. WAL allows multiple readers and one
writer concurrently, which is what the parallel orchestrator relies on.
"""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

# These pragmas are mandatory; they make SQLite safe under concurrent workers.
PRAGMAS: tuple[str, ...] = (
    "PRAGMA journal_mode=WAL",
    "PRAGMA synchronous=NORMAL",
    "PRAGMA foreign_keys=ON",
    "PRAGMA busy_timeout=30000",
    "PRAGMA cache_size=-64000",  # 64 MB page cache
    "PRAGMA temp_store=MEMORY",
)

SCHEMA_PATH: Path = Path(__file__).parent / "schema.sql"


def open_connection(db_path: Path) -> sqlite3.Connection:
    """Open a SQLite connection with WAL + safety pragmas applied.

    isolation_level=None puts us in autocommit mode; the repository layer
    uses explicit BEGIN/COMMIT for transactions where required.
    """
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(
        str(db_path),
        isolation_level=None,
        timeout=30.0,
        check_same_thread=False,
    )
    conn.row_factory = sqlite3.Row
    for pragma in PRAGMAS:
        conn.execute(pragma)
    return conn


def init_db(db_path: Path, schema_path: Path | None = None) -> None:
    """Create tables/indices from schema.sql. Idempotent."""
    schema_file = schema_path or SCHEMA_PATH
    if not schema_file.exists():
        raise FileNotFoundError(f"schema.sql not found at {schema_file}")
    schema_sql = schema_file.read_text(encoding="utf-8")
    conn = open_connection(db_path)
    try:
        conn.executescript(schema_sql)
    finally:
        conn.close()


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Explicit transaction context. Rolls back on exception."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")


def integrity_check(conn: sqlite3.Connection) -> list[str]:
    """Run PRAGMA integrity_check; return list of issues (empty == clean)."""
    rows = conn.execute("PRAGMA integrity_check").fetchall()
    issues = [r[0] for r in rows if r[0] != "ok"]
    return issues
