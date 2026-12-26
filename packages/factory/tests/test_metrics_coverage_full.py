from __future__ import annotations

import copy
import json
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
    resume,
    start_paused_run,
)
from factory_harness.metrics import catalog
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
_RUN_LEVEL_FAMILIES = {
    f"{catalog.PREFIX}{catalog.RUN_DURATION_SECONDS}",
    f"{catalog.PREFIX}{catalog.RUNS_TOTAL}",
}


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


def _assert_bounded_labels(metrics_doc: dict[str, Any], prom_text: str, run_id: str) -> None:
    for family_name, family in metrics_doc["harness_metrics"].items():
        spec = catalog.METRIC_FAMILIES[family_name]
        for sample in family.get("samples", []):
            labels = sample.get("labels", {})
            allowed_keys = set(spec.labels) | ({"le"} if spec.kind == "histogram" else set())
            for key, value in labels.items():
                assert key in allowed_keys, (family_name, key)
                if key == "le":
                    assert value == "+Inf" or value.replace(".", "").isdigit()
                else:
                    assert value in _ALLOWED_LABEL_VALUES[key], (family_name, key, value)
    forbidden = (run_id, "pingpong", "pingpong.pongs.v1", "specs/pingpong", "publish_pong")
    for item in forbidden:
        assert item not in prom_text


def _assert_stage_coverage(metrics_doc: dict[str, Any], prom_text: str, run_id: str) -> None:
    parsed = _parsed_families(prom_text)
    _assert_bounded_labels(metrics_doc, prom_text, run_id)
    for stage in (
        "spec_gate",
        "planner",
        "human_gate",
        "builder",
        "verifier_repair",
        "release_verify",
        "dod_report",
    ):
        applicable = catalog.applicable_families(stage)
        assert applicable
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


def test_full_scripted_pipeline_emits_every_applicable_stage_family(
    kafka_bootstrap: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    run_dir, run_id = start_paused_run(
        monkeypatch, tmp_path, capsys, PINGPONG_DIR, scenario="default"
    )
    approve(run_id, capsys)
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
    unbounded = copy.deepcopy(metrics_doc)
    unbounded["harness_metrics"]["factory_harness_tool_calls_total"]["samples"][0]["labels"][
        "run_id"
    ] = run_id
    with pytest.raises(AssertionError, match="run_id"):
        _assert_stage_coverage(unbounded, prom_text, run_id)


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
