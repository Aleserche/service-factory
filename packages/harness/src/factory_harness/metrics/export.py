"""Per-run metrics exports: metrics.json summary and metrics.prom snapshot."""

from __future__ import annotations

import copy
import json
import math
from pathlib import Path
from typing import Any

from factory_harness.metrics import catalog
from factory_harness.metrics.registry import HarnessMetrics
from factory_harness.redaction import Redactor
from factory_harness.version import FACTORY_VERSION


def build_metrics_document(
    *,
    run_id: str,
    mode: str,
    factory_version: str,
    status: str,
    metrics: HarnessMetrics,
    wall_clock_s: float,
    gate_results: list[dict[str, Any]] | None = None,
    manual_edits: int = 0,
    redactor: Redactor | None = None,
) -> dict[str, Any]:
    redact = redactor or Redactor()
    document: dict[str, Any] = {
        "schema_version": "1",
        "run_id": run_id,
        "mode": mode,
        "factory_version": factory_version,
        "status": status,
        "gate_results": list(gate_results or []),
        "manual_edits": manual_edits,
        "wall_clock_s": round(float(wall_clock_s), 3),
        "harness_metrics": metrics.snapshot_summary(),
    }
    return redact.redact_value(document)


def _write_text_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_name(f"{path.name}.tmp")
    tmp_path.write_text(text, encoding="utf-8")
    tmp_path.replace(path)


def write_metrics_files(
    run_dir: str | Path,
    *,
    run_id: str,
    mode: str,
    factory_version: str,
    status: str,
    metrics: HarnessMetrics,
    wall_clock_s: float,
    gate_results: list[dict[str, Any]] | None = None,
    manual_edits: int = 0,
    redactor: Redactor | None = None,
) -> tuple[Path, Path]:
    """Writes redacted metrics.json and metrics.prom under run_dir."""
    run_path = Path(run_dir)
    redact = redactor or Redactor()
    document = build_metrics_document(
        run_id=run_id,
        mode=mode,
        factory_version=factory_version,
        status=status,
        metrics=metrics,
        wall_clock_s=wall_clock_s,
        gate_results=gate_results,
        manual_edits=manual_edits,
        redactor=redact,
    )
    metrics_json_path = run_path / "metrics.json"
    metrics_prom_path = run_path / "metrics.prom"
    _write_text_atomic(
        metrics_json_path,
        json.dumps(document, indent=2, ensure_ascii=False, sort_keys=True) + "\n",
    )
    _write_text_atomic(metrics_prom_path, redact.redact_text(metrics.render_prometheus()))
    return metrics_json_path, metrics_prom_path


def _escape_label_value(value: Any) -> str:
    text = str(value)
    return text.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def _format_sample_value(value: Any) -> str:
    number = float(value)
    if math.isnan(number):
        return "NaN"
    if math.isinf(number):
        return "+Inf" if number > 0 else "-Inf"
    return repr(number)


def render_metrics_prom(summary: dict[str, Any]) -> str:
    """Renders a snapshot_summary() mapping as Prometheus text exposition."""
    lines: list[str] = []
    for family_name in sorted(summary):
        family = summary[family_name]
        family_type = family.get("type", "untyped")
        lines.append(f"# TYPE {family_name} {family_type}")
        for sample in family.get("samples", []):
            name = sample["name"]
            labels = sample.get("labels", {}) or {}
            value = sample.get("value", 0.0)
            if labels:
                rendered_labels = ",".join(
                    f'{key}="{_escape_label_value(labels[key])}"' for key in sorted(labels)
                )
                lines.append(f"{name}{{{rendered_labels}}} {_format_sample_value(value)}")
            else:
                lines.append(f"{name} {_format_sample_value(value)}")
    return "\n".join(lines) + ("\n" if lines else "")


_RUN_LEVEL_REPLACE_FAMILIES = frozenset(
    {
        f"{catalog.PREFIX}{catalog.RUNS_TOTAL}",
        f"{catalog.PREFIX}{catalog.RUN_DURATION_SECONDS}",
    }
)


def _sample_key(sample: dict[str, Any]) -> tuple[str, tuple[tuple[str, str], ...]]:
    labels = sample.get("labels", {}) or {}
    return (
        str(sample.get("name", "")),
        tuple(sorted((str(key), str(value)) for key, value in labels.items())),
    )


def _merge_family(
    existing: dict[str, Any] | None,
    incoming: dict[str, Any],
    *,
    replace: bool = False,
) -> dict[str, Any]:
    if existing is None:
        merged = copy.deepcopy(incoming)
        merged["samples"] = sorted(merged.get("samples", []), key=_sample_key)
        return merged

    family_type = existing.get("type") or incoming.get("type", "untyped")
    current_samples = copy.deepcopy(existing.get("samples", []))
    new_samples = incoming.get("samples", [])
    if replace:
        merged_samples = sorted(copy.deepcopy(new_samples), key=_sample_key)
    elif family_type == "gauge":
        by_key: dict[tuple[str, tuple[tuple[str, str], ...]], dict[str, Any]] = {
            _sample_key(sample): sample for sample in current_samples
        }
        for sample in new_samples:
            key = _sample_key(sample)
            by_key[key] = copy.deepcopy(sample)
        merged_samples = sorted(by_key.values(), key=_sample_key)
    else:
        by_key = {_sample_key(sample): sample for sample in current_samples}
        for sample in new_samples:
            key = _sample_key(sample)
            if key in by_key:
                by_key[key]["value"] = float(by_key[key].get("value", 0.0)) + float(
                    sample.get("value", 0.0)
                )
            else:
                by_key[key] = copy.deepcopy(sample)
        merged_samples = sorted(by_key.values(), key=_sample_key)
    return {"type": family_type, "samples": merged_samples}


def merge_metric_summaries(
    existing_metrics: dict[str, Any],
    incoming_metrics: dict[str, Any],
    *,
    clear_run_outcomes: bool = False,
) -> dict[str, Any]:
    """Pure merge of two harness metric family summaries with run-level replacement."""

    family_names = sorted(set(existing_metrics) | set(incoming_metrics))
    merged_metrics: dict[str, Any] = {}
    for family_name in family_names:
        incoming = incoming_metrics.get(family_name)
        existing = existing_metrics.get(family_name)
        if existing is None and incoming is None:
            continue
        if existing is None:
            assert incoming is not None
            merged_metrics[family_name] = _merge_family(None, incoming)
        elif incoming is None:
            merged_metrics[family_name] = _merge_family(existing, {"type": existing.get("type")})
        else:
            replace = family_name in _RUN_LEVEL_REPLACE_FAMILIES and bool(incoming.get("samples"))
            merged_metrics[family_name] = _merge_family(existing, incoming, replace=replace)

    if clear_run_outcomes:
        for family_name in _RUN_LEVEL_REPLACE_FAMILIES:
            existing_family = merged_metrics.get(family_name)
            family_type = "counter" if family_name.endswith("_total") else "histogram"
            if existing_family is None:
                merged_metrics[family_name] = {"type": family_type, "samples": []}
            else:
                existing_family["samples"] = []
    return merged_metrics


def merge_metrics_files(
    run_dir: str | Path,
    *,
    new_metrics: HarnessMetrics,
    status: str,
    wall_clock_s: float,
    gate_results: list[dict[str, Any]] | None = None,
    redactor: Redactor | None = None,
    run_id: str | None = None,
    mode: str | None = None,
    factory_version: str | None = None,
    clear_run_outcomes: bool = False,
    manual_edits: int | None = None,
) -> tuple[Path, Path]:
    """Merges new metric samples into an existing run metrics.json and rewrites both files."""
    run_path = Path(run_dir)
    metrics_json_path = run_path / "metrics.json"
    metrics_prom_path = run_path / "metrics.prom"
    redact = redactor or Redactor()

    document: dict[str, Any]
    if metrics_json_path.is_file():
        document = json.loads(metrics_json_path.read_text(encoding="utf-8"))
        if run_id is not None:
            document["run_id"] = run_id
        if mode is not None:
            document["mode"] = mode
        if factory_version is not None:
            document["factory_version"] = factory_version
    else:
        document = {
            "schema_version": "1",
            "run_id": run_id or run_path.name,
            "mode": mode or "scripted",
            "factory_version": factory_version or FACTORY_VERSION,
            "gate_results": [],
            "manual_edits": 0,
        }

    existing_metrics: dict[str, Any] = document.get("harness_metrics", {}) or {}
    incoming_metrics: dict[str, Any] = new_metrics.snapshot_summary()
    document["harness_metrics"] = merge_metric_summaries(
        existing_metrics,
        incoming_metrics,
        clear_run_outcomes=clear_run_outcomes,
    )
    document["status"] = status
    document["wall_clock_s"] = round(float(wall_clock_s), 3)
    if gate_results is not None:
        document["gate_results"] = list(gate_results)
    else:
        document.setdefault("gate_results", [])
    if manual_edits is not None:
        document["manual_edits"] = int(manual_edits)
    else:
        document.setdefault("manual_edits", 0)
    document.setdefault("schema_version", "1")
    document = redact.redact_value(document)

    _write_text_atomic(
        metrics_json_path,
        json.dumps(document, indent=2, ensure_ascii=False, sort_keys=True) + "\n",
    )
    prom_text = redact.redact_text(render_metrics_prom(document["harness_metrics"]))
    _write_text_atomic(metrics_prom_path, prom_text)
    return metrics_json_path, metrics_prom_path
