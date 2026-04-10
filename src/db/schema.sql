-- JSP-to-React migration tool: SQLite schema.
-- Enforced PRAGMAs in connection.py: WAL, foreign_keys, busy_timeout=30s.

-- Files being migrated.
CREATE TABLE IF NOT EXISTS files (
    id            INTEGER PRIMARY KEY,
    source_path   TEXT UNIQUE NOT NULL,
    output_path   TEXT,
    state         TEXT NOT NULL CHECK(state IN (
        'discovered','parsing','parsed','analyzing','analyzed',
        'migrating','migrated','validating','validated','done',
        'failed','needs_human'
    )),
    migration_type TEXT NOT NULL CHECK(migration_type IN (
        'jsp_to_react','v3_to_v4','v3_patch'
    )),
    claimed_by    TEXT,
    claimed_at    TIMESTAMP,
    attempt_count INTEGER NOT NULL DEFAULT 0,
    last_error    TEXT,
    content_hash  TEXT NOT NULL,
    created_at    TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at    TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_files_state ON files(state);
CREATE INDEX IF NOT EXISTS idx_files_claim ON files(state, claimed_by);
CREATE INDEX IF NOT EXISTS idx_files_type  ON files(migration_type);

-- AST graph: nodes
CREATE TABLE IF NOT EXISTS ast_nodes (
    id          INTEGER PRIMARY KEY,
    file_id     INTEGER NOT NULL REFERENCES files(id) ON DELETE CASCADE,
    node_type   TEXT NOT NULL,
    payload     TEXT NOT NULL,           -- JSON-encoded
    parent_id   INTEGER REFERENCES ast_nodes(id),
    line_number INTEGER
);

CREATE INDEX IF NOT EXISTS idx_ast_file   ON ast_nodes(file_id);
CREATE INDEX IF NOT EXISTS idx_ast_parent ON ast_nodes(parent_id);
CREATE INDEX IF NOT EXISTS idx_ast_type   ON ast_nodes(file_id, node_type);

-- Cross-file edges (includes, forwards, form actions)
CREATE TABLE IF NOT EXISTS file_edges (
    from_file_id INTEGER NOT NULL REFERENCES files(id) ON DELETE CASCADE,
    to_file_id   INTEGER NOT NULL REFERENCES files(id) ON DELETE CASCADE,
    edge_type    TEXT NOT NULL,
    payload      TEXT,                   -- JSON-encoded, nullable
    PRIMARY KEY (from_file_id, to_file_id, edge_type)
);

-- Stage checkpoints for resume (each stage's output cached)
CREATE TABLE IF NOT EXISTS stage_outputs (
    file_id      INTEGER NOT NULL REFERENCES files(id) ON DELETE CASCADE,
    stage        TEXT NOT NULL,
    output       TEXT NOT NULL,          -- JSON-encoded
    completed_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (file_id, stage)
);

-- Validation results (one row per validator per file per run)
CREATE TABLE IF NOT EXISTS validation_results (
    id        INTEGER PRIMARY KEY,
    file_id   INTEGER NOT NULL REFERENCES files(id) ON DELETE CASCADE,
    validator TEXT NOT NULL,
    passed    INTEGER NOT NULL CHECK(passed IN (0,1)),
    details   TEXT,                      -- JSON-encoded, nullable
    run_at    TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_validation_file ON validation_results(file_id);

-- Run metadata for observability
CREATE TABLE IF NOT EXISTS runs (
    id           INTEGER PRIMARY KEY,
    started_at   TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    ended_at     TIMESTAMP,
    worker_count INTEGER,
    files_total  INTEGER,
    files_done   INTEGER,
    files_failed INTEGER,
    config       TEXT                    -- JSON-encoded snapshot
);

CREATE TABLE IF NOT EXISTS metrics (
    id     INTEGER PRIMARY KEY,
    run_id INTEGER REFERENCES runs(id) ON DELETE CASCADE,
    name   TEXT NOT NULL,
    value  REAL NOT NULL,
    tags   TEXT,                         -- JSON-encoded
    ts     TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_metrics_run_name ON metrics(run_id, name);

-- Migration audit trail: every completed migration call is recorded here.
-- Lets us answer "who migrated this file, when, with what manifest" without
-- relying on stage_outputs alone. Used by reports + the review-needs-human UI.
CREATE TABLE IF NOT EXISTS migration_events (
    id         INTEGER PRIMARY KEY,
    file_id    INTEGER NOT NULL REFERENCES files(id) ON DELETE CASCADE,
    event      TEXT NOT NULL,           -- prepared | saved | flagged | rejected
    actor      TEXT NOT NULL,           -- "copilot", "cli", "coordinator", etc.
    payload    TEXT,                    -- JSON-encoded details
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_migration_events_file ON migration_events(file_id);

-- Trigger to keep updated_at fresh on files table
CREATE TRIGGER IF NOT EXISTS trg_files_updated_at
AFTER UPDATE ON files
FOR EACH ROW
BEGIN
    UPDATE files SET updated_at = CURRENT_TIMESTAMP WHERE id = OLD.id;
END;
