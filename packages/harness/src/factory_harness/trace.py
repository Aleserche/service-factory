"""Trace event recording and trace.jsonl export."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from factory_harness.redaction import Redactor
from factory_harness.state.envelope import utc_now
from factory_harness.state.store import RunStore

TRACE_FIELDS: tuple[str, ...] = (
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
)


def record_trace_event(
    store: RunStore,
    run_id: str,
    event: Mapping[str, Any],
    *,
    redactor: Redactor | None = None,
) -> int:
    """Redacts and appends a committed trace event; raw prompts/responses are dropped."""
    redact = redactor or Redactor()
    raw = dict(event)
    event_name = raw.get("event")
    if not isinstance(event_name, str) or not event_name:
        raise ValueError("trace event requires a non-empty 'event' name")
    payload: dict[str, Any] = {}
    for field in TRACE_FIELDS:
        if field == "run_id":
            payload[field] = run_id
            continue
        value = raw.get(field)
        if field == "ts" and not value:
            value = utc_now()
        if isinstance(value, str):
            value = redact.redact_text(value)
        payload[field] = value
    return store.append_trace_event(run_id, payload)


def write_trace_jsonl(
    run_dir: str | Path,
    store: RunStore,
    run_id: str,
    *,
    redactor: Redactor | None = None,
) -> Path:
    """Writes trace.jsonl from committed trace rows with the exact required fields."""
    redact = redactor or Redactor()
    rows = store.list_trace_events(run_id)
    lines: list[str] = []
    for row in rows:
        record: dict[str, Any] = {}
        for field in TRACE_FIELDS:
            value = row.get(field)
            if isinstance(value, str):
                value = redact.redact_text(value)
            record[field] = value
        lines.append(json.dumps(record, ensure_ascii=False, separators=(",", ":")))
    path = Path(run_dir) / "trace.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f"{path.name}.tmp")
    tmp_path.write_text(
        ("\n".join(lines) + "\n") if lines else "",
        encoding="utf-8",
    )
    tmp_path.replace(path)
    return path


export_trace_jsonl = write_trace_jsonl
