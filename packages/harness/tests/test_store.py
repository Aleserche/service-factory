from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path

import pytest
from factory_harness.digests import canonical_json
from factory_harness.state.artifacts import ArtifactMeta
from factory_harness.state.store import (
    SCHEMA_VERSION,
    TABLES,
    RunStore,
    UnsupportedSchemaVersion,
)

RUN_ID = "20261225T120000Z-example-a1b2c3"
SHA_A = "sha256:" + "a" * 64
SHA_B = "sha256:" + "b" * 64
TRACE_FIELDS = {
    "ts",
    "run_id",
    "stage",
    "attempt",
    "event",
    "status",
    "duration_ms",
    "tokens_in",
    "tokens_out",
    "tool",
    "idempotency_key",
    "error_code",
    "payload_digest",
}


def _new_store(tmp_path: Path) -> RunStore:
    store = RunStore(tmp_path / "runs" / RUN_ID / "state.sqlite3")
    store.create_run(
        RUN_ID,
        service_name="example-service",
        mode="scripted",
        factory_version="0.1.0",
        config={"model": {"mode": "scripted"}},
    )
    return store


def _rows(db_path: Path, sql: str) -> list[dict[str, object]]:
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        return [dict(row) for row in conn.execute(sql).fetchall()]
    finally:
        conn.close()


def _meta(artifact_type: str, *, path: str | None = None, sha: str = SHA_A) -> ArtifactMeta:
    return ArtifactMeta(
        run_id=RUN_ID,
        stage="spec_gate",
        artifact_type=artifact_type,
        path=path or f"artifacts/spec_gate/{artifact_type}.json",
        sha256=sha,
    )


def test_schema_has_eight_tables_wal_and_user_version(tmp_path: Path) -> None:
    db_path = tmp_path / "runs" / RUN_ID / "state.sqlite3"
    store = _new_store(tmp_path)
    try:
        assert store.list_tables() == sorted(TABLES)
        assert set(store.list_tables()) == {
            "runs",
            "checkpoints",
            "model_calls",
            "tool_calls",
            "artifacts",
            "approvals",
            "gate_evidence",
            "trace_events",
            "model_api_requests",
            "model_contexts",
            "context_units",
            "context_compaction_events",
            "operation_spans",
            "counter_events",
            "run_migration_state",
            "legacy_model_calls",
        }
        assert len(store.list_tables()) == 16
    finally:
        store.close()

    conn = sqlite3.connect(str(db_path))
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION == 2
        assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
    finally:
        conn.close()


def test_schema_columns_match_v1_contract(tmp_path: Path) -> None:
    store = _new_store(tmp_path)
    store.close()
    db_path = tmp_path / "runs" / RUN_ID / "state.sqlite3"
    expected_columns = {
        "runs": {
            "run_id",
            "service_name",
            "mode",
            "status",
            "next_stage",
            "factory_version",
            "spec_digest",
            "error_code",
            "created_at",
            "updated_at",
            "config_json",
        },
        "checkpoints": {
            "id",
            "run_id",
            "stage",
            "step",
            "artifact_type",
            "artifact_path",
            "artifact_sha256",
            "counters_json",
            "model_call_index",
            "created_at",
        },
        "model_calls": {
            "id",
            "run_id",
            "stage",
            "attempt",
            "model_call_index",
            "scenario",
            "request_digest",
            "adapter",
            "status",
            "response_json",
            "tokens_in",
            "tokens_out",
            "finish_reason",
            "error_code",
            "duration_ms",
            "created_at",
        },
        "tool_calls": {
            "id",
            "run_id",
            "stage",
            "tool_name",
            "action_key",
            "idempotency_key",
            "status",
            "input_digest",
            "result_json",
            "error_code",
            "created_at",
            "updated_at",
        },
        "artifacts": {"id", "run_id", "stage", "artifact_type", "path", "sha256", "created_at"},
        "approvals": {
            "id",
            "run_id",
            "decision",
            "spec_digest",
            "plan_digest",
            "dod_digest",
            "template_manifest_digest",
            "factory_version",
            "approver",
            "decided_at",
            "note",
            "source_artifact_digest",
            "created_at",
        },
        "gate_evidence": {
            "id",
            "run_id",
            "gate_id",
            "name",
            "status",
            "required",
            "started_at",
            "finished_at",
            "command",
            "exit_code",
            "facts_json",
            "artifacts_json",
            "created_at",
        },
        "trace_events": {
            "id",
            "run_id",
            "ts",
            "stage",
            "attempt",
            "event",
            "status",
            "duration_ms",
            "tokens_in",
            "tokens_out",
            "tool",
            "idempotency_key",
            "error_code",
            "payload_digest",
        },
    }
    conn = sqlite3.connect(str(db_path))
    try:
        for table, expected in expected_columns.items():
            columns = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
            assert columns == expected
    finally:
        conn.close()


def test_refuses_newer_schema_version(tmp_path: Path) -> None:
    store = _new_store(tmp_path)
    store.close()
    db_path = tmp_path / "runs" / RUN_ID / "state.sqlite3"
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("PRAGMA user_version = 3")
        conn.commit()
    finally:
        conn.close()
    with pytest.raises(UnsupportedSchemaVersion) as exc:
        RunStore(db_path)
    assert exc.value.found_version == 3


def test_run_create_get_update(tmp_path: Path) -> None:
    store = _new_store(tmp_path)
    try:
        run = store.get_run(RUN_ID)
        assert run["run_id"] == RUN_ID
        assert run["service_name"] == "example-service"
        assert run["mode"] == "scripted"
        assert run["status"] == "running"
        assert run["next_stage"] is None
        assert run["factory_version"] == "0.1.0"
        assert run["config_json"] == canonical_json({"model": {"mode": "scripted"}})
        assert run["created_at"].endswith("Z")
        assert run["updated_at"].endswith("Z")

        store.update_run(
            RUN_ID,
            status="rejected_spec",
            error_code="unsupported_feature",
            next_stage=None,
            config={"model": {"mode": "scripted"}, "scenario": "default"},
        )
        updated = store.get_run(RUN_ID)
        assert updated["status"] == "rejected_spec"
        assert updated["error_code"] == "unsupported_feature"
        assert json.loads(updated["config_json"]) == {
            "model": {"mode": "scripted"},
            "scenario": "default",
        }

        with pytest.raises(ValueError):
            store.update_run(RUN_ID, unknown_field=1)
        with pytest.raises(KeyError):
            store.get_run("missing-run")
        with pytest.raises(KeyError):
            store.update_run("missing-run", status="failed")
    finally:
        store.close()


def test_artifact_metadata_row_and_checkpoint_commit(tmp_path: Path) -> None:
    db_path = tmp_path / "runs" / RUN_ID / "state.sqlite3"
    store = _new_store(tmp_path)
    try:
        artifact_id = store.record_artifact(
            RUN_ID,
            "spec_gate",
            "validation_verdict",
            "artifacts/spec_gate/validation_verdict.json",
            SHA_A,
        )
        assert isinstance(artifact_id, int)
        rows = _rows(db_path, "SELECT * FROM artifacts")
        assert len(rows) == 1
        assert rows[0]["run_id"] == RUN_ID
        assert rows[0]["stage"] == "spec_gate"
        assert rows[0]["artifact_type"] == "validation_verdict"
        assert rows[0]["path"] == "artifacts/spec_gate/validation_verdict.json"
        assert rows[0]["sha256"] == SHA_A
        assert str(rows[0]["created_at"]).endswith("Z")

        # Upsert same (run_id, stage, artifact_type) updates metadata in place.
        store.record_artifact(
            RUN_ID,
            "spec_gate",
            "validation_verdict",
            "artifacts/spec_gate/validation_verdict.json",
            SHA_B,
        )
        rows = _rows(db_path, "SELECT * FROM artifacts")
        assert len(rows) == 1
        assert rows[0]["sha256"] == SHA_B

        counters = {"iterations": 1, "tokens": 12, "tokens_in": 10, "tokens_out": 2}
        checkpoint_id = store.commit_step(
            RUN_ID,
            stage="spec_gate",
            step="validation",
            counters=counters,
            model_call_index=1,
            artifacts=[
                _meta("validation_verdict", sha=SHA_A),
                _meta("normalized_spec", sha=SHA_B),
            ],
        )
        assert isinstance(checkpoint_id, int)
        latest = store.latest_checkpoint(RUN_ID)
        assert latest is not None
        assert latest["id"] == checkpoint_id
        assert latest["stage"] == "spec_gate"
        assert latest["step"] == "validation"
        assert latest["artifact_type"] == "validation_verdict"
        assert latest["artifact_path"] == "artifacts/spec_gate/validation_verdict.json"
        assert latest["artifact_sha256"] == SHA_A
        assert json.loads(latest["counters_json"]) == counters
        assert latest["model_call_index"] == 1
        artifact_rows = _rows(
            db_path, "SELECT artifact_type, sha256 FROM artifacts ORDER BY artifact_type"
        )
        assert artifact_rows == [
            {"artifact_type": "normalized_spec", "sha256": SHA_B},
            {"artifact_type": "validation_verdict", "sha256": SHA_A},
        ]
        # AUTOINCREMENT creates sqlite_sequence, but list_tables still returns only the 8 v1 tables.
        assert store.list_tables() == sorted(TABLES)
    finally:
        store.close()


def test_commit_step_is_atomic(tmp_path: Path) -> None:
    db_path = tmp_path / "runs" / RUN_ID / "state.sqlite3"
    store = _new_store(tmp_path)
    try:
        bad_meta = ArtifactMeta.model_construct(
            run_id=RUN_ID,
            stage=None,
            artifact_type="broken",
            path="artifacts/spec_gate/broken.json",
            sha256=SHA_A,
            created_at="2026-01-01T00:00:00Z",
        )
        with pytest.raises(sqlite3.IntegrityError):
            store.commit_step(
                RUN_ID,
                stage="spec_gate",
                step="validation",
                counters={"iterations": 1},
                model_call_index=0,
                artifacts=[bad_meta],
            )
        assert _rows(db_path, "SELECT * FROM checkpoints") == []
        assert _rows(db_path, "SELECT * FROM artifacts") == []
        assert store.latest_checkpoint(RUN_ID) is None

        checkpoint_id = store.commit_step(
            RUN_ID,
            stage="spec_gate",
            step="validation",
            counters={"iterations": 1},
            model_call_index=1,
            artifacts=[_meta("validation_verdict")],
        )
        assert checkpoint_id > 0
        assert len(_rows(db_path, "SELECT * FROM checkpoints")) == 1
        assert len(_rows(db_path, "SELECT * FROM artifacts")) == 1
    finally:
        store.close()


def test_model_call_index_cache_reuse_and_failure(tmp_path: Path) -> None:
    db_path = tmp_path / "runs" / RUN_ID / "state.sqlite3"
    store = _new_store(tmp_path)
    try:
        first_id, first_index = store.start_model_call(
            RUN_ID, "spec_gate", "default", "digest-1", "scripted", attempt=0
        )
        assert first_index == 1
        assert first_id == 1
        # Pending row is committed before the adapter call.
        assert (
            _rows(db_path, "SELECT status FROM model_calls WHERE id = 1")[0]["status"] == "pending"
        )
        pending_row = store.get_model_call(first_id)
        assert pending_row is not None
        assert pending_row["model_call_index"] == 1
        assert pending_row["scenario"] == "default"
        assert pending_row["adapter"] == "scripted"
        assert pending_row["attempt"] == 0
        assert store.get_committed_model_response(RUN_ID, "spec_gate", 1, "digest-1") is None

        response = {"structured": {"findings": []}, "content": None, "tool_calls": []}
        store.complete_model_call(first_id, response, 10, 2, "stop", 55)
        committed = store.get_committed_model_response(RUN_ID, "spec_gate", 1, "digest-1")
        assert committed == response
        assert store.get_committed_model_response(RUN_ID, "spec_gate", 1, "other-digest") is None
        assert store.get_committed_model_response(RUN_ID, "spec_gate", 2, "digest-1") is None
        assert store.get_committed_model_response(RUN_ID, "planner", 1, "digest-1") is None
        completed_row = store.get_model_call(first_id)
        assert completed_row is not None
        assert completed_row["status"] == "committed"
        assert completed_row["tokens_in"] == 10
        assert completed_row["tokens_out"] == 2
        assert completed_row["finish_reason"] == "stop"
        assert completed_row["duration_ms"] == 55

        second_id, second_index = store.start_model_call(
            RUN_ID, "spec_gate", "default", "digest-2", "scripted", attempt=1
        )
        assert second_index == 2
        assert second_id != first_id
        store.fail_model_call(second_id, "model_unavailable", 12)
        failed_row = store.get_model_call(second_id)
        assert failed_row is not None
        assert failed_row["status"] == "failed"
        assert failed_row["error_code"] == "model_unavailable"
        assert failed_row["duration_ms"] == 12
        assert store.get_committed_model_response(RUN_ID, "spec_gate", 2, "digest-2") is None

        other_stage_id, other_stage_index = store.start_model_call(
            RUN_ID, "planner", "default", "digest-1", "scripted"
        )
        assert other_stage_index == 1
        assert other_stage_id == 3
        calls = store.list_model_calls(RUN_ID)
        assert [(call["stage"], call["model_call_index"]) for call in calls] == [
            ("spec_gate", 1),
            ("spec_gate", 2),
            ("planner", 1),
        ]

        with pytest.raises(KeyError):
            store.complete_model_call(999, response, 1, 1, "stop", 1)
        with pytest.raises(KeyError):
            store.fail_model_call(999, "model_unavailable", 1)
    finally:
        store.close()


def test_trace_events_append_and_list_exact_fields(tmp_path: Path) -> None:
    store = _new_store(tmp_path)
    try:
        event_id = store.append_trace_event(
            RUN_ID,
            {
                "stage": "spec_gate",
                "attempt": 0,
                "event": "stage_started",
                "status": "running",
                "duration_ms": 1,
                "tokens_in": 0,
                "tokens_out": 0,
                "tool": None,
                "idempotency_key": None,
                "error_code": None,
                "payload_digest": "sha256:" + "c" * 64,
                "prompt": "RAW PROMPT MUST NOT BE STORED",
                "response": "RAW RESPONSE MUST NOT BE STORED",
            },
        )
        assert isinstance(event_id, int)
        store.append_trace_event(
            RUN_ID,
            {
                "ts": "2026-12-25T12:00:00Z",
                "stage": "spec_gate",
                "attempt": 0,
                "event": "gate_result",
                "status": "pass",
            },
        )
        rows = store.list_trace_events(RUN_ID)
        assert len(rows) == 2
        assert set(rows[0]) == TRACE_FIELDS
        assert rows[0]["run_id"] == RUN_ID
        assert rows[0]["event"] == "stage_started"
        assert str(rows[0]["ts"]).endswith("Z")
        assert "prompt" not in rows[0]
        assert "response" not in rows[0]
        assert rows[1]["ts"] == "2026-12-25T12:00:00Z"
        assert rows[1]["event"] == "gate_result"
        assert rows[1]["status"] == "pass"

        with pytest.raises(ValueError):
            store.append_trace_event(RUN_ID, {"stage": "spec_gate"})
    finally:
        store.close()


def test_approval_records_list_latest_and_fields(tmp_path: Path) -> None:
    store = _new_store(tmp_path)
    try:
        assert store.list_approvals(RUN_ID) == []
        assert store.latest_approval(RUN_ID) is None
        first_id = store.record_approval(
            RUN_ID,
            decision="no",
            spec_digest="sha256:" + "1" * 64,
            plan_digest="sha256:" + "2" * 64,
            dod_digest="sha256:" + "3" * 64,
            template_manifest_digest="sha256:" + "4" * 64,
            factory_version="0.1.0",
            approver="alice",
            decided_at="2026-12-25T12:05:00Z",
            note="first decision",
        )
        second_id = store.record_approval(
            RUN_ID,
            decision="yes",
            spec_digest="sha256:" + "5" * 64,
            plan_digest="sha256:" + "6" * 64,
            dod_digest="sha256:" + "7" * 64,
            template_manifest_digest="sha256:" + "8" * 64,
            factory_version="0.1.0",
            approver="bob",
            decided_at="2026-12-25T12:06:00Z",
            source_artifact_digest="sha256:" + "9" * 64,
        )
        assert first_id < second_id
        rows = store.list_approvals(RUN_ID)
        assert [row["id"] for row in rows] == [first_id, second_id]
        assert [row["decision"] for row in rows] == ["no", "yes"]
        assert rows[0]["spec_digest"] == "sha256:" + "1" * 64
        assert rows[0]["plan_digest"] == "sha256:" + "2" * 64
        assert rows[0]["dod_digest"] == "sha256:" + "3" * 64
        assert rows[0]["template_manifest_digest"] == "sha256:" + "4" * 64
        assert rows[0]["factory_version"] == "0.1.0"
        assert rows[0]["approver"] == "alice"
        assert rows[0]["decided_at"] == "2026-12-25T12:05:00Z"
        assert rows[0]["note"] == "first decision"
        assert rows[0]["source_artifact_digest"] is None
        assert rows[1]["note"] == ""
        assert rows[1]["source_artifact_digest"] == "sha256:" + "9" * 64
        for row in rows:
            assert row["run_id"] == RUN_ID
            assert str(row["created_at"]).endswith("Z")
        latest = store.latest_approval(RUN_ID)
        assert latest is not None
        assert latest["id"] == second_id
        assert latest["approver"] == "bob"
        assert store.list_approvals("missing-run") == []
        assert store.latest_approval("missing-run") is None
    finally:
        store.close()


def test_list_artifacts_returns_rows_ordered_by_id(tmp_path: Path) -> None:
    store = _new_store(tmp_path)
    try:
        assert store.list_artifacts(RUN_ID) == []
        store.commit_step(
            RUN_ID,
            stage="spec_gate",
            step="validation",
            counters={},
            model_call_index=0,
            artifacts=[_meta("validation_verdict"), _meta("normalized_spec", sha=SHA_B)],
        )
        planner_meta = ArtifactMeta(
            run_id=RUN_ID,
            stage="planner",
            artifact_type="plan",
            path="artifacts/planner/plan.json",
            sha256=SHA_A,
        )
        store.commit_step(
            RUN_ID,
            stage="planner",
            step="stage_result",
            counters={},
            model_call_index=1,
            artifacts=[planner_meta],
        )
        rows = store.list_artifacts(RUN_ID)
        assert [(row["stage"], row["artifact_type"]) for row in rows] == [
            ("spec_gate", "validation_verdict"),
            ("spec_gate", "normalized_spec"),
            ("planner", "plan"),
        ]
        assert [row["id"] for row in rows] == sorted(row["id"] for row in rows)
        assert rows[1]["sha256"] == SHA_B
        assert rows[2]["path"] == "artifacts/planner/plan.json"
        # Upserting the same artifact updates in place instead of adding a row.
        store.record_artifact(
            RUN_ID,
            "planner",
            "plan",
            "artifacts/planner/plan.json",
            SHA_B,
        )
        updated = store.list_artifacts(RUN_ID)
        assert len(updated) == 3
        assert updated[2]["sha256"] == SHA_B
    finally:
        store.close()


def test_tool_call_ledger_lifecycle_and_idempotency(tmp_path: Path) -> None:
    store = _new_store(tmp_path)
    try:
        assert store.list_tool_calls(RUN_ID) == []
        assert store.get_tool_call_by_idempotency_key(RUN_ID, "missing") is None

        first_id = store.start_tool_call(
            RUN_ID,
            "builder",
            "write_file",
            "write:src/demo/domain/model.py",
            "idem-1",
            "sha256:" + "1" * 64,
        )
        assert isinstance(first_id, int)
        pending = store.get_tool_call_by_idempotency_key(RUN_ID, "idem-1")
        assert pending is not None
        assert pending["id"] == first_id
        assert pending["stage"] == "builder"
        assert pending["tool_name"] == "write_file"
        assert pending["action_key"] == "write:src/demo/domain/model.py"
        assert pending["status"] == "pending"
        assert pending["input_digest"] == "sha256:" + "1" * 64
        assert pending["result_json"] is None
        assert pending["error_code"] is None
        created_at = datetime.fromisoformat(str(pending["created_at"]).replace("Z", "+00:00"))
        updated_at = datetime.fromisoformat(str(pending["updated_at"]).replace("Z", "+00:00"))
        assert created_at == updated_at

        with pytest.raises(sqlite3.IntegrityError):
            store.start_tool_call(
                RUN_ID,
                "builder",
                "write_file",
                "write:src/demo/domain/model.py",
                "idem-1",
                "sha256:" + "2" * 64,
            )

        second_id = store.start_tool_call(
            RUN_ID,
            "builder",
            "read_file",
            "read:src/demo/domain/model.py",
            "idem-2",
            "sha256:" + "2" * 64,
        )
        third_id = store.start_tool_call(
            RUN_ID,
            "builder",
            "list_files",
            "list:src",
            "idem-3",
            "sha256:" + "3" * 64,
        )
        assert first_id < second_id < third_id
        assert [call["id"] for call in store.list_tool_calls(RUN_ID)] == [
            first_id,
            second_id,
            third_id,
        ]

        store.complete_tool_call(first_id, {"b": 1, "a": {"z": 2, "y": 1}})
        completed = store.get_tool_call_by_idempotency_key(RUN_ID, "idem-1")
        assert completed is not None
        assert completed["status"] == "committed"
        assert completed["result_json"] == canonical_json({"a": {"y": 1, "z": 2}, "b": 1})
        assert completed["error_code"] is None
        completed_updated = datetime.fromisoformat(
            str(completed["updated_at"]).replace("Z", "+00:00")
        )
        assert completed_updated >= created_at

        store.fail_tool_call(second_id, "path_rejected", {"reason": "outside", "path": "../x"})
        failed = store.get_tool_call_by_idempotency_key(RUN_ID, "idem-2")
        assert failed is not None
        assert failed["status"] == "failed"
        assert failed["error_code"] == "path_rejected"
        assert failed["result_json"] == canonical_json({"path": "../x", "reason": "outside"})

        store.fail_tool_call(third_id, "tool_error")
        failed_without_result = store.get_tool_call_by_idempotency_key(RUN_ID, "idem-3")
        assert failed_without_result is not None
        assert failed_without_result["status"] == "failed"
        assert failed_without_result["error_code"] == "tool_error"
        assert failed_without_result["result_json"] is None

        assert store.get_tool_call_by_idempotency_key("missing-run", "idem-1") is None

        with pytest.raises(KeyError):
            store.complete_tool_call(999, {"ok": True})
        with pytest.raises(KeyError):
            store.fail_tool_call(999, "tool_error")
    finally:
        store.close()


def test_gate_evidence_record_and_list_raw_rows(tmp_path: Path) -> None:
    store = _new_store(tmp_path)
    try:
        assert store.list_gate_evidence(RUN_ID) == []
        first_id = store.record_gate_evidence(
            RUN_ID,
            gate_id="G3",
            name="static_quality",
            status="pass",
            required=True,
            started_at="2026-12-26T00:00:00Z",
            finished_at="2026-12-26T00:00:05Z",
            command="ruff check .",
            exit_code=0,
            facts={"b": 2, "a": 1},
            artifacts=[{"path": "artifacts/verifier_repair/junit.xml", "sha256": SHA_A}],
        )
        second_id = store.record_gate_evidence(
            RUN_ID,
            gate_id="G4",
            name="unit_tests",
            status="fail",
            required=False,
            started_at="2026-12-26T00:00:06Z",
            finished_at="2026-12-26T00:00:10Z",
            command="pytest tests/unit",
            exit_code=1,
            facts={"passed": 2, "failed": 1},
            artifacts=[],
        )
        assert isinstance(first_id, int)
        assert first_id < second_id

        rows = store.list_gate_evidence(RUN_ID)
        assert [row["id"] for row in rows] == [first_id, second_id]
        assert rows[0]["run_id"] == RUN_ID
        assert rows[0]["gate_id"] == "G3"
        assert rows[0]["name"] == "static_quality"
        assert rows[0]["status"] == "pass"
        assert rows[0]["required"] == 1
        assert rows[0]["started_at"] == "2026-12-26T00:00:00Z"
        assert rows[0]["finished_at"] == "2026-12-26T00:00:05Z"
        assert rows[0]["command"] == "ruff check ."
        assert rows[0]["exit_code"] == 0
        assert rows[0]["facts_json"] == canonical_json({"a": 1, "b": 2})
        assert json.loads(rows[0]["artifacts_json"]) == [
            {"path": "artifacts/verifier_repair/junit.xml", "sha256": SHA_A}
        ]
        created_at = datetime.fromisoformat(str(rows[0]["created_at"]).replace("Z", "+00:00"))
        assert created_at.year == 2026

        assert rows[1]["gate_id"] == "G4"
        assert rows[1]["required"] == 0
        assert rows[1]["exit_code"] == 1
        assert json.loads(rows[1]["facts_json"]) == {"failed": 1, "passed": 2}
        assert json.loads(rows[1]["artifacts_json"]) == []
        assert store.list_gate_evidence("missing-run") == []
    finally:
        store.close()
