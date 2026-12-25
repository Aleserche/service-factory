from __future__ import annotations

import json
from pathlib import Path

import pytest
from factory_harness.redaction import REDACTED, Redactor, scan_sensitive_text
from factory_harness.state.store import RunStore
from factory_harness.trace import (
    TRACE_FIELDS,
    export_trace_jsonl,
    record_trace_event,
    write_trace_jsonl,
)

RUN_ID = "20261225T120000Z-example-a1b2c3"


def _store(tmp_path: Path) -> tuple[RunStore, Path]:
    run_dir = tmp_path / "runs" / RUN_ID
    store = RunStore(run_dir / "state.sqlite3")
    store.create_run(
        RUN_ID,
        service_name="example-service",
        mode="scripted",
        factory_version="0.1.0",
    )
    return store, run_dir


def test_record_trace_event_drops_prompts_and_responses(tmp_path: Path) -> None:
    store, _ = _store(tmp_path)
    try:
        event_id = record_trace_event(
            store,
            RUN_ID,
            {
                "stage": "spec_gate",
                "attempt": 0,
                "event": "model_request",
                "status": "running",
                "duration_ms": 0,
                "tokens_in": 10,
                "payload_digest": "sha256:" + "d" * 64,
                "prompt": "RAW PROMPT",
                "response": "RAW RESPONSE",
            },
        )
        assert event_id > 0
        rows = store.list_trace_events(RUN_ID)
        assert len(rows) == 1
        assert set(rows[0]) == set(TRACE_FIELDS)
        assert rows[0]["event"] == "model_request"
        assert rows[0]["tokens_in"] == 10
        assert str(rows[0]["ts"]).endswith("Z")
    finally:
        store.close()


def test_write_trace_jsonl_exact_fields_redacted_and_ordered(tmp_path: Path) -> None:
    store, run_dir = _store(tmp_path)
    try:
        redactor = Redactor(secret_values=["very-secret-token"])
        record_trace_event(
            store,
            RUN_ID,
            {
                "ts": "2026-12-25T12:00:00Z",
                "stage": "spec_gate",
                "attempt": 0,
                "event": "stage_started",
                "status": "running",
                "error_code": "leaked very-secret-token at 10.9.8.7 and kafka.lab.svc",
                "prompt": "RAW PROMPT SHOULD NEVER APPEAR",
                "response": "RAW RESPONSE SHOULD NEVER APPEAR",
            },
        )
        record_trace_event(
            store,
            RUN_ID,
            {
                "stage": "spec_gate",
                "attempt": 0,
                "event": "gate_result",
                "status": "pass",
                "payload_digest": "sha256:" + "e" * 64,
            },
            redactor=redactor,
        )
        path = write_trace_jsonl(run_dir, store, RUN_ID, redactor=redactor)
        assert path == run_dir / "trace.jsonl"
        assert path.is_file()
        text = path.read_text(encoding="utf-8")
        assert "very-secret-token" not in text
        assert "10.9.8.7" not in text
        assert "kafka.lab.svc" not in text
        assert "RAW PROMPT" not in text
        assert "RAW RESPONSE" not in text
        assert REDACTED in text
        assert scan_sensitive_text(text) == []

        lines = [json.loads(line) for line in text.splitlines()]
        assert len(lines) == 2
        for record in lines:
            assert set(record) == set(TRACE_FIELDS)
            assert record["run_id"] == RUN_ID
        assert lines[0]["event"] == "stage_started"
        assert lines[0]["ts"] == "2026-12-25T12:00:00Z"
        assert lines[1]["event"] == "gate_result"
        assert str(lines[1]["ts"]).endswith("Z")
        assert lines[1]["payload_digest"] == "sha256:" + "e" * 64
        assert export_trace_jsonl is write_trace_jsonl
    finally:
        store.close()


def test_record_trace_event_requires_event_name(tmp_path: Path) -> None:
    store, _ = _store(tmp_path)
    try:
        with pytest.raises(ValueError):
            record_trace_event(store, RUN_ID, {"stage": "spec_gate"})
    finally:
        store.close()
