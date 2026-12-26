from __future__ import annotations

import copy
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from build_helpers import (
    PINGPONG_DIR,
    REPO_ROOT,
    StaticReleaseTarget,
    approve,
    bounded_prom_check,
    clean_factory_env,
    connect,
    execute_sql,
    resume,
    rows,
    start_paused_run,
)
from factory_harness.metrics import aggregate_run_metrics, catalog
from factory_harness.redaction import scan_sensitive_text
from prometheus_client.parser import text_string_to_metric_families
from service_factory.pipeline import resume as resume_module

_ALLOWED_LABEL_VALUES: dict[str, set[str]] = {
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
_MODEL_STAGES = ("spec_gate", "planner", "builder", "verifier_repair")
_TOOL_STAGES = ("builder", "verifier_repair")
_ALL_STAGES = (
    "spec_gate",
    "planner",
    "human_gate",
    "builder",
    "verifier_repair",
    "release_verify",
    "dod_report",
)


pytestmark = pytest.mark.docker


@pytest.fixture(autouse=True)
def _environment(monkeypatch: pytest.MonkeyPatch) -> None:
    clean_factory_env(monkeypatch)


def _parsed_families(prom_text: str) -> dict[str, list[dict[str, Any]]]:
    families: dict[str, list[dict[str, Any]]] = {}
    for family in text_string_to_metric_families(prom_text):
        name = f"{family.name}_total" if family.type == "counter" else family.name
        families[name] = [
            {"name": sample.name, "labels": dict(sample.labels), "value": sample.value}
            for sample in family.samples
        ]
    return families


def _check_label_map(family_name: str, labels: dict[str, Any], allowed_keys: set[str]) -> None:
    for key, raw_value in labels.items():
        assert key in allowed_keys, (family_name, key)
        value = str(raw_value)
        if key == "le":
            assert value == "+Inf" or value.replace(".", "").isdigit(), (family_name, labels)
        else:
            assert value in _ALLOWED_LABEL_VALUES[key], (family_name, key, value)


def _assert_bounded_labels(metrics_doc: dict[str, Any], prom_text: str, run_id: str) -> None:
    for family_name, family in metrics_doc["harness_metrics"].items():
        spec = catalog.METRIC_FAMILIES.get(family_name)
        assert spec is not None, family_name
        for sample in family.get("samples", []):
            allowed_keys = set(spec.labels) | ({"le"} if spec.kind == "histogram" else set())
            _check_label_map(family_name, sample.get("labels", {}), allowed_keys)
    for family in text_string_to_metric_families(prom_text):
        family_name = f"{family.name}_total" if family.type == "counter" else family.name
        spec = catalog.METRIC_FAMILIES.get(family_name)
        assert spec is not None, family.name
        for sample in family.samples:
            allowed_keys = set(spec.labels) | ({"le"} if spec.kind == "histogram" else set())
            _check_label_map(family_name, dict(sample.labels), allowed_keys)
    forbidden = (run_id, "pingpong", "pingpong.pongs.v1", "specs/pingpong", "publish_pong")
    for item in forbidden:
        assert item not in prom_text


def _samples_for(metrics_doc: dict[str, Any], family_name: str) -> list[dict[str, Any]]:
    families = metrics_doc.get("harness_metrics", metrics_doc)
    family = families.get(family_name)
    assert family is not None, family_name
    return list(family.get("samples") or [])


def _has_labels(samples: list[dict[str, Any]], **labels: str) -> bool:
    return any(sample.get("labels") == labels for sample in samples)


def _assert_zero_seeded(metrics_doc: dict[str, Any], stage: str) -> None:
    for family_name in (
        "factory_harness_checkpoints_total",
        "factory_harness_checkpoint_resumes_total",
    ):
        assert _has_labels(_samples_for(metrics_doc, family_name), stage=stage), (
            stage,
            family_name,
        )
    assert any(
        sample.get("labels", {}).get("stage") == stage
        for sample in _samples_for(metrics_doc, "factory_harness_stage_runs_total")
    ), stage
    assert _has_labels(
        _samples_for(metrics_doc, "factory_harness_stage_duration_seconds"), stage=stage
    )
    limit_samples = _samples_for(metrics_doc, "factory_harness_limit_hits_total")
    for limit in catalog.LIMIT_LABEL_VALUES:
        assert _has_labels(limit_samples, limit=limit), limit
    decision_samples = _samples_for(metrics_doc, "factory_harness_human_gate_decisions_total")
    for decision in catalog.DECISIONS:
        assert _has_labels(decision_samples, decision=decision), decision

    if stage in _MODEL_STAGES:
        errors = _samples_for(metrics_doc, "factory_harness_model_errors_total")
        for code in catalog.MODEL_ERROR_STATUS_LABEL_VALUES:
            assert _has_labels(errors, stage=stage, status=code), (stage, code)
        assert _has_labels(
            _samples_for(metrics_doc, "factory_harness_model_schema_retries_total"), stage=stage
        )
        context_tokens = _samples_for(metrics_doc, "factory_harness_context_tokens")
        for kind in catalog.CONTEXT_KINDS:
            assert _has_labels(context_tokens, stage=stage, kind=kind), (stage, kind)
        for family_name in (
            "factory_harness_context_compactions_total",
            "factory_harness_context_selection_events_total",
            "factory_harness_context_budget_utilization",
        ):
            assert _has_labels(_samples_for(metrics_doc, family_name), stage=stage), (
                stage,
                family_name,
            )
        tokens = _samples_for(metrics_doc, "factory_harness_model_tokens_total")
        for direction in catalog.TOKEN_DIRECTIONS:
            assert _has_labels(tokens, stage=stage, direction=direction), (stage, direction)
        model_calls = _samples_for(metrics_doc, "factory_harness_model_calls_total")
        adapters = {
            sample["labels"].get("adapter")
            for sample in model_calls
            if sample.get("labels", {}).get("stage") == stage
        }
        assert adapters, stage
        for adapter in adapters:
            for outcome in catalog.MODEL_CALL_OUTCOME_LABEL_VALUES:
                assert _has_labels(model_calls, stage=stage, adapter=adapter, outcome=outcome), (
                    stage,
                    adapter,
                    outcome,
                )
            duration = _samples_for(metrics_doc, "factory_harness_model_call_duration_seconds")
            assert any(
                sample["name"].endswith("_count")
                and sample.get("labels") == {"stage": stage, "adapter": adapter}
                for sample in duration
            ), (stage, adapter)

    if stage in _TOOL_STAGES:
        tool_calls = _samples_for(metrics_doc, "factory_harness_tool_calls_total")
        for tool in catalog.TOOL_LABEL_VALUES:
            for outcome in catalog.TOOL_OUTCOME_LABEL_VALUES:
                assert _has_labels(tool_calls, stage=stage, tool=tool, outcome=outcome), (
                    stage,
                    tool,
                    outcome,
                )
            for family_name in (
                "factory_harness_duplicate_suppressions_total",
                "factory_harness_pending_reconciliations_total",
            ):
                assert _has_labels(
                    _samples_for(metrics_doc, family_name), stage=stage, tool=tool
                ), (
                    stage,
                    tool,
                    family_name,
                )
            duration = _samples_for(metrics_doc, "factory_harness_tool_call_duration_seconds")
            assert any(
                sample["name"].endswith("_count")
                and sample.get("labels") == {"stage": stage, "tool": tool}
                for sample in duration
            ), (stage, tool)
        faults = _samples_for(metrics_doc, "factory_harness_fault_injections_total")
        for fault in catalog.FAULT_LABEL_VALUES:
            assert _has_labels(faults, stage=stage, fault=fault), (stage, fault)
    if stage == "verifier_repair":
        assert _has_labels(
            _samples_for(metrics_doc, "factory_harness_repair_attempts_total"), stage=stage
        )


def _assert_stage_coverage(metrics_doc: dict[str, Any], prom_text: str, run_id: str) -> None:
    parsed = _parsed_families(prom_text)
    _assert_bounded_labels(metrics_doc, prom_text, run_id)
    for stage in _ALL_STAGES:
        applicable = catalog.applicable_families(stage)
        assert applicable
        _assert_zero_seeded(metrics_doc, stage)
        for family_name in applicable:
            family = metrics_doc["harness_metrics"].get(family_name)
            assert family is not None, (stage, family_name)
            doc_samples = family.get("samples") or []
            assert doc_samples, (stage, family_name)
            family_spec = catalog.METRIC_FAMILIES[family_name]
            if "stage" not in family_spec.labels:
                assert parsed.get(family_name), (stage, family_name)
                continue
            assert any(sample.get("labels", {}).get("stage") == stage for sample in doc_samples), (
                stage,
                family_name,
            )
            prom_samples = parsed.get(family_name) or []
            assert any(sample["labels"].get("stage") == stage for sample in prom_samples), (
                stage,
                family_name,
            )
            assert prom_samples, (stage, family_name)


def _pause_metrics_value(metrics_doc: dict[str, Any]) -> float:
    sample = _samples_for(metrics_doc, "factory_harness_human_gate_pause_duration_seconds")[0]
    return float(sample["value"])


def _move_pause_start_back(run_dir: Path, run_id: str, seconds: float = 600.0) -> None:
    conn = connect(run_dir)
    try:
        raw_config = rows(conn, "SELECT config_json FROM runs WHERE run_id = ?", (run_id,))[0][
            "config_json"
        ]
    finally:
        conn.close()
    config = json.loads(raw_config)
    paused = datetime.now(UTC) - timedelta(seconds=seconds)
    config["paused_at"] = paused.strftime("%Y-%m-%dT%H:%M:%SZ")
    execute_sql(
        run_dir,
        "UPDATE runs SET config_json = ? WHERE run_id = ?",
        (json.dumps(config), run_id),
    )


def test_full_scripted_pipeline_emits_every_applicable_stage_family(
    kafka_bootstrap: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    run_dir, run_id = start_paused_run(
        monkeypatch, tmp_path, capsys, PINGPONG_DIR, scenario="default"
    )
    _move_pause_start_back(run_dir, run_id, 600.0)
    approve(run_id, capsys)
    approved_metrics = json.loads((run_dir / "metrics.json").read_text(encoding="utf-8"))
    approved_pause = _pause_metrics_value(approved_metrics)
    assert approved_pause >= 600.0
    monkeypatch.setattr(
        resume_module,
        "make_release_target",
        lambda **kwargs: StaticReleaseTarget(kwargs["spec"]),
    )
    code, out, err = resume(
        run_id, capsys, kafka_bootstrap=kafka_bootstrap, monkeypatch=monkeypatch
    )
    assert code == 0, (out, err)
    metrics_doc = json.loads((run_dir / "metrics.json").read_text(encoding="utf-8"))
    prom_text = (run_dir / "metrics.prom").read_text(encoding="utf-8")
    _assert_stage_coverage(metrics_doc, prom_text, run_id)
    assert _pause_metrics_value(metrics_doc) >= approved_pause
    report = json.loads((run_dir / "report.json").read_text(encoding="utf-8"))
    report_pause_sample = report["metrics"]["summary"][
        "factory_harness_human_gate_pause_duration_seconds"
    ]["samples"][0]
    assert float(report_pause_sample["value"]) >= approved_pause
    aggregate = aggregate_run_metrics([run_dir], kind="consecutive_runs")
    assert _pause_metrics_value(aggregate["harness_metrics"]) >= approved_pause

    def value(family: str, **labels: str) -> float:
        for sample in metrics_doc["harness_metrics"][family]["samples"]:
            if sample["labels"] == labels:
                return float(sample["value"])
        raise AssertionError((family, labels))

    for stage in ("spec_gate", "planner", "builder"):
        assert value("factory_harness_context_selection_events_total", stage=stage) >= 1.0
    for stage in ("spec_gate", "planner", "builder", "verifier_repair"):
        utilization = value("factory_harness_context_budget_utilization", stage=stage)
        assert 0.0 <= utilization <= 1.0
    assert value("factory_harness_checkpoint_resumes_total", stage="builder") >= 1.0
    for fault in catalog.FAULT_LABEL_VALUES:
        assert value("factory_harness_fault_injections_total", stage="builder", fault=fault) == 0.0
    assert value("factory_harness_repair_attempts_total", stage="verifier_repair") == 0.0
    bounded_prom_check(prom_text, run_id, ("pingpong", "pingpong.pongs.v1", str(REPO_ROOT)))
    assert scan_sensitive_text(prom_text) == []
    assert scan_sensitive_text((run_dir / "report.json").read_text(encoding="utf-8")) == []

    missing = copy.deepcopy(metrics_doc)
    missing["harness_metrics"].pop("factory_harness_tool_calls_total")
    with pytest.raises(AssertionError, match="factory_harness_tool_calls_total"):
        _assert_stage_coverage(missing, prom_text, run_id)

    missing_zero = copy.deepcopy(metrics_doc)
    samples = missing_zero["harness_metrics"]["factory_harness_tool_calls_total"]["samples"]
    missing_zero["harness_metrics"]["factory_harness_tool_calls_total"]["samples"] = [
        sample
        for sample in samples
        if sample.get("labels") != {"stage": "builder", "tool": "list_files", "outcome": "success"}
    ]
    with pytest.raises(AssertionError):
        _assert_stage_coverage(missing_zero, prom_text, run_id)

    missing_resume = copy.deepcopy(metrics_doc)
    missing_resume["harness_metrics"].pop("factory_harness_checkpoint_resumes_total")
    with pytest.raises(AssertionError):
        _assert_stage_coverage(missing_resume, prom_text, run_id)

    missing_report = copy.deepcopy(metrics_doc)
    missing_report["harness_metrics"]["factory_harness_stage_runs_total"]["samples"] = [
        sample
        for sample in missing_report["harness_metrics"]["factory_harness_stage_runs_total"][
            "samples"
        ]
        if sample.get("labels", {}).get("stage") != "dod_report"
    ]
    with pytest.raises(AssertionError):
        _assert_stage_coverage(missing_report, prom_text, run_id)

    unbounded = copy.deepcopy(metrics_doc)
    unbounded["harness_metrics"]["factory_harness_tool_calls_total"]["samples"][0]["labels"][
        "run_id"
    ] = run_id
    with pytest.raises(AssertionError, match="run_id"):
        _assert_stage_coverage(unbounded, prom_text, run_id)

    unbounded_value = copy.deepcopy(metrics_doc)
    unbounded_value["harness_metrics"]["factory_harness_stage_runs_total"]["samples"][0]["labels"][
        "stage"
    ] = "pingpong"
    with pytest.raises(AssertionError):
        _assert_stage_coverage(unbounded_value, prom_text, run_id)

    bad_prom = prom_text.replace('stage="spec_gate"', 'stage="pingpong"', 1)
    with pytest.raises(AssertionError):
        _assert_stage_coverage(metrics_doc, bad_prom, run_id)

    unknown = copy.deepcopy(metrics_doc)
    unknown["harness_metrics"]["factory_harness_unknown_total"] = {
        "type": "counter",
        "samples": [{"name": "factory_harness_unknown_total", "labels": {}, "value": 1.0}],
    }
    with pytest.raises(AssertionError, match="factory_harness_unknown_total"):
        _assert_stage_coverage(unknown, prom_text, run_id)


def test_fault_scenario_emits_fault_resume_and_duplicate_families(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    run_dir, run_id = start_paused_run(
        monkeypatch, tmp_path, capsys, PINGPONG_DIR, scenario="fault-duplicate-output"
    )
    approve(run_id, capsys)
    monkeypatch.setattr(
        resume_module,
        "make_release_target",
        lambda **kwargs: StaticReleaseTarget(kwargs["spec"]),
    )
    code, out, err = resume(run_id, capsys)
    assert code == 0, (out, err)
    metrics_doc = json.loads((run_dir / "metrics.json").read_text(encoding="utf-8"))
    prom_text = (run_dir / "metrics.prom").read_text(encoding="utf-8")
    _assert_stage_coverage(metrics_doc, prom_text, run_id)

    def value(family: str, **labels: str) -> float:
        for sample in metrics_doc["harness_metrics"][family]["samples"]:
            if sample["labels"] == labels:
                return float(sample["value"])
        raise AssertionError((family, labels))

    assert (
        value(
            "factory_harness_fault_injections_total",
            stage="builder",
            fault="duplicate_response",
        )
        == 1.0
    )
    assert (
        value(
            "factory_harness_duplicate_suppressions_total",
            stage="builder",
            tool="write_file",
        )
        == 7.0
    )
    assert value("factory_harness_checkpoint_resumes_total", stage="builder") >= 1.0
    assert scan_sensitive_text(prom_text) == []
