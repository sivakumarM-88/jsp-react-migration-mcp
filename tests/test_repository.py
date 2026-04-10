"""Repository tests against an in-memory SQLite."""
from __future__ import annotations

import pytest

from src.db.repository import Repository, ValidationResult


def test_add_file_inserts_then_idempotent(repo: Repository) -> None:
    fid = repo.add_file(
        source_path="/abs/foo.jsp",
        migration_type="jsp_to_react",
        content_hash="abc",
    )
    assert fid > 0
    fid2 = repo.add_file(
        source_path="/abs/foo.jsp",
        migration_type="jsp_to_react",
        content_hash="abc",
    )
    assert fid2 == fid
    row = repo.get_file(fid)
    assert row is not None
    assert row.state == "discovered"
    assert repo.count_total() == 1


def test_add_file_updates_on_hash_change(repo: Repository) -> None:
    fid = repo.add_file(
        source_path="/abs/foo.jsp",
        migration_type="jsp_to_react",
        content_hash="abc",
    )
    repo.update_state(fid, state="parsing")
    repo.add_file(
        source_path="/abs/foo.jsp",
        migration_type="jsp_to_react",
        content_hash="def",
    )
    row = repo.get_file(fid)
    assert row is not None
    assert row.content_hash == "def"
    assert row.state == "discovered"
    assert row.attempt_count == 0


def test_count_by_state(repo: Repository) -> None:
    for i in range(3):
        repo.add_file(
            source_path=f"/abs/{i}.jsp",
            migration_type="jsp_to_react",
            content_hash=f"h{i}",
        )
    counts = repo.count_by_state()
    assert counts.get("discovered") == 3


def test_claim_next_file_atomic(repo: Repository) -> None:
    repo.add_file(
        source_path="/abs/a.jsp",
        migration_type="jsp_to_react",
        content_hash="h1",
    )
    repo.add_file(
        source_path="/abs/b.jsp",
        migration_type="jsp_to_react",
        content_hash="h2",
    )
    claimed = repo.claim_next_file(
        worker_id="w1", from_state="discovered", to_state="parsing"
    )
    assert claimed is not None
    assert claimed.state == "parsing"
    assert claimed.claimed_by == "w1"

    # Second claim picks up the other file
    claimed2 = repo.claim_next_file(
        worker_id="w2", from_state="discovered", to_state="parsing"
    )
    assert claimed2 is not None
    assert claimed2.id != claimed.id

    # Third claim returns None — nothing left
    assert (
        repo.claim_next_file(
            worker_id="w3", from_state="discovered", to_state="parsing"
        )
        is None
    )


def test_claim_filters_by_migration_type(repo: Repository) -> None:
    repo.add_file(
        source_path="/abs/x.jsp",
        migration_type="jsp_to_react",
        content_hash="hx",
    )
    repo.add_file(
        source_path="/abs/y.tsx",
        migration_type="v3_to_v4",
        content_hash="hy",
    )
    claimed = repo.claim_next_file(
        worker_id="w1",
        from_state="discovered",
        to_state="parsing",
        migration_type="v3_to_v4",
    )
    assert claimed is not None
    assert claimed.source_path.endswith("y.tsx")


def test_update_state_clear_claim(repo: Repository) -> None:
    fid = repo.add_file(
        source_path="/abs/a.jsp",
        migration_type="jsp_to_react",
        content_hash="h1",
    )
    repo.claim_next_file(
        worker_id="w1", from_state="discovered", to_state="parsing"
    )
    repo.update_state(fid, state="failed", last_error="boom", clear_claim=True)
    row = repo.get_file(fid)
    assert row is not None
    assert row.state == "failed"
    assert row.claimed_by is None
    assert row.last_error == "boom"


def test_increment_attempt(repo: Repository) -> None:
    fid = repo.add_file(
        source_path="/abs/a.jsp",
        migration_type="jsp_to_react",
        content_hash="h1",
    )
    assert repo.increment_attempt(fid) == 1
    assert repo.increment_attempt(fid) == 2


def test_ast_nodes_bulk_and_round_trip(repo: Repository) -> None:
    fid = repo.add_file(
        source_path="/abs/a.jsp",
        migration_type="jsp_to_react",
        content_hash="h1",
    )
    n = repo.add_ast_nodes_bulk(
        fid,
        [
            {"node_type": "scriptlet", "payload": {"code": "x = 1"}, "line_number": 2},
            {"node_type": "el_expression", "payload": {"expr": "user.name"}, "line_number": 5},
        ],
    )
    assert n == 2
    nodes = repo.get_ast_nodes(fid)
    assert len(nodes) == 2
    assert nodes[0].node_type == "scriptlet"
    assert nodes[0].payload["code"] == "x = 1"
    assert nodes[1].payload["expr"] == "user.name"


def test_stage_output_round_trip(repo: Repository) -> None:
    fid = repo.add_file(
        source_path="/abs/a.jsp",
        migration_type="jsp_to_react",
        content_hash="h1",
    )
    repo.save_stage_output(file_id=fid, stage="parse", output={"nodes": 12})
    out = repo.get_stage_output(file_id=fid, stage="parse")
    assert out is not None
    assert out.output == {"nodes": 12}

    # Upsert
    repo.save_stage_output(file_id=fid, stage="parse", output={"nodes": 13})
    out2 = repo.get_stage_output(file_id=fid, stage="parse")
    assert out2 is not None
    assert out2.output == {"nodes": 13}


def test_validation_results(repo: Repository) -> None:
    fid = repo.add_file(
        source_path="/abs/a.jsp",
        migration_type="jsp_to_react",
        content_hash="h1",
    )
    repo.add_validation_result(
        ValidationResult(
            file_id=fid, validator="syntax", passed=True, details={"warnings": 0}
        )
    )
    rows = repo.get_validation_results(fid)
    assert len(rows) == 1
    assert rows[0].passed is True


def test_runs_and_metrics(repo: Repository) -> None:
    rid = repo.start_run(worker_count=4, config={"foo": "bar"})
    assert rid > 0
    repo.record_metric(name="files.processed", value=10, run_id=rid)
    repo.end_run(rid, files_total=10, files_done=8, files_failed=2)


def test_migration_events_audit_trail(repo: Repository) -> None:
    fid = repo.add_file(
        source_path="/abs/audit.jsp",
        migration_type="jsp_to_react",
        content_hash="h-audit",
    )
    eid1 = repo.record_migration_event(
        file_id=fid,
        event="prepared",
        actor="copilot",
        payload={"candidates": ["Button", "FormInput"]},
    )
    eid2 = repo.record_migration_event(
        file_id=fid,
        event="saved",
        actor="copilot",
        payload={"output_path": "output/x.tsx"},
    )
    assert eid1 > 0 and eid2 > eid1

    events = repo.get_migration_events(fid)
    assert [e["event"] for e in events] == ["prepared", "saved"]
    assert events[0]["payload"] == {"candidates": ["Button", "FormInput"]}
    assert events[1]["payload"] == {"output_path": "output/x.tsx"}
    assert all(e["actor"] == "copilot" for e in events)

    # Unknown file id returns an empty list rather than raising.
    assert repo.get_migration_events(999_999) == []


def test_reclaim_stale(repo: Repository) -> None:
    fid = repo.add_file(
        source_path="/abs/a.jsp",
        migration_type="jsp_to_react",
        content_hash="h1",
    )
    # Manually backdate the claim
    repo.claim_next_file(
        worker_id="w1", from_state="discovered", to_state="parsing"
    )
    repo._conn.execute(  # noqa: SLF001 - test-only direct write
        "UPDATE files SET claimed_at = datetime('now', '-1 day') WHERE id = ?",
        (fid,),
    )
    n = repo.reclaim_stale(stale_seconds=300)
    assert n == 1
    row = repo.get_file(fid)
    assert row is not None
    assert row.claimed_by is None
    assert row.state == "discovered"
