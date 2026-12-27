from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from factory_harness.state.store import (
    ECONOMICS_TABLES,
    SCHEMA_VERSION,
    TABLES,
    RunStore,
)

RUN_ID = "20261227T120000Z-example-a1b2c3"
V1_SCHEMA = """
CREATE TABLE runs (
    run_id TEXT PRIMARY KEY,
    service_name TEXT NOT NULL,
    mode TEXT NOT NULL,
    status TEXT NOT NULL,
    next_stage TEXT,
    factory_version TEXT NOT NULL,
    spec_digest TEXT,
    error_code TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    config_json TEXT NOT NULL
);
CREATE TABLE model_calls (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    stage TEXT NOT NULL,
    attempt INTEGER NOT NULL DEFAULT 0,
    model_call_index INTEGER NOT NULL,
    scenario TEXT NOT NULL,
    request_digest TEXT NOT NULL,
    adapter TEXT NOT NULL,
    status TEXT NOT NULL,
    response_json TEXT,
    tokens_in INTEGER,
    tokens_out INTEGER,
    finish_reason TEXT,
    error_code TEXT,
    duration_ms INTEGER,
    created_at TEXT NOT NULL,
    UNIQUE(run_id, stage, model_call_index)
);
"""


def _new_store(tmp_path: Path) -> RunStore:
    store = RunStore(tmp_path / "runs" / RUN_ID / "state.sqlite3")
    store.create_run(RUN_ID, "example-service", "scripted", "0.1.0")
    return store


def _start_logical_call(store: RunStore) -> int:
    call_id, _ = store.start_model_call(
        RUN_ID,
        "spec_gate",
        "default",
        "sha256:" + "a" * 64,
        "scripted",
        attempt=1,
    )
    return call_id


def _start_request(store: RunStore, call_id: int, *, reason: str = "initial") -> int:
    return store.start_model_api_request(
        RUN_ID,
        logical_call_id=call_id,
        stage="spec_gate",
        model_call_index=1,
        attempt=1,
        scenario="default",
        request_digest="sha256:" + "a" * 64,
        provider="opencode",
        adapter="opencode",
        model_id="example-model",
        reason=reason,
        fallback_index=0,
        repair_cycle=None,
    )


def test_v1_database_is_migrated_additively(tmp_path: Path) -> None:
    db_path = tmp_path / "state.sqlite3"
    conn = sqlite3.connect(db_path)
    try:
        conn.executescript(V1_SCHEMA)
        conn.execute("PRAGMA user_version = 1")
        conn.execute(
            "INSERT INTO runs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                RUN_ID,
                "example-service",
                "scripted",
                "completed",
                None,
                "0.1.0",
                None,
                None,
                "2026-12-27T00:00:00Z",
                "2026-12-27T00:00:01Z",
                "{}",
            ),
        )
        conn.execute(
            "INSERT INTO model_calls (run_id, stage, attempt, model_call_index, scenario, "
            "request_digest, adapter, status, tokens_in, tokens_out, created_at) "
            "VALUES (?, 'spec_gate', 1, 1, 'default', 'digest', 'scripted', 'committed', 3, 2, "
            "'2026-12-27T00:00:00Z')",
            (RUN_ID,),
        )
        conn.commit()
    finally:
        conn.close()

    store = RunStore(db_path)
    try:
        assert store.get_run(RUN_ID)["status"] == "completed"
        assert len(store.list_model_calls(RUN_ID)) == 1
        assert set(ECONOMICS_TABLES) <= set(store.list_tables())
        assert "model_api_requests" in store.list_tables()
        assert "operation_spans" in store.list_tables()
        assert "legacy_model_calls" in store.list_tables()
        assert store.legacy_model_call_boundary(RUN_ID) == 1
        snapshots = store.list_legacy_model_calls(RUN_ID)
        assert len(snapshots) == 1
        assert snapshots[0]["status"] == "committed"
        assert snapshots[0]["tokens_in"] == 3
        assert snapshots[0]["tokens_out"] == 2
    finally:
        store.close()

    conn = sqlite3.connect(db_path)
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION == 2
        assert conn.execute("SELECT COUNT(*) FROM model_calls").fetchone()[0] == 1
    finally:
        conn.close()


def test_v1_pending_call_snapshot_survives_resume_overwrite(tmp_path: Path) -> None:
    db_path = tmp_path / "state.sqlite3"
    conn = sqlite3.connect(db_path)
    try:
        conn.executescript(V1_SCHEMA)
        conn.execute("PRAGMA user_version = 1")
        conn.execute(
            "INSERT INTO runs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                RUN_ID,
                "example-service",
                "live",
                "running",
                None,
                "0.1.0",
                None,
                None,
                "2026-12-27T00:00:00Z",
                "2026-12-27T00:00:01Z",
                "{}",
            ),
        )
        conn.execute(
            "INSERT INTO model_calls (run_id, stage, attempt, model_call_index, scenario, "
            "request_digest, adapter, status, created_at) "
            "VALUES (?, 'builder', 1, 1, 'default', 'digest', 'opencode', 'pending', "
            "'2026-12-27T00:00:00Z')",
            (RUN_ID,),
        )
        conn.commit()
    finally:
        conn.close()

    store = RunStore(db_path)
    try:
        pending = store.list_legacy_model_calls(RUN_ID)
        assert len(pending) == 1
        assert pending[0]["status"] == "pending"
        call_id = int(pending[0]["id"])
        store.restart_model_call(
            call_id,
            scenario="default",
            request_digest="digest",
            adapter="opencode",
            attempt=2,
        )
        store.complete_model_call(call_id, {"structured": {"ok": True}}, 10, 5, "stop", 250)
        assert store.list_model_calls(RUN_ID)[0]["status"] == "committed"
        snapshot = store.list_legacy_model_calls(RUN_ID)
        assert len(snapshot) == 1
        assert snapshot[0]["status"] == "pending"
        assert snapshot[0]["tokens_in"] is None
        assert snapshot[0]["tokens_out"] is None
    finally:
        store.close()


def test_existing_v2_database_gets_missing_additive_economics_tables(tmp_path: Path) -> None:
    db_path = tmp_path / "runs" / RUN_ID / "state.sqlite3"
    store = _new_store(tmp_path)
    store.close()
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("DROP TABLE counter_events")
        conn.execute("PRAGMA user_version = 2")
        conn.commit()
    finally:
        conn.close()
    reopened = RunStore(db_path)
    try:
        assert "counter_events" in reopened.list_tables()
        assert reopened.get_run(RUN_ID)["run_id"] == RUN_ID
    finally:
        reopened.close()


def test_fresh_schema_has_economics_tables(tmp_path: Path) -> None:
    store = _new_store(tmp_path)
    try:
        tables = set(store.list_tables())
        assert {
            "model_api_requests",
            "model_contexts",
            "context_units",
            "context_compaction_events",
            "operation_spans",
        } <= tables
        assert tables == set(TABLES)
    finally:
        store.close()


def test_request_lifecycle_and_interruption_lose_nothing(tmp_path: Path) -> None:
    store = _new_store(tmp_path)
    try:
        call_id = _start_logical_call(store)
        request_id = _start_request(store, call_id)
        pending = store.get_model_api_request(request_id)
        assert pending is not None
        assert pending["status"] == "pending"
        assert pending["input_tokens"] is None
        assert pending["billing_status"] == "unknown"

        store.complete_model_api_request(
            request_id,
            outcome="success",
            duration_ms=120,
            finish_reason="stop",
            error_code=None,
            input_tokens=10,
            output_tokens=4,
            cached_input_tokens=6,
            cache_write_tokens=None,
            reasoning_tokens=1,
            total_tokens=14,
            total_tokens_source="derived",
            provider_reported_cost=None,
            provider_cost_currency=None,
            usage_source="provider_reported",
            usage_semantics="openai_chat_completions_v1",
            billing_status="measured",
        )
        completed = store.get_model_api_request(request_id)
        assert completed is not None
        assert completed["status"] == "completed"
        assert completed["outcome"] == "success"
        assert completed["input_tokens"] == 10
        assert completed["cached_input_tokens"] == 6
        assert completed["reasoning_tokens"] == 1
        assert completed["duration_ms"] == 120
        assert completed["billing_status"] == "measured"

        second_id = _start_request(store, call_id, reason="unavailable_retry")
        pending_second = store.get_model_api_request(second_id)
        assert pending_second is not None
        assert pending_second["status"] == "pending"
        interrupted = store.interrupt_pending_model_api_requests(RUN_ID)
        assert interrupted == 1
        after = store.get_model_api_request(second_id)
        assert after is not None
        assert after["status"] == "interrupted"
        assert after["outcome"] == "interrupted"
        assert after["error_code"] == "interrupted_unknown"
        assert after["billing_status"] == "unknown"
        assert after["duration_ms"] is None
        # Completed history is untouched.
        still_completed = store.get_model_api_request(request_id)
        assert still_completed is not None
        assert still_completed["status"] == "completed"
        assert len(store.list_model_api_requests(RUN_ID)) == 2
    finally:
        store.close()


def test_failed_request_records_no_usage_values(tmp_path: Path) -> None:
    store = _new_store(tmp_path)
    try:
        call_id = _start_logical_call(store)
        request_id = _start_request(store, call_id)
        store.fail_model_api_request(
            request_id, outcome="timeout", error_code="model_unavailable", duration_ms=500
        )
        row = store.get_model_api_request(request_id)
        assert row is not None
        assert row["status"] == "failed"
        assert row["outcome"] == "timeout"
        assert row["error_code"] == "model_unavailable"
        assert row["billing_status"] == "unknown"
        assert row["input_tokens"] is None
        assert row["output_tokens"] is None
        assert row["usage_source"] == "unavailable"
    finally:
        store.close()


def test_context_units_compaction_and_spans_are_idempotent(tmp_path: Path) -> None:
    store = _new_store(tmp_path)
    try:
        call_id = _start_logical_call(store)
        first = store.record_model_context(
            RUN_ID,
            logical_call_id=call_id,
            stage="spec_gate",
            model_call_index=1,
            estimated_request_tokens=100,
            component_counts={
                "system_instructions": 20,
                "tool_definitions": 10,
                "selected_context": 50,
                "conversation_history": 15,
                "tool_results": 5,
            },
            units=[
                ("digest-system", "system_instructions", 20),
                ("digest-tools", "tool_definitions", 10),
                ("digest-selected", "selected_context", 50),
            ],
            estimator="char_div_4_v1",
        )
        assert first["introduced_tokens"] == 80
        assert first["repeated_tokens"] == 20
        again = store.record_model_context(
            RUN_ID,
            logical_call_id=call_id,
            stage="spec_gate",
            model_call_index=1,
            estimated_request_tokens=999,
            component_counts={},
            units=[("digest-other", "selected_context", 999)],
            estimator="char_div_4_v1",
        )
        assert again["id"] == first["id"]
        assert len(store.list_model_contexts(RUN_ID)) == 1
        units = store.list_context_units(RUN_ID)
        assert len(units) == 3
        assert {unit["unit_digest"] for unit in units} == {
            "digest-system",
            "digest-tools",
            "digest-selected",
        }

        event_id = store.record_context_compaction_event(
            RUN_ID, stage="spec_gate", model_call_index=1, before_tokens=150, after_tokens=100
        )
        duplicate_id = store.record_context_compaction_event(
            RUN_ID, stage="spec_gate", model_call_index=1, before_tokens=200, after_tokens=100
        )
        assert duplicate_id == event_id
        events = store.list_context_compaction_events(RUN_ID)
        assert len(events) == 1
        assert events[0]["saved_tokens"] == 50

        span_id = store.start_operation_span(
            RUN_ID, stage="verifier_repair", operation="gate", name="G3", parallel_group="p1"
        )
        store.finish_operation_span(span_id, status="pass", duration_ms=123)
        spans = store.list_operation_spans(RUN_ID)
        assert len(spans) == 1
        assert spans[0]["id"] == span_id
        assert spans[0]["status"] == "pass"
        assert spans[0]["duration_ms"] == 123
        assert spans[0]["finished_at"] is not None
    finally:
        store.close()


def test_existing_schema_retry_events_get_idempotency_keys_on_migration(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "runs" / RUN_ID / "state.sqlite3"
    store = _new_store(tmp_path)
    try:
        store.record_counter_event(RUN_ID, "schema_retry", stage="builder", model_call_index=3)
    finally:
        store.close()
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("DROP INDEX idx_counter_events_dedupe")
        conn.execute(
            "UPDATE counter_events SET event_key = NULL WHERE run_id = ?",
            (RUN_ID,),
        )
        conn.commit()
    finally:
        conn.close()
    reopened = RunStore(db_path)
    try:
        first_id = reopened.record_counter_event(
            RUN_ID,
            "schema_retry",
            stage="builder",
            model_call_index=3,
            event_key="builder:3:schema_retry",
        )
        second_id = reopened.record_counter_event(
            RUN_ID,
            "schema_retry",
            stage="builder",
            model_call_index=3,
            event_key="builder:3:schema_retry",
        )
        assert first_id == second_id
        assert reopened.counter_event_counts(RUN_ID)["schema_retry"] == 1
    finally:
        reopened.close()
    conn = sqlite3.connect(db_path)
    try:
        row = conn.execute(
            "SELECT event_key FROM counter_events WHERE run_id = ? AND kind = 'schema_retry'",
            (RUN_ID,),
        ).fetchone()
        assert row is not None
        assert row[0] == "builder:3:schema_retry"
    finally:
        conn.close()


def test_counter_events_record_count_and_seed_without_double_counting(tmp_path: Path) -> None:
    store = _new_store(tmp_path)
    try:
        store.record_counter_event(RUN_ID, "repair_attempt", stage="verifier_repair")
        store.record_counter_event(RUN_ID, "schema_retry", stage="builder")
        first_event = store.record_counter_event(
            RUN_ID, "schema_retry", stage="builder", event_key="builder:1"
        )
        duplicate_event = store.record_counter_event(
            RUN_ID, "schema_retry", stage="builder", event_key="builder:1"
        )
        assert duplicate_event == first_event
        assert store.counter_event_counts(RUN_ID) == {
            "repair_attempt": 1,
            "schema_retry": 2,
        }
        assert store.seed_counter_events(RUN_ID, "repair_attempt", 3) == 2
        assert store.seed_counter_events(RUN_ID, "repair_attempt", 2) == 0
        assert store.counter_event_counts(RUN_ID)["repair_attempt"] == 3

        store.commit_step(
            RUN_ID,
            "verifier_repair",
            "stage_result",
            {"repair_attempts": 1, "schema_retries": 4},
            0,
        )
        store.commit_step(
            RUN_ID,
            "dod_report",
            "run_report",
            {"repair_attempts": 5, "schema_retries": 2},
            0,
        )
        assert store.max_checkpoint_counter(RUN_ID, "repair_attempts") == 5
        assert store.max_checkpoint_counter(RUN_ID, "schema_retries") == 4
    finally:
        store.close()


def test_recording_context_requires_logical_call(tmp_path: Path) -> None:
    store = _new_store(tmp_path)
    try:
        with pytest.raises(KeyError):
            store.record_model_context(
                RUN_ID,
                logical_call_id=999,
                stage="spec_gate",
                model_call_index=1,
                estimated_request_tokens=1,
                component_counts={},
                units=[],
                estimator="char_div_4_v1",
            )
    finally:
        store.close()
