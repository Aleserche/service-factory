from __future__ import annotations

import json
from pathlib import Path

import pytest
from factory_harness.metrics.aggregate import aggregate_run_metrics, write_aggregate_files
from factory_harness.metrics.export import build_metrics_document, render_metrics_prom
from factory_harness.metrics.registry import HarnessMetrics
from factory_harness.redaction import Redactor, scan_sensitive_text


def _write_run(
    run_dir: Path,
    *,
    run_id: str,
    tool_calls: int,
    mode: str = "scripted",
    status: str = "completed",
    secret: str | None = None,
) -> None:
    metrics = HarnessMetrics()
    metrics.record_stage_started("builder")
    metrics.record_stage_run("builder", "pass", 1.5)
    metrics.record_model_call("builder", "scripted", "success", 0.2, 10, 5)
    for _ in range(tool_calls):
        metrics.record_tool_call("builder", "write_file", "success", 0.1)
    metrics.record_duplicate_suppression("builder", "write_file")
    metrics.record_fault_injection("builder", "transient_failure")
    metrics.record_context_selection("builder", selected=100, available=200)
    metrics.record_run(mode, "completed", 2.0)
    document = build_metrics_document(
        run_id=run_id,
        mode=mode,
        factory_version="0.1.0",
        status=status,
        metrics=metrics,
        wall_clock_s=2.0,
        gate_results=[{"gate_id": "G1", "status": "pass"}],
        manual_edits=0,
    )
    document["harness_metrics"] = metrics.snapshot_summary()
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "metrics.json").write_text(json.dumps(document), encoding="utf-8")
    trace_line = {
        "ts": "2026-12-26T00:00:00Z",
        "run_id": run_id,
        "stage": "builder",
        "attempt": 1,
        "event": "tool_call",
        "status": "ok",
        "duration_ms": 5,
        "tokens_in": None,
        "tokens_out": None,
        "tool": secret or "write_file",
        "idempotency_key": "sha256:" + "a" * 64,
        "error_code": None,
        "payload_digest": None,
    }
    (run_dir / "trace.jsonl").write_text(json.dumps(trace_line) + "\n", encoding="utf-8")


def test_aggregate_sums_counters_merges_gauges_and_redacts(tmp_path: Path) -> None:
    run1 = tmp_path / "run-one-id"
    run2 = tmp_path / "run-two-id"
    secret = "supersecretTOKENvalue123"
    _write_run(run1, run_id="run-one-id", tool_calls=2, secret=secret)
    _write_run(run2, run_id="run-two-id", tool_calls=3)

    aggregate = aggregate_run_metrics(
        [run1, run2], kind="consecutive_runs", redactor=Redactor(secret_values=[secret])
    )
    assert aggregate["schema_version"] == "1"
    assert aggregate["kind"] == "consecutive_runs"
    assert aggregate["run_count"] == 2
    assert aggregate["runs"] == [
        {
            "status": "completed",
            "wall_clock_s": 2.0,
            "manual_edits": 0,
            "gates": {"G1": "pass"},
            "trace_events": 1,
        },
        {
            "status": "completed",
            "wall_clock_s": 2.0,
            "manual_edits": 0,
            "gates": {"G1": "pass"},
            "trace_events": 1,
        },
    ]
    tool_family = aggregate["harness_metrics"]["factory_harness_tool_calls_total"]
    sample = next(
        item
        for item in tool_family["samples"]
        if item["labels"] == {"stage": "builder", "tool": "write_file", "outcome": "success"}
    )
    assert sample["value"] == 5.0
    duplicate = next(
        item
        for item in aggregate["harness_metrics"]["factory_harness_duplicate_suppressions_total"][
            "samples"
        ]
        if item["labels"] == {"stage": "builder", "tool": "write_file"}
    )
    assert duplicate["value"] == 2.0
    fault = next(
        item
        for item in aggregate["harness_metrics"]["factory_harness_fault_injections_total"][
            "samples"
        ]
        if item["labels"] == {"stage": "builder", "fault": "transient_failure"}
    )
    assert fault["value"] == 2.0
    utilization = aggregate["harness_metrics"]["factory_harness_context_budget_utilization"][
        "samples"
    ][0]
    assert utilization["value"] == 0.5
    trace = aggregate["trace_summary"]
    assert trace["total_events"] == 2
    assert trace["by_tool"] == {"other": 1, "write_file": 1}
    text = json.dumps(aggregate, sort_keys=True)
    assert "run-one-id" not in text
    assert "run-two-id" not in text
    assert secret not in text
    assert scan_sensitive_text(text) == []
    prom_text = render_metrics_prom(aggregate["harness_metrics"])
    assert "run-one-id" not in prom_text
    assert "run-two-id" not in prom_text
    assert secret not in prom_text

    out = tmp_path / "aggregate-out"
    json_path, prom_path, trace_path = write_aggregate_files(
        out, [run1, run2], kind="fault_suite", redactor=Redactor(secret_values=[secret])
    )
    assert json_path.is_file() and prom_path.is_file() and trace_path.is_file()
    assert secret not in json_path.read_text(encoding="utf-8")
    assert secret not in prom_path.read_text(encoding="utf-8")
    assert secret not in trace_path.read_text(encoding="utf-8")


def test_aggregate_rejects_missing_unknown_unbounded_and_empty_inputs(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="at least one run"):
        aggregate_run_metrics([], kind="x")
    with pytest.raises(ValueError, match="missing metrics.json"):
        aggregate_run_metrics([tmp_path / "missing"], kind="x")
    run = tmp_path / "run"
    _write_run(run, run_id="run-id", tool_calls=1)
    doc = json.loads((run / "metrics.json").read_text(encoding="utf-8"))
    doc["harness_metrics"]["factory_harness_tool_calls_total"]["samples"][0]["labels"]["run_id"] = (
        "run-id"
    )
    (run / "metrics.json").write_text(json.dumps(doc), encoding="utf-8")
    with pytest.raises(ValueError, match="unbounded label"):
        aggregate_run_metrics([run], kind="x")
    doc["harness_metrics"] = {"factory_harness_unknown_total": {"samples": []}}
    (run / "metrics.json").write_text(json.dumps(doc), encoding="utf-8")
    with pytest.raises(ValueError, match="unknown metric family"):
        aggregate_run_metrics([run], kind="x")


def test_aggregate_trace_summary_normalizes_free_text_and_requires_trace(
    tmp_path: Path,
) -> None:
    run = tmp_path / "run"
    _write_run(run, run_id="run-free-text", tool_calls=1)
    trace_path = run / "trace.jsonl"
    record = json.loads(trace_path.read_text(encoding="utf-8").splitlines()[0])
    record.update(
        {
            "event": "pingpong.free.text",
            "stage": "pingpong-stage",
            "status": "some free text",
            "tool": "service-specific-tool",
            "error_code": "free text topic",
        }
    )
    trace_path.write_text(json.dumps(record) + "\n", encoding="utf-8")
    aggregate = aggregate_run_metrics([run], kind="fault_suite")
    trace = aggregate["trace_summary"]
    assert trace["by_event"] == {"other": 1}
    assert trace["by_stage"] == {"other": 1}
    assert trace["by_status"] == {"other": 1}
    assert trace["by_tool"] == {"other": 1}
    assert trace["by_error_code"] == {"other": 1}
    assert "pingpong" not in json.dumps(aggregate).lower()

    (run / "trace.jsonl").unlink()
    with pytest.raises(ValueError, match="missing trace.jsonl"):
        aggregate_run_metrics([run], kind="fault_suite")


def test_aggregate_takes_max_gauge_and_rejects_unbounded_sample_names(tmp_path: Path) -> None:
    run1 = tmp_path / "run1"
    run2 = tmp_path / "run2"
    _write_run(run1, run_id="r1", tool_calls=1)
    _write_run(run2, run_id="r2", tool_calls=1)
    doc1 = json.loads((run1 / "metrics.json").read_text(encoding="utf-8"))
    doc1["harness_metrics"]["factory_harness_context_budget_utilization"]["samples"][0]["value"] = (
        0.25
    )
    (run1 / "metrics.json").write_text(json.dumps(doc1), encoding="utf-8")
    aggregate = aggregate_run_metrics([run1, run2], kind="x")
    gauge = aggregate["harness_metrics"]["factory_harness_context_budget_utilization"]["samples"][0]
    assert gauge["value"] == 0.5

    bad = json.loads((run2 / "metrics.json").read_text(encoding="utf-8"))
    bad["harness_metrics"]["factory_harness_tool_calls_total"]["samples"][0]["name"] = (
        "free-text-run-id"
    )
    (run2 / "metrics.json").write_text(json.dumps(bad), encoding="utf-8")
    with pytest.raises(ValueError, match="unbounded sample name"):
        aggregate_run_metrics([run2], kind="x")
