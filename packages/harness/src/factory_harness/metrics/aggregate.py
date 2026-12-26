"""Cross-run harness metrics and trace aggregation for fault suites and consecutive runs."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from factory_harness.metrics import catalog
from factory_harness.metrics.export import render_metrics_prom
from factory_harness.redaction import Redactor

_LABEL_VALUES: dict[str, set[str]] = {
    "stage": set(catalog.STAGE_LABEL_VALUES),
    "outcome": (
        set(catalog.FLOW_OUTCOME_LABEL_VALUES)
        | set(catalog.RUN_OUTCOME_LABEL_VALUES)
        | set(catalog.MODEL_CALL_OUTCOME_LABEL_VALUES)
        | set(catalog.TOOL_OUTCOME_LABEL_VALUES)
    ),
    "adapter": set(catalog.ADAPTER_LABEL_VALUES),
    "direction": set(catalog.TOKEN_DIRECTION_LABEL_VALUES),
    "kind": set(catalog.CONTEXT_KIND_LABEL_VALUES),
    "limit": set(catalog.LIMIT_LABEL_VALUES),
    "status": set(catalog.MODEL_ERROR_STATUS_LABEL_VALUES),
    "mode": set(catalog.MODE_LABEL_VALUES),
    "decision": set(catalog.DECISION_LABEL_VALUES),
    "tool": set(catalog.TOOL_LABEL_VALUES),
    "fault": set(catalog.FAULT_LABEL_VALUES),
}


def _validate_sample_labels(family_name: str, labels: dict[str, Any]) -> None:
    spec = catalog.METRIC_FAMILIES.get(family_name)
    if spec is None:
        raise ValueError(f"unknown metric family in aggregation input: {family_name}")
    allowed_keys = set(spec.labels) | ({"le"} if spec.kind == "histogram" else set())
    for key, raw_value in labels.items():
        if key not in allowed_keys:
            raise ValueError(f"unbounded label {key!r} on {family_name}")
        value = str(raw_value)
        if key == "le":
            if value != "+Inf":
                try:
                    float(value)
                except ValueError as exc:
                    raise ValueError(f"invalid histogram bucket label on {family_name}") from exc
        elif value not in _LABEL_VALUES.get(key, set()):
            raise ValueError(f"unbounded label value {key}={value!r} on {family_name}")


_TRACE_EVENT_VALUES = frozenset(
    {
        "stage_started",
        "model_request",
        "model_response",
        "tool_call",
        "tool_result",
        "gate_result",
        "approval",
        "transition",
        "limit",
        "resume",
        "fault",
    }
)
_TRACE_STATUS_VALUES = frozenset(
    {
        "pending",
        "running",
        "ok",
        "pass",
        "fail",
        "error",
        "rejected",
        "limit_exceeded",
        "duplicate",
        "reconciled",
        "completed",
        "failed",
        "approved_pending_builder",
        "rejected_by_human",
        "rejected_spec",
        "plan_failed",
        *catalog.FAULTS,
    }
)
_TRACE_ERROR_CODE_VALUES = frozenset(
    {
        "model_unavailable",
        "model_output_invalid",
        "plan_coverage_invalid",
        "semantic_review_invalid",
        "adapter_error",
        "tool_not_allowed",
        "tool_input_invalid",
        "tool_execution_error",
        "path_confinement",
        "protected_file_violation",
        "injected_tool_failure",
        "limit_exceeded",
        "gate_failed",
        "repeated_verifier_failure",
        "target_unavailable",
        "approval_digest_mismatch",
        "resume_state_invalid",
        "model_response_cache_mismatch",
    }
)


def _bounded_trace_value(value: Any, allowed: frozenset[str]) -> str:
    return value if isinstance(value, str) and value in allowed else "other"


def _allowed_sample_names(family_name: str, kind: str) -> set[str]:
    if kind == "histogram":
        return {
            f"{family_name}_bucket",
            f"{family_name}_sum",
            f"{family_name}_count",
        }
    return {family_name}


def _aggregate_families(
    run_documents: list[dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    aggregated: dict[str, dict[str, dict[str, Any]]] = {}
    for document in run_documents:
        families = document.get("harness_metrics")
        if not isinstance(families, dict):
            raise ValueError("metrics.json missing harness_metrics mapping")
        for family_name, family in families.items():
            if not isinstance(family_name, str) or family_name not in catalog.METRIC_FAMILIES:
                raise ValueError(f"unknown metric family in aggregation input: {family_name}")
            if not isinstance(family, dict):
                raise ValueError(f"invalid metric family {family_name}")
            kind = catalog.METRIC_FAMILIES[family_name].kind
            samples = family.get("samples") or []
            if not isinstance(samples, list):
                raise ValueError(f"invalid metric samples for {family_name}")
            bucket = aggregated.setdefault(family_name, {})
            for sample in samples:
                if not isinstance(sample, dict):
                    raise ValueError(f"invalid metric sample in {family_name}")
                name = str(sample.get("name") or "")
                labels = sample.get("labels") or {}
                if not name or not isinstance(labels, dict):
                    raise ValueError(f"invalid metric sample in {family_name}")
                if name not in _allowed_sample_names(family_name, kind):
                    raise ValueError(f"unbounded sample name {name!r} on {family_name}")
                _validate_sample_labels(family_name, labels)
                key = json.dumps(
                    {"name": name, "labels": {k: str(v) for k, v in sorted(labels.items())}},
                    sort_keys=True,
                    separators=(",", ":"),
                )
                value = float(sample.get("value") or 0.0)
                if key not in bucket:
                    bucket[key] = {
                        "name": name,
                        "labels": {str(k): str(v) for k, v in sorted(labels.items())},
                        "value": value,
                    }
                elif kind == "gauge":
                    bucket[key]["value"] = max(bucket[key]["value"], value)
                else:
                    bucket[key]["value"] += value
    result: dict[str, dict[str, Any]] = {}
    for family_name in sorted(aggregated):
        samples = list(aggregated[family_name].values())
        samples.sort(key=lambda item: (item["name"], sorted(item["labels"].items())))
        result[family_name] = {
            "type": catalog.METRIC_FAMILIES[family_name].kind,
            "samples": samples,
        }
    return result


def _aggregate_traces(run_dirs: list[Path]) -> dict[str, Any]:
    by_event: Counter[str] = Counter()
    by_stage: Counter[str] = Counter()
    by_status: Counter[str] = Counter()
    by_tool: Counter[str] = Counter()
    errors: Counter[str] = Counter()
    total = 0
    for run_dir in run_dirs:
        trace_path = run_dir / "trace.jsonl"
        if not trace_path.is_file():
            raise ValueError(f"missing trace.jsonl for aggregation: {run_dir.name}")
        for line in trace_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"invalid trace JSONL in {run_dir.name}") from exc
            if not isinstance(record, dict):
                raise ValueError(f"invalid trace record in {run_dir.name}")
            total += 1
            by_event[_bounded_trace_value(record.get("event"), _TRACE_EVENT_VALUES)] += 1
            by_stage[
                _bounded_trace_value(record.get("stage"), frozenset(catalog.STAGE_LABEL_VALUES))
            ] += 1
            by_status[_bounded_trace_value(record.get("status"), _TRACE_STATUS_VALUES)] += 1
            by_tool[
                _bounded_trace_value(record.get("tool"), frozenset(catalog.TOOL_LABEL_VALUES))
            ] += 1
            if record.get("error_code") is not None:
                errors[
                    _bounded_trace_value(record.get("error_code"), _TRACE_ERROR_CODE_VALUES)
                ] += 1
    return {
        "total_events": total,
        "by_event": dict(sorted(by_event.items())),
        "by_stage": dict(sorted(by_stage.items())),
        "by_status": dict(sorted(by_status.items())),
        "by_tool": dict(sorted(by_tool.items())),
        "by_error_code": dict(sorted(errors.items())),
    }


def aggregate_run_metrics(
    run_dirs: Sequence[str | Path],
    *,
    kind: str,
    redactor: Redactor | None = None,
) -> dict[str, Any]:
    """Aggregates per-run metrics.json and trace.jsonl without run identifiers or run_id labels."""
    paths = [Path(item) for item in run_dirs]
    if not paths:
        raise ValueError("at least one run directory is required for aggregation")
    documents: list[dict[str, Any]] = []
    runs: list[dict[str, Any]] = []
    for run_dir in paths:
        metrics_path = run_dir / "metrics.json"
        if not metrics_path.is_file():
            raise ValueError(f"missing metrics.json for aggregation: {run_dir.name}")
        try:
            document = json.loads(metrics_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError(f"invalid metrics.json for aggregation: {run_dir.name}") from exc
        if not isinstance(document, dict):
            raise ValueError(f"invalid metrics.json for aggregation: {run_dir.name}")
        documents.append(document)
        gates: dict[str, str] = {}
        for gate in document.get("gate_results") or []:
            if isinstance(gate, dict) and isinstance(gate.get("gate_id"), str):
                gates[str(gate["gate_id"])] = str(gate.get("status") or "")
        trace_events = 0
        trace_path = run_dir / "trace.jsonl"
        if trace_path.is_file():
            trace_events = sum(
                1 for line in trace_path.read_text(encoding="utf-8").splitlines() if line.strip()
            )
        runs.append(
            {
                "status": document.get("status"),
                "wall_clock_s": document.get("wall_clock_s"),
                "manual_edits": document.get("manual_edits"),
                "gates": gates,
                "trace_events": trace_events,
            }
        )
    aggregate: dict[str, Any] = {
        "schema_version": "1",
        "kind": kind,
        "run_count": len(paths),
        "runs": runs,
        "harness_metrics": _aggregate_families(documents),
        "trace_summary": _aggregate_traces(paths),
    }
    return (redactor or Redactor()).redact_value(aggregate)


def _write_text_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f"{path.name}.tmp")
    tmp_path.write_text(text, encoding="utf-8")
    tmp_path.replace(path)


def write_aggregate_files(
    output_dir: str | Path,
    run_dirs: Sequence[str | Path],
    *,
    kind: str,
    redactor: Redactor | None = None,
) -> tuple[Path, Path, Path]:
    """Writes redacted aggregate.json, aggregate.prom and trace_summary.json files."""
    redact = redactor or Redactor()
    aggregate = aggregate_run_metrics(run_dirs, kind=kind, redactor=redact)
    out = Path(output_dir)
    aggregate_json = out / "aggregate.json"
    aggregate_prom = out / "aggregate.prom"
    trace_summary = out / "trace_summary.json"
    _write_text_atomic(
        aggregate_json,
        json.dumps(aggregate, indent=2, ensure_ascii=False, sort_keys=True) + "\n",
    )
    _write_text_atomic(
        aggregate_prom,
        redact.redact_text(render_metrics_prom(aggregate["harness_metrics"])),
    )
    _write_text_atomic(
        trace_summary,
        json.dumps(aggregate["trace_summary"], indent=2, ensure_ascii=False, sort_keys=True) + "\n",
    )
    return aggregate_json, aggregate_prom, trace_summary


__all__ = ["aggregate_run_metrics", "write_aggregate_files"]
