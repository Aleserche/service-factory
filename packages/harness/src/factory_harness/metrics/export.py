"""Per-run metrics exports: metrics.json summary and metrics.prom snapshot."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from factory_harness.metrics.registry import HarnessMetrics
from factory_harness.redaction import Redactor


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
