"""Shared pytest fixtures."""
from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Iterator

import pytest

from src.db.connection import PRAGMAS, init_db
from src.db.repository import Repository
from src.kb.loader import load_knowledge_base


FIXTURES_ROOT = Path(__file__).parent / "fixtures"
KB_FIXTURE = FIXTURES_ROOT / "kb"
JSP_FIXTURES = FIXTURES_ROOT / "jsps"


@pytest.fixture()
def memory_db() -> Iterator[sqlite3.Connection]:
    """In-memory SQLite with the migration schema applied."""
    conn = sqlite3.connect(":memory:", isolation_level=None)
    conn.row_factory = sqlite3.Row
    for pragma in PRAGMAS:
        # WAL is unsupported on :memory:; safely ignore.
        if "journal_mode=WAL" in pragma:
            continue
        conn.execute(pragma)
    schema_path = Path(__file__).parents[1] / "src" / "db" / "schema.sql"
    conn.executescript(schema_path.read_text(encoding="utf-8"))
    try:
        yield conn
    finally:
        conn.close()


@pytest.fixture()
def repo(memory_db: sqlite3.Connection) -> Repository:
    return Repository(memory_db)


@pytest.fixture()
def file_db(tmp_path: Path) -> Path:
    """A real on-disk SQLite (so WAL works) used by tests that need it."""
    db = tmp_path / "migration.db"
    init_db(db)
    return db


@pytest.fixture()
def kb_fixture_root() -> Path:
    return KB_FIXTURE


@pytest.fixture()
def loaded_kb():
    """The fully loaded fixture KB (strict)."""
    return load_knowledge_base(KB_FIXTURE, strict=True).knowledge_base


@pytest.fixture()
def jsp_fixture_paths() -> list[Path]:
    return sorted(JSP_FIXTURES.glob("*.jsp"))
