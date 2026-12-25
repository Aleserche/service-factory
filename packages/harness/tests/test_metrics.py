from __future__ import annotations

import json
from pathlib import Path

from factory_harness import FACTORY_VERSION
from factory_harness.metrics import catalog
from factory_harness.metrics.export import build_metrics_document, write_metrics_files
from factory_harness.metrics.registry import HarnessMetrics
from factory_harness.redaction import REDACTED, Redactor, scan_sensitive_text
from prometheus_client.parser import text_string_to_metric_families

REPO_ROOT = Path(__file__).resolve().parents[3]
RUN_ID = "20261225T120000Z-example-a1b2c3"


def _record_scripted_spec_gate_run(metrics: HarnessMetrics) -> None:
    metrics.record_stage_started("spec_gate")
    metrics.set_context_tokens("spec_gate", selected=512, available=4096)
    metrics.record_model_call(
        "spec_gate",
        adapter="scripted",
        outcome="success",
        duration_s=0.05,
        tokens_in=10,
        tokens_out=2,
    )
    metrics.record_checkpoint("spec_gate")
    metrics.record_stage_run("spec_gate", outcome="pass", duration_s=0.1)
    metrics.record_run("scripted", outcome="completed", duration_s=0.15)


def _parsed_families(prom_text: str) -> dict[str, dict[str, object]]:
    families: dict[str, dict[str, object]] = {}
    for family in text_string_to_metric_families(prom_text):
        name = f"{family.name}_total" if family.type == "counter" else family.name
        samples = [
            {
                "name": sample.name,
                "labels": dict(sample.labels),
                "value": sample.value,
            }
            for sample in family.samples
        ]
        families[name] = {"type": family.type, "samples": samples}
    return families


def _sample_value(families: dict[str, dict[str, object]], family_name: str, **labels: str) -> float:
    samples = families[family_name]["samples"]
    assert isinstance(samples, list)
    for sample in samples:
        if sample["labels"] == labels:
            return float(sample["value"])
    raise AssertionError(f"sample not found: {family_name} {labels}")


def test_required_spec_gate_families_present_after_scripted_run() -> None:
    metrics = HarnessMetrics()
    _record_scripted_spec_gate_run(metrics)
    prom_text = metrics.render_prometheus()
    families = _parsed_families(prom_text)

    required = set(catalog.REQUIRED_BASELINE_FAMILIES)
    required.update(catalog.applicable_families("spec_gate"))
    assert required <= set(families)

    assert (
        _sample_value(
            families,
            "factory_harness_stage_runs_total",
            stage="spec_gate",
            outcome="pass",
        )
        == 1.0
    )
    assert (
        _sample_value(
            families,
            "factory_harness_model_calls_total",
            stage="spec_gate",
            adapter="scripted",
            outcome="success",
        )
        == 1.0
    )
    assert (
        _sample_value(
            families,
            "factory_harness_model_tokens_total",
            stage="spec_gate",
            direction="input",
        )
        == 10.0
    )
    assert (
        _sample_value(
            families,
            "factory_harness_model_tokens_total",
            stage="spec_gate",
            direction="output",
        )
        == 2.0
    )
    assert _sample_value(families, "factory_harness_checkpoints_total", stage="spec_gate") == 1.0
    assert (
        _sample_value(
            families,
            "factory_harness_context_tokens",
            stage="spec_gate",
            kind="selected",
        )
        == 512.0
    )
    assert (
        _sample_value(
            families,
            "factory_harness_context_tokens",
            stage="spec_gate",
            kind="available",
        )
        == 4096.0
    )
    assert (
        _sample_value(families, "factory_harness_model_schema_retries_total", stage="spec_gate")
        == 0.0
    )
    assert (
        _sample_value(families, "factory_harness_context_compactions_total", stage="spec_gate")
        == 0.0
    )
    for code in catalog.MODEL_ERROR_STATUS_LABEL_VALUES:
        assert (
            _sample_value(
                families,
                "factory_harness_model_errors_total",
                stage="spec_gate",
                status=code,
            )
            == 0.0
        )
    for limit_name in catalog.LIMIT_LABEL_VALUES:
        assert _sample_value(families, "factory_harness_limit_hits_total", limit=limit_name) == 0.0
    assert (
        _sample_value(
            families,
            "factory_harness_runs_total",
            mode="scripted",
            outcome="completed",
        )
        == 1.0
    )
    assert any(
        sample["name"] == "factory_harness_run_duration_seconds_count"
        and sample["labels"] == {"mode": "scripted"}
        and sample["value"] == 1.0
        for sample in families["factory_harness_run_duration_seconds"]["samples"]
    )


def test_metrics_prom_labels_are_bounded() -> None:
    metrics = HarnessMetrics()
    _record_scripted_spec_gate_run(metrics)
    metrics.record_limit_hit("tokens")
    metrics.record_model_error("spec_gate", "model_unavailable")
    prom_text = metrics.render_prometheus()
    families = _parsed_families(prom_text)

    allowed_label_names = {
        "stage",
        "outcome",
        "adapter",
        "direction",
        "kind",
        "limit",
        "status",
        "mode",
        "le",
    }
    allowed_values: dict[str, set[str]] = {
        "stage": set(catalog.STAGE_LABEL_VALUES),
        "outcome": set(catalog.FLOW_OUTCOME_LABEL_VALUES)
        | set(catalog.RUN_OUTCOME_LABEL_VALUES)
        | set(catalog.MODEL_CALL_OUTCOME_LABEL_VALUES),
        "adapter": set(catalog.ADAPTER_LABEL_VALUES),
        "direction": set(catalog.TOKEN_DIRECTION_LABEL_VALUES),
        "kind": set(catalog.CONTEXT_KIND_LABEL_VALUES),
        "limit": set(catalog.LIMIT_LABEL_VALUES),
        "status": set(catalog.MODEL_ERROR_STATUS_LABEL_VALUES),
        "mode": set(catalog.MODE_LABEL_VALUES),
    }
    for family in families.values():
        for sample in family["samples"]:
            labels = sample["labels"]
            assert set(labels) <= allowed_label_names
            assert "run_id" not in labels
            assert "service" not in labels
            for key, value in labels.items():
                if key == "le":
                    float(value.replace("+Inf", "inf"))
                else:
                    assert value in allowed_values[key], f"unbounded {key}={value}"
                assert value != RUN_ID
                assert value != "example-service"


def test_metrics_json_document_and_files(tmp_path: Path) -> None:
    run_dir = tmp_path / "runs" / RUN_ID
    metrics = HarnessMetrics()
    _record_scripted_spec_gate_run(metrics)
    redactor = Redactor(secret_values=["very-secret-value"])
    gate_results = [
        {
            "gate_id": "G1",
            "name": "spec_validated",
            "status": "pass",
            "message": "leaked very-secret-value at 10.0.0.9 on api.internal",
        }
    ]
    json_path, prom_path = write_metrics_files(
        run_dir,
        run_id=RUN_ID,
        mode="scripted",
        factory_version=FACTORY_VERSION,
        status="completed",
        metrics=metrics,
        wall_clock_s=0.15,
        gate_results=gate_results,
        manual_edits=0,
        redactor=redactor,
    )
    assert json_path == run_dir / "metrics.json"
    assert prom_path == run_dir / "metrics.prom"
    assert json_path.is_file()
    assert prom_path.is_file()

    json_text = json_path.read_text(encoding="utf-8")
    assert "very-secret-value" not in json_text
    assert "10.0.0.9" not in json_text
    assert "api.internal" not in json_text
    assert REDACTED in json_text
    assert scan_sensitive_text(json_text) == []
    document = json.loads(json_text)
    assert set(document) == {
        "schema_version",
        "run_id",
        "mode",
        "factory_version",
        "status",
        "gate_results",
        "manual_edits",
        "wall_clock_s",
        "harness_metrics",
    }
    assert document["schema_version"] == "1"
    assert document["run_id"] == RUN_ID
    assert document["mode"] == "scripted"
    assert document["factory_version"] == FACTORY_VERSION
    assert document["status"] == "completed"
    assert document["manual_edits"] == 0
    assert document["wall_clock_s"] == 0.15
    assert len(document["gate_results"]) == 1
    assert set(document["harness_metrics"]) == set(catalog.METRIC_FAMILIES)

    prom_text = prom_path.read_text(encoding="utf-8")
    parsed = _parsed_families(prom_text)
    assert set(catalog.REQUIRED_BASELINE_FAMILIES) <= set(parsed)
    assert scan_sensitive_text(prom_text) == []
    assert "run_id" not in prom_text
    assert "example-service" not in prom_text
    assert "very-secret-value" not in prom_text


def test_build_metrics_document_validates_against_schema_shape() -> None:
    metrics = HarnessMetrics()
    _record_scripted_spec_gate_run(metrics)
    document = build_metrics_document(
        run_id=RUN_ID,
        mode="scripted",
        factory_version=FACTORY_VERSION,
        status="completed",
        metrics=metrics,
        wall_clock_s=0.1,
    )
    schema = json.loads(
        (REPO_ROOT / "contracts" / "harness-metrics.schema.json").read_text(encoding="utf-8")
    )
    assert set(schema["required"]) == set(document)
    assert schema["additionalProperties"] is False
    assert document["mode"] in schema["properties"]["mode"]["enum"]
    assert document["status"] in schema["properties"]["status"]["enum"]
    for family in document["harness_metrics"].values():
        assert set(family) == {"type", "samples"}
        assert (
            family["type"]
            in schema["properties"]["harness_metrics"]["additionalProperties"]["properties"][
                "type"
            ]["enum"]
        )
        assert family["samples"]
        for sample in family["samples"]:
            assert set(sample) == {"name", "labels", "value"}
            assert isinstance(sample["name"], str)
            assert isinstance(sample["labels"], dict)
            assert isinstance(sample["value"], (int, float))
