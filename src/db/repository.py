"""Typed repository for the migration SQLite store.

All SQL lives here. Callers never write SQL. Every method uses parameterized
queries — there is no path for SQL injection. Pydantic models define the
shape of data crossing the boundary.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from typing import Any, Iterable, Literal

from pydantic import BaseModel, ConfigDict, Field

from .connection import transaction

# ---------- Domain enums (mirrored from schema CHECK constraints) ----------

FileState = Literal[
    "discovered", "parsing", "parsed", "analyzing", "analyzed",
    "migrating", "migrated", "validating", "validated", "done",
    "failed", "needs_human",
]
MigrationType = Literal["jsp_to_react", "v3_to_v4", "v3_patch"]


# ---------- Pydantic row models ----------

class FileRow(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: int
    source_path: str
    output_path: str | None
    state: FileState
    migration_type: MigrationType
    claimed_by: str | None
    claimed_at: datetime | None
    attempt_count: int
    last_error: str | None
    content_hash: str
    created_at: datetime
    updated_at: datetime


class AstNodeRow(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: int
    file_id: int
    node_type: str
    payload: dict[str, Any]
    parent_id: int | None
    line_number: int | None


class StageOutput(BaseModel):
    file_id: int
    stage: str
    output: dict[str, Any]
    completed_at: datetime


class ValidationResult(BaseModel):
    file_id: int
    validator: str
    passed: bool
    details: dict[str, Any] | None = None


class RunRow(BaseModel):
    id: int
    started_at: datetime
    ended_at: datetime | None
    worker_count: int | None
    files_total: int | None
    files_done: int | None
    files_failed: int | None
    config: dict[str, Any] | None


# ---------- Helpers ----------

def _row_to_file(row: sqlite3.Row) -> FileRow:
    return FileRow(
        id=row["id"],
        source_path=row["source_path"],
        output_path=row["output_path"],
        state=row["state"],
        migration_type=row["migration_type"],
        claimed_by=row["claimed_by"],
        claimed_at=_parse_ts(row["claimed_at"]),
        attempt_count=row["attempt_count"],
        last_error=row["last_error"],
        content_hash=row["content_hash"],
        created_at=_parse_ts(row["created_at"]) or datetime.min,
        updated_at=_parse_ts(row["updated_at"]) or datetime.min,
    )


def _parse_ts(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.replace(" ", "T"))
        except ValueError:
            return None
    return None


def _dumps(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), default=str)


# ---------- Repository ----------

class Repository:
    """Thin, typed wrapper over the SQLite connection.

    Construct one instance per connection. Workers each get their own.
    """

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    # -- files ------------------------------------------------------------

    def add_file(
        self,
        *,
        source_path: str,
        migration_type: MigrationType,
        content_hash: str,
        state: FileState = "discovered",
    ) -> int:
        """Insert a file. If source_path already exists with a matching hash,
        leave it alone. If hash differs, reset state to ``discovered`` and
        clear claim/error so the new content gets re-processed.

        Returns the row id.
        """
        with transaction(self._conn):
            existing = self._conn.execute(
                "SELECT id, content_hash FROM files WHERE source_path = ?",
                (source_path,),
            ).fetchone()
            if existing is None:
                cur = self._conn.execute(
                    """
                    INSERT INTO files (source_path, migration_type, content_hash, state)
                    VALUES (?, ?, ?, ?)
                    """,
                    (source_path, migration_type, content_hash, state),
                )
                return int(cur.lastrowid or 0)

            if existing["content_hash"] == content_hash:
                return int(existing["id"])

            self._conn.execute(
                """
                UPDATE files
                   SET content_hash = ?,
                       state = 'discovered',
                       claimed_by = NULL,
                       claimed_at = NULL,
                       attempt_count = 0,
                       last_error = NULL
                 WHERE id = ?
                """,
                (content_hash, existing["id"]),
            )
            return int(existing["id"])

    def get_file(self, file_id: int) -> FileRow | None:
        row = self._conn.execute(
            "SELECT * FROM files WHERE id = ?", (file_id,)
        ).fetchone()
        return _row_to_file(row) if row else None

    def get_file_by_path(self, source_path: str) -> FileRow | None:
        row = self._conn.execute(
            "SELECT * FROM files WHERE source_path = ?", (source_path,)
        ).fetchone()
        return _row_to_file(row) if row else None

    def list_files(
        self,
        *,
        state: FileState | None = None,
        migration_type: MigrationType | None = None,
        limit: int = 1000,
    ) -> list[FileRow]:
        clauses: list[str] = []
        params: list[Any] = []
        if state is not None:
            clauses.append("state = ?")
            params.append(state)
        if migration_type is not None:
            clauses.append("migration_type = ?")
            params.append(migration_type)
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        params.append(limit)
        rows = self._conn.execute(
            f"SELECT * FROM files {where} ORDER BY id LIMIT ?", params
        ).fetchall()
        return [_row_to_file(r) for r in rows]

    def count_by_state(
        self, migration_type: MigrationType | None = None
    ) -> dict[str, int]:
        if migration_type is None:
            rows = self._conn.execute(
                "SELECT state, COUNT(*) AS n FROM files GROUP BY state"
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT state, COUNT(*) AS n FROM files WHERE migration_type = ? GROUP BY state",
                (migration_type,),
            ).fetchall()
        return {r["state"]: int(r["n"]) for r in rows}

    def count_total(self, migration_type: MigrationType | None = None) -> int:
        if migration_type is None:
            row = self._conn.execute("SELECT COUNT(*) AS n FROM files").fetchone()
        else:
            row = self._conn.execute(
                "SELECT COUNT(*) AS n FROM files WHERE migration_type = ?",
                (migration_type,),
            ).fetchone()
        return int(row["n"])

    def claim_next_file(
        self,
        *,
        worker_id: str,
        from_state: FileState,
        to_state: FileState,
        migration_type: MigrationType | None = None,
    ) -> FileRow | None:
        """Atomically claim the next unclaimed file in ``from_state``.

        Uses an ``UPDATE ... WHERE id = (SELECT ... LIMIT 1) RETURNING ...``
        pattern so the claim is race-free even with many workers.
        """
        if migration_type is None:
            sql = """
            UPDATE files
               SET claimed_by = ?, claimed_at = CURRENT_TIMESTAMP, state = ?
             WHERE id = (
                 SELECT id FROM files
                  WHERE state = ? AND claimed_by IS NULL
                  ORDER BY id LIMIT 1
             )
             RETURNING *
            """
            params: tuple[Any, ...] = (worker_id, to_state, from_state)
        else:
            sql = """
            UPDATE files
               SET claimed_by = ?, claimed_at = CURRENT_TIMESTAMP, state = ?
             WHERE id = (
                 SELECT id FROM files
                  WHERE state = ? AND claimed_by IS NULL AND migration_type = ?
                  ORDER BY id LIMIT 1
             )
             RETURNING *
            """
            params = (worker_id, to_state, from_state, migration_type)

        with transaction(self._conn):
            row = self._conn.execute(sql, params).fetchone()
        return _row_to_file(row) if row else None

    def update_state(
        self,
        file_id: int,
        *,
        state: FileState,
        last_error: str | None = None,
        clear_claim: bool = False,
    ) -> None:
        with transaction(self._conn):
            if clear_claim:
                self._conn.execute(
                    """
                    UPDATE files
                       SET state = ?, last_error = ?,
                           claimed_by = NULL, claimed_at = NULL
                     WHERE id = ?
                    """,
                    (state, last_error, file_id),
                )
            else:
                self._conn.execute(
                    "UPDATE files SET state = ?, last_error = ? WHERE id = ?",
                    (state, last_error, file_id),
                )

    def set_output_path(self, file_id: int, output_path: str) -> None:
        with transaction(self._conn):
            self._conn.execute(
                "UPDATE files SET output_path = ? WHERE id = ?",
                (output_path, file_id),
            )

    def increment_attempt(self, file_id: int) -> int:
        with transaction(self._conn):
            self._conn.execute(
                "UPDATE files SET attempt_count = attempt_count + 1 WHERE id = ?",
                (file_id,),
            )
            row = self._conn.execute(
                "SELECT attempt_count FROM files WHERE id = ?", (file_id,)
            ).fetchone()
        return int(row["attempt_count"]) if row else 0

    def reclaim_stale(self, *, stale_seconds: int) -> int:
        """Release files whose claim has gone stale (worker likely died).

        Returns the count released.
        """
        with transaction(self._conn):
            cur = self._conn.execute(
                f"""
                UPDATE files
                   SET claimed_by = NULL, claimed_at = NULL,
                       state = 'discovered'
                 WHERE claimed_by IS NOT NULL
                   AND claimed_at IS NOT NULL
                   AND (julianday('now') - julianday(claimed_at)) * 86400 > ?
                """,
                (stale_seconds,),
            )
        return cur.rowcount or 0

    def heartbeat(self, file_id: int) -> None:
        with transaction(self._conn):
            self._conn.execute(
                "UPDATE files SET claimed_at = CURRENT_TIMESTAMP WHERE id = ?",
                (file_id,),
            )

    # -- ast nodes --------------------------------------------------------

    def add_ast_node(
        self,
        *,
        file_id: int,
        node_type: str,
        payload: dict[str, Any],
        parent_id: int | None = None,
        line_number: int | None = None,
    ) -> int:
        cur = self._conn.execute(
            """
            INSERT INTO ast_nodes (file_id, node_type, payload, parent_id, line_number)
            VALUES (?, ?, ?, ?, ?)
            """,
            (file_id, node_type, _dumps(payload), parent_id, line_number),
        )
        return int(cur.lastrowid or 0)

    def add_ast_nodes_bulk(
        self,
        file_id: int,
        nodes: Iterable[dict[str, Any]],
    ) -> int:
        """Bulk-insert ast nodes for one file. Returns insert count."""
        rows = [
            (
                file_id,
                n["node_type"],
                _dumps(n.get("payload", {})),
                n.get("parent_id"),
                n.get("line_number"),
            )
            for n in nodes
        ]
        if not rows:
            return 0
        with transaction(self._conn):
            self._conn.executemany(
                """
                INSERT INTO ast_nodes (file_id, node_type, payload, parent_id, line_number)
                VALUES (?, ?, ?, ?, ?)
                """,
                rows,
            )
        return len(rows)

    def get_ast_nodes(self, file_id: int) -> list[AstNodeRow]:
        rows = self._conn.execute(
            "SELECT * FROM ast_nodes WHERE file_id = ? ORDER BY id",
            (file_id,),
        ).fetchall()
        return [
            AstNodeRow(
                id=r["id"],
                file_id=r["file_id"],
                node_type=r["node_type"],
                payload=json.loads(r["payload"]),
                parent_id=r["parent_id"],
                line_number=r["line_number"],
            )
            for r in rows
        ]

    def delete_ast_nodes(self, file_id: int) -> None:
        with transaction(self._conn):
            self._conn.execute("DELETE FROM ast_nodes WHERE file_id = ?", (file_id,))

    # -- file edges -------------------------------------------------------

    def add_file_edge(
        self,
        *,
        from_file_id: int,
        to_file_id: int,
        edge_type: str,
        payload: dict[str, Any] | None = None,
    ) -> None:
        with transaction(self._conn):
            self._conn.execute(
                """
                INSERT OR IGNORE INTO file_edges
                    (from_file_id, to_file_id, edge_type, payload)
                VALUES (?, ?, ?, ?)
                """,
                (
                    from_file_id,
                    to_file_id,
                    edge_type,
                    _dumps(payload) if payload is not None else None,
                ),
            )

    # -- stage outputs (resume checkpoints) --------------------------------

    def save_stage_output(
        self, *, file_id: int, stage: str, output: dict[str, Any]
    ) -> None:
        with transaction(self._conn):
            self._conn.execute(
                """
                INSERT INTO stage_outputs (file_id, stage, output)
                VALUES (?, ?, ?)
                ON CONFLICT(file_id, stage) DO UPDATE SET
                    output = excluded.output,
                    completed_at = CURRENT_TIMESTAMP
                """,
                (file_id, stage, _dumps(output)),
            )

    def get_stage_output(self, *, file_id: int, stage: str) -> StageOutput | None:
        row = self._conn.execute(
            "SELECT * FROM stage_outputs WHERE file_id = ? AND stage = ?",
            (file_id, stage),
        ).fetchone()
        if row is None:
            return None
        return StageOutput(
            file_id=row["file_id"],
            stage=row["stage"],
            output=json.loads(row["output"]),
            completed_at=_parse_ts(row["completed_at"]) or datetime.min,
        )

    def clear_stage_outputs(self, file_id: int) -> None:
        with transaction(self._conn):
            self._conn.execute(
                "DELETE FROM stage_outputs WHERE file_id = ?", (file_id,)
            )

    # -- validation -------------------------------------------------------

    def add_validation_result(self, result: ValidationResult) -> int:
        cur = self._conn.execute(
            """
            INSERT INTO validation_results (file_id, validator, passed, details)
            VALUES (?, ?, ?, ?)
            """,
            (
                result.file_id,
                result.validator,
                1 if result.passed else 0,
                _dumps(result.details) if result.details is not None else None,
            ),
        )
        return int(cur.lastrowid or 0)

    def get_validation_results(self, file_id: int) -> list[ValidationResult]:
        rows = self._conn.execute(
            "SELECT * FROM validation_results WHERE file_id = ? ORDER BY id",
            (file_id,),
        ).fetchall()
        return [
            ValidationResult(
                file_id=r["file_id"],
                validator=r["validator"],
                passed=bool(r["passed"]),
                details=json.loads(r["details"]) if r["details"] else None,
            )
            for r in rows
        ]

    # -- runs / metrics ---------------------------------------------------

    def start_run(
        self, *, worker_count: int, config: dict[str, Any]
    ) -> int:
        cur = self._conn.execute(
            """
            INSERT INTO runs (worker_count, config) VALUES (?, ?)
            """,
            (worker_count, _dumps(config)),
        )
        return int(cur.lastrowid or 0)

    def end_run(
        self,
        run_id: int,
        *,
        files_total: int,
        files_done: int,
        files_failed: int,
    ) -> None:
        with transaction(self._conn):
            self._conn.execute(
                """
                UPDATE runs
                   SET ended_at = CURRENT_TIMESTAMP,
                       files_total = ?,
                       files_done = ?,
                       files_failed = ?
                 WHERE id = ?
                """,
                (files_total, files_done, files_failed, run_id),
            )

    def record_metric(
        self,
        *,
        name: str,
        value: float,
        run_id: int | None = None,
        tags: dict[str, Any] | None = None,
    ) -> None:
        self._conn.execute(
            """
            INSERT INTO metrics (run_id, name, value, tags) VALUES (?, ?, ?, ?)
            """,
            (run_id, name, value, _dumps(tags) if tags else None),
        )

    # -- migration events (audit trail) ----------------------------------

    def record_migration_event(
        self,
        *,
        file_id: int,
        event: str,
        actor: str,
        payload: dict[str, Any] | None = None,
    ) -> int:
        """Record an MCP/CLI-triggered migration event for the audit trail."""
        with transaction(self._conn):
            cur = self._conn.execute(
                """
                INSERT INTO migration_events (file_id, event, actor, payload)
                VALUES (?, ?, ?, ?)
                """,
                (file_id, event, actor, _dumps(payload) if payload else None),
            )
        return int(cur.lastrowid or 0)

    def get_migration_events(self, file_id: int) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM migration_events WHERE file_id = ? ORDER BY id",
            (file_id,),
        ).fetchall()
        return [
            {
                "id": r["id"],
                "file_id": r["file_id"],
                "event": r["event"],
                "actor": r["actor"],
                "payload": json.loads(r["payload"]) if r["payload"] else None,
                "created_at": r["created_at"],
            }
            for r in rows
        ]
