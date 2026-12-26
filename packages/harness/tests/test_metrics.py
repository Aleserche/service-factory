from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from factory_harness import FACTORY_VERSION
from factory_harness.metrics import catalog
from factory_harness.metrics.export import (
    build_metrics_document,
    merge_metrics_files,
    render_metrics_prom,
    write_metrics_files,
)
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


def _parsed_families(prom_text: str) -> dict[str, dict[str, Any]]:
    families: dict[str, dict[str, Any]] = {}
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


def _sample_value(families: dict[str, dict[str, Any]], family_name: str, **labels: str) -> float:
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
        "decision",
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
        "decision": set(catalog.DECISION_LABEL_VALUES),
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


def test_human_gate_metric_families_and_recorders() -> None:
    assert catalog.HUMAN_GATE_PAUSE_DURATION_SECONDS == "human_gate_pause_duration_seconds"
    assert catalog.HUMAN_GATE_DECISIONS_TOTAL == "human_gate_decisions_total"
    assert catalog.DECISION_LABEL_VALUES == ("yes", "no", "other")
    pause_family = f"{catalog.PREFIX}{catalog.HUMAN_GATE_PAUSE_DURATION_SECONDS}"
    decisions_family = f"{catalog.PREFIX}{catalog.HUMAN_GATE_DECISIONS_TOTAL}"
    assert pause_family in catalog.METRIC_FAMILIES
    assert decisions_family in catalog.METRIC_FAMILIES
    assert pause_family in catalog.REQUIRED_BASELINE_FAMILIES
    assert decisions_family in catalog.REQUIRED_BASELINE_FAMILIES
    assert pause_family in catalog.applicable_families("human_gate")
    assert decisions_family in catalog.applicable_families("human_gate")
    assert catalog.METRIC_FAMILIES[pause_family].kind == "gauge"
    assert catalog.METRIC_FAMILIES[pause_family].labels == ()
    assert catalog.METRIC_FAMILIES[decisions_family].kind == "counter"
    assert catalog.METRIC_FAMILIES[decisions_family].labels == ("decision",)

    metrics = HarnessMetrics()
    initial = metrics.snapshot_summary()
    pause_samples = initial[pause_family]["samples"]
    assert pause_samples == [{"name": pause_family, "labels": {}, "value": 0.0}]
    decision_samples = initial[decisions_family]["samples"]
    assert {(sample["labels"]["decision"], sample["value"]) for sample in decision_samples} == {
        ("yes", 0.0),
        ("no", 0.0),
    }

    metrics.ensure_stage("human_gate", model_stage=False)
    assert metrics.snapshot_summary()[pause_family]["samples"][0]["value"] == 0.0
    metrics.set_human_gate_pause_duration(4.5)
    metrics.set_human_gate_pause_duration(-1.0)
    assert metrics.snapshot_summary()[pause_family]["samples"][0]["value"] == 0.0
    metrics.set_human_gate_pause_duration(7.25)
    metrics.record_human_gate_decision("yes")
    metrics.record_human_gate_decision("no")
    metrics.record_human_gate_decision("unbounded-value")
    metrics.record_human_gate_decision("yes")

    summary = metrics.snapshot_summary()
    assert summary[pause_family]["samples"][0]["value"] == 7.25
    decisions = {
        sample["labels"]["decision"]: sample["value"]
        for sample in summary[decisions_family]["samples"]
    }
    assert decisions == {"yes": 2.0, "no": 1.0, "other": 1.0}
    parsed = _parsed_families(metrics.render_prometheus())
    assert _sample_value(parsed, decisions_family, decision="yes") == 2.0
    assert _sample_value(parsed, decisions_family, decision="other") == 1.0
    assert _sample_value(parsed, pause_family) == 7.25


def test_render_metrics_prom_round_trips_summary_and_escapes_labels() -> None:
    metrics = HarnessMetrics()
    _record_scripted_spec_gate_run(metrics)
    metrics.ensure_stage("human_gate", model_stage=False)
    metrics.set_human_gate_pause_duration(3.5)
    metrics.record_human_gate_decision("yes")
    summary = metrics.snapshot_summary()
    prom_text = render_metrics_prom(summary)
    assert "# TYPE factory_harness_human_gate_pause_duration_seconds gauge" in prom_text
    assert "# TYPE factory_harness_stage_duration_seconds histogram" in prom_text
    parsed = _parsed_families(prom_text)
    assert set(parsed) == set(summary)
    for family_name, family in summary.items():
        assert parsed[family_name]["type"] == family["type"]
        assert len(parsed[family_name]["samples"]) == len(family["samples"])
        for expected, actual in zip(
            sorted(
                family["samples"], key=lambda item: (item["name"], sorted(item["labels"].items()))
            ),
            sorted(
                parsed[family_name]["samples"],
                key=lambda item: (item["name"], sorted(item["labels"].items())),
            ),
            strict=True,
        ):
            assert actual["name"] == expected["name"]
            assert actual["labels"] == expected["labels"]
            assert float(actual["value"]) == float(expected["value"])

    escaped = render_metrics_prom(
        {
            "escaped_metric": {
                "type": "gauge",
                "samples": [
                    {
                        "name": "escaped_metric",
                        "labels": {"label": 'quote"slash\\newline\nend'},
                        "value": 1.0,
                    }
                ],
            }
        }
    )
    parsed_escaped = list(text_string_to_metric_families(escaped))
    assert len(parsed_escaped) == 1
    assert dict(parsed_escaped[0].samples[0].labels) == {"label": 'quote"slash\\newline\nend'}


def test_merge_metrics_files_accumulates_and_redacts(tmp_path: Path) -> None:
    run_dir = tmp_path / "runs" / RUN_ID
    redactor = Redactor(secret_values=["merge-secret-value"])
    base = HarnessMetrics()
    base.record_stage_started("spec_gate")
    base.set_context_tokens("spec_gate", selected=512, available=4096)
    base.record_model_call(
        "spec_gate",
        adapter="scripted",
        outcome="success",
        duration_s=0.05,
        tokens_in=10,
        tokens_out=2,
    )
    base.record_checkpoint("spec_gate")
    base.record_stage_run("spec_gate", outcome="pass", duration_s=0.2)
    base.set_human_gate_pause_duration(2.0)
    base.record_run("scripted", outcome="completed", duration_s=0.5)
    write_metrics_files(
        run_dir,
        run_id=RUN_ID,
        mode="scripted",
        factory_version=FACTORY_VERSION,
        status="paused_for_approval",
        metrics=base,
        wall_clock_s=5.0,
        gate_results=[
            {
                "stage": "spec_gate",
                "status": "pass",
                "note": "merge-secret-value from 10.0.0.1",
            }
        ],
        redactor=redactor,
    )

    new_metrics = HarnessMetrics()
    new_metrics.ensure_stage("human_gate", model_stage=False)
    new_metrics.set_human_gate_pause_duration(12.5)
    new_metrics.record_human_gate_decision("no")
    new_metrics.record_checkpoint("human_gate")
    new_metrics.record_stage_run("human_gate", outcome="pass", duration_s=1.0)
    new_metrics.record_run("scripted", outcome="rejected_by_human", duration_s=12.5)
    new_metrics.set_context_tokens("spec_gate", selected=999)
    json_path, prom_path = merge_metrics_files(
        run_dir,
        new_metrics=new_metrics,
        status="rejected_by_human",
        wall_clock_s=5.0,
        gate_results=[
            {
                "stage": "human_gate",
                "status": "no",
                "note": "merge-secret-value at 10.0.0.2 api.internal",
            }
        ],
        redactor=redactor,
    )
    assert json_path == run_dir / "metrics.json"
    assert prom_path == run_dir / "metrics.prom"
    json_text = json_path.read_text(encoding="utf-8")
    prom_text = prom_path.read_text(encoding="utf-8")
    for forbidden in ("merge-secret-value", "10.0.0.1", "10.0.0.2", "api.internal"):
        assert forbidden not in json_text
        assert forbidden not in prom_text
    assert REDACTED in json_text
    assert scan_sensitive_text(json_text) == []
    assert scan_sensitive_text(prom_text) == []

    document = json.loads(json_text)
    assert document["run_id"] == RUN_ID
    assert document["mode"] == "scripted"
    assert document["factory_version"] == FACTORY_VERSION
    assert document["status"] == "rejected_by_human"
    assert document["wall_clock_s"] == 5.0
    assert document["manual_edits"] == 0
    assert len(document["gate_results"]) == 1
    assert document["gate_results"][0]["stage"] == "human_gate"

    families = document["harness_metrics"]
    assert set(families) == set(catalog.METRIC_FAMILIES)

    def sample(family: str, **labels: str) -> float:
        for item in families[family]["samples"]:
            if item["labels"] == labels:
                return float(item["value"])
        raise AssertionError(f"sample not found: {family} {labels}")

    assert sample("factory_harness_stage_runs_total", stage="spec_gate", outcome="pass") == 1.0
    assert sample("factory_harness_stage_runs_total", stage="human_gate", outcome="pass") == 1.0
    assert sample("factory_harness_checkpoints_total", stage="spec_gate") == 1.0
    assert sample("factory_harness_checkpoints_total", stage="human_gate") == 1.0
    assert (
        sample(
            "factory_harness_model_calls_total",
            stage="spec_gate",
            adapter="scripted",
            outcome="success",
        )
        == 1.0
    )
    assert sample("factory_harness_human_gate_decisions_total", decision="no") == 1.0
    assert sample("factory_harness_human_gate_decisions_total", decision="yes") == 0.0
    assert sample("factory_harness_human_gate_pause_duration_seconds") == 12.5
    assert sample("factory_harness_context_tokens", stage="spec_gate", kind="selected") == 999.0
    assert sample("factory_harness_context_tokens", stage="spec_gate", kind="available") == 4096.0
    runs_samples = families["factory_harness_runs_total"]["samples"]
    assert runs_samples == [
        {
            "name": "factory_harness_runs_total",
            "labels": {"mode": "scripted", "outcome": "rejected_by_human"},
            "value": 1.0,
        }
    ]
    run_duration = families["factory_harness_run_duration_seconds"]["samples"]
    assert any(
        item["name"] == "factory_harness_run_duration_seconds_count"
        and item["labels"] == {"mode": "scripted"}
        and item["value"] == 1.0
        for item in run_duration
    )
    assert any(
        item["name"] == "factory_harness_run_duration_seconds_sum"
        and item["labels"] == {"mode": "scripted"}
        and item["value"] == 12.5
        for item in run_duration
    )
    assert "# TYPE factory_harness_stage_runs_total counter" in prom_text
    assert "# TYPE factory_harness_stage_duration_seconds histogram" in prom_text
    assert "# TYPE factory_harness_human_gate_pause_duration_seconds gauge" in prom_text
    parsed = _parsed_families(prom_text)
    assert (
        _sample_value(
            parsed,
            "factory_harness_human_gate_decisions_total",
            decision="no",
        )
        == 1.0
    )
    assert _sample_value(parsed, "factory_harness_human_gate_pause_duration_seconds") == 12.5

    # Gate results are preserved when not supplied.
    follow_up = HarnessMetrics()
    follow_up.record_human_gate_decision("yes")
    merge_metrics_files(
        run_dir,
        new_metrics=follow_up,
        status="approved_pending_builder",
        wall_clock_s=6.0,
        redactor=redactor,
    )
    preserved = json.loads(json_path.read_text(encoding="utf-8"))
    assert preserved["gate_results"] == document["gate_results"]
    assert preserved["status"] == "approved_pending_builder"
    assert preserved["wall_clock_s"] == 6.0


def test_merge_metrics_files_replaces_run_level_families_and_keeps_others_additive(
    tmp_path: Path,
) -> None:
    run_dir = tmp_path / "runs" / RUN_ID
    initial = HarnessMetrics()
    initial.record_stage_started("spec_gate")
    initial.record_checkpoint("spec_gate")
    initial.record_stage_run("spec_gate", outcome="pass", duration_s=0.2)
    initial.record_human_gate_decision("yes")
    initial.record_run("scripted", outcome="completed", duration_s=5.0)
    write_metrics_files(
        run_dir,
        run_id=RUN_ID,
        mode="scripted",
        factory_version=FACTORY_VERSION,
        status="completed",
        metrics=initial,
        wall_clock_s=5.0,
    )

    second = HarnessMetrics()
    second.record_stage_started("spec_gate")
    second.record_checkpoint("spec_gate")
    second.record_stage_run("spec_gate", outcome="pass", duration_s=0.3)
    second.record_human_gate_decision("no")
    second.record_run("scripted", outcome="rejected_by_human", duration_s=7.0)
    merge_metrics_files(
        run_dir,
        new_metrics=second,
        status="rejected_by_human",
        wall_clock_s=7.0,
    )

    document = json.loads((run_dir / "metrics.json").read_text(encoding="utf-8"))
    families = document["harness_metrics"]

    def sample(family: str, **labels: str) -> float:
        for item in families[family]["samples"]:
            if item["labels"] == labels:
                return float(item["value"])
        raise AssertionError(f"sample not found: {family} {labels}")

    # Run-level families reflect only the latest terminal snapshot.
    assert families["factory_harness_runs_total"]["samples"] == [
        {
            "name": "factory_harness_runs_total",
            "labels": {"mode": "scripted", "outcome": "rejected_by_human"},
            "value": 1.0,
        }
    ]
    duration_samples = families["factory_harness_run_duration_seconds"]["samples"]
    assert any(
        item["name"] == "factory_harness_run_duration_seconds_count"
        and item["labels"] == {"mode": "scripted"}
        and item["value"] == 1.0
        for item in duration_samples
    )
    assert any(
        item["name"] == "factory_harness_run_duration_seconds_sum"
        and item["labels"] == {"mode": "scripted"}
        and item["value"] == 7.0
        for item in duration_samples
    )
    # Other counters and histograms remain additive.
    assert sample("factory_harness_stage_runs_total", stage="spec_gate", outcome="pass") == 2.0
    assert sample("factory_harness_checkpoints_total", stage="spec_gate") == 2.0
    assert sample("factory_harness_human_gate_decisions_total", decision="yes") == 1.0
    assert sample("factory_harness_human_gate_decisions_total", decision="no") == 1.0

    third = HarnessMetrics()
    third.record_run("scripted", outcome="approved_pending_builder", duration_s=2.0)
    merge_metrics_files(
        run_dir,
        new_metrics=third,
        status="approved_pending_builder",
        wall_clock_s=2.0,
    )
    third_doc = json.loads((run_dir / "metrics.json").read_text(encoding="utf-8"))
    third_families = third_doc["harness_metrics"]
    assert third_families["factory_harness_runs_total"]["samples"] == [
        {
            "name": "factory_harness_runs_total",
            "labels": {"mode": "scripted", "outcome": "approved_pending_builder"},
            "value": 1.0,
        }
    ]
    third_duration = third_families["factory_harness_run_duration_seconds"]["samples"]
    assert any(
        item["name"] == "factory_harness_run_duration_seconds_count"
        and item["labels"] == {"mode": "scripted"}
        and item["value"] == 1.0
        for item in third_duration
    )
    assert any(
        item["name"] == "factory_harness_run_duration_seconds_sum"
        and item["labels"] == {"mode": "scripted"}
        and item["value"] == 2.0
        for item in third_duration
    )


def test_merge_metrics_files_creates_document_with_fallbacks(tmp_path: Path) -> None:
    run_dir = tmp_path / "runs" / "20261226T000000Z-fresh-abcdef"
    metrics = HarnessMetrics()
    metrics.record_human_gate_decision("yes")
    json_path, prom_path = merge_metrics_files(
        run_dir,
        new_metrics=metrics,
        status="approved_pending_builder",
        wall_clock_s=1.23456,
        run_id="20261226T000000Z-fresh-abcdef",
        mode="live",
        factory_version="9.9.9",
    )
    assert json_path.is_file()
    assert prom_path.is_file()
    document = json.loads(json_path.read_text(encoding="utf-8"))
    assert document["schema_version"] == "1"
    assert document["run_id"] == "20261226T000000Z-fresh-abcdef"
    assert document["mode"] == "live"
    assert document["factory_version"] == "9.9.9"
    assert document["status"] == "approved_pending_builder"
    assert document["gate_results"] == []
    assert document["manual_edits"] == 0
    assert document["wall_clock_s"] == 1.235
    parsed = _parsed_families(prom_path.read_text(encoding="utf-8"))
    assert (
        _sample_value(
            parsed,
            "factory_harness_human_gate_decisions_total",
            decision="yes",
        )
        == 1.0
    )
