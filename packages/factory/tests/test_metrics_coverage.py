from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
from factory_harness.metrics import catalog
from prometheus_client.parser import text_string_to_metric_families
from service_factory.cli import main

REPO_ROOT = Path(__file__).resolve().parents[3]
PINGPONG_DIR = REPO_ROOT / "specs" / "pingpong"
REJECTION_CASE = REPO_ROOT / "specs" / "corpus" / "rejections" / "unsupported-capability"
_ENV_KEYS = (
    "FACTORY_CONFIG",
    "FACTORY_MODEL_MODE",
    "FACTORY_SCENARIO",
    "FACTORY_LLM_MODEL",
    "FACTORY_LLM_BASE_URL",
    "FACTORY_LLM_API_KEY",
    "FACTORY_RUNS_DIR",
    "FACTORY_SCRIPTED_FIXTURES_DIR",
    "FACTORY_TARGET",
)


@pytest.fixture(autouse=True)
def _clean_factory_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in _ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.chdir(REPO_ROOT)


def test_metrics_prom_covers_spec_gate_baseline_families_with_bounded_labels(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    runs_dir = tmp_path / "runs"
    monkeypatch.setenv("FACTORY_RUNS_DIR", str(runs_dir))
    monkeypatch.setenv(
        "FACTORY_SCRIPTED_FIXTURES_DIR",
        str(REPO_ROOT / "fixtures" / "scripted"),
    )

    assert main(["validate", str(PINGPONG_DIR)]) == 0
    capsys.readouterr()

    run_dirs = sorted(path for path in runs_dir.iterdir() if path.is_dir())
    assert len(run_dirs) == 1
    run_dir = run_dirs[0]
    run_id = run_dir.name

    prom_text = (run_dir / "metrics.prom").read_text(encoding="utf-8")
    families = list(text_string_to_metric_families(prom_text))
    by_name: dict[str, object] = {}
    present_names: set[str] = set()
    for family in families:
        by_name[family.name] = family
        present_names.add(family.name)
        present_names.add(f"{family.name}_total")
        for sample in family.samples:
            present_names.add(sample.name)

    required = set(catalog.REQUIRED_BASELINE_FAMILIES)
    assert required == set(catalog.applicable_families("spec_gate"))
    assert required <= present_names

    def _family_for(name: str):
        family = by_name.get(name)
        if family is not None:
            return family
        if name.endswith("_total"):
            return by_name.get(name[: -len("_total")])
        return None

    for name in catalog.REQUIRED_BASELINE_FAMILIES:
        family = _family_for(name)
        assert family is not None, name
        assert family.samples, name

    context_family = _family_for("factory_harness_context_tokens")
    assert context_family is not None
    context_kinds = {
        sample.labels.get("kind")
        for sample in context_family.samples
        if sample.labels.get("stage") == "spec_gate"
    }
    assert {"selected", "available"} <= context_kinds

    expected_stage_sample = {
        "factory_harness_stage_runs_total",
        "factory_harness_stage_duration_seconds",
        "factory_harness_model_calls_total",
        "factory_harness_model_call_duration_seconds",
        "factory_harness_model_tokens_total",
        "factory_harness_model_schema_retries_total",
        "factory_harness_model_errors_total",
        "factory_harness_checkpoints_total",
        "factory_harness_context_tokens",
        "factory_harness_context_compactions_total",
    }
    for name in expected_stage_sample:
        family = _family_for(name)
        assert family is not None, name
        assert any(sample.labels.get("stage") == "spec_gate" for sample in family.samples), name

    allowed_keys = {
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
        "outcome": (
            set(catalog.FLOW_OUTCOME_LABEL_VALUES)
            | set(catalog.RUN_OUTCOME_LABEL_VALUES)
            | set(catalog.MODEL_CALL_OUTCOME_LABEL_VALUES)
        ),
        "adapter": set(catalog.ADAPTER_LABEL_VALUES),
        "direction": set(catalog.TOKEN_DIRECTION_LABEL_VALUES),
        "kind": set(catalog.CONTEXT_KIND_LABEL_VALUES),
        "limit": set(catalog.LIMIT_LABEL_VALUES),
        "status": set(catalog.MODEL_ERROR_STATUS_LABEL_VALUES),
        "mode": set(catalog.MODE_LABEL_VALUES),
        "decision": set(catalog.DECISION_LABEL_VALUES),
    }
    for family in families:
        for sample in family.samples:
            for key, value in sample.labels.items():
                assert key in allowed_keys, (family.name, key, value)
                if key == "le":
                    assert value == "+Inf" or re.fullmatch(r"[0-9.]+", value)
                else:
                    assert value in allowed_values[key], (family.name, key, value)

    assert run_id not in prom_text
    assert "pingpong" not in prom_text
    assert "specs/pingpong" not in prom_text
    assert "spec.yaml" not in prom_text
    assert "pingpong.pongs.v1" not in prom_text


def _write_fixture(fixtures_dir: Path, scenario: str, index: int, structured: object) -> None:
    path = fixtures_dir / scenario / "spec_gate" / f"{index}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "structured": structured,
        "tokens_in": 10,
        "tokens_out": 2,
        "finish_reason": "stop",
        "tool_calls": [],
    }
    path.write_text(json.dumps(payload), encoding="utf-8")


def _parsed_families(prom_text: str) -> dict[str, list[dict[str, Any]]]:
    families: dict[str, list[dict[str, Any]]] = {}
    for family in text_string_to_metric_families(prom_text):
        name = f"{family.name}_total" if family.type == "counter" else family.name
        families[name] = [
            {"name": sample.name, "labels": dict(sample.labels), "value": sample.value}
            for sample in family.samples
        ]
    return families


def _sample_value(
    families: dict[str, list[dict[str, Any]]], family_name: str, **labels: str
) -> float:
    for sample in families.get(family_name, []):
        if sample["labels"] == labels:
            return float(sample["value"])
    raise AssertionError(f"sample not found: {family_name} {labels}")


def _assert_bounded_metric_labels(families: dict[str, list[dict[str, Any]]]) -> None:
    allowed_keys = {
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
        "outcome": (
            set(catalog.FLOW_OUTCOME_LABEL_VALUES)
            | set(catalog.RUN_OUTCOME_LABEL_VALUES)
            | set(catalog.MODEL_CALL_OUTCOME_LABEL_VALUES)
        ),
        "adapter": set(catalog.ADAPTER_LABEL_VALUES),
        "direction": set(catalog.TOKEN_DIRECTION_LABEL_VALUES),
        "kind": set(catalog.CONTEXT_KIND_LABEL_VALUES),
        "limit": set(catalog.LIMIT_LABEL_VALUES),
        "status": set(catalog.MODEL_ERROR_STATUS_LABEL_VALUES),
        "mode": set(catalog.MODE_LABEL_VALUES),
        "decision": set(catalog.DECISION_LABEL_VALUES),
    }
    for family_name, samples in families.items():
        for sample in samples:
            labels = sample["labels"]
            for key, value in labels.items():
                assert key in allowed_keys, (family_name, key, value)
                if key == "le":
                    assert value == "+Inf" or re.fullmatch(r"[0-9.]+", value)
                else:
                    assert value in allowed_values[key], (family_name, key, value)


def test_metrics_prom_covers_semantic_failure_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fixtures = tmp_path / "fixtures"
    for index in (1, 2, 3):
        _write_fixture(fixtures, "semantic-invalid", index, {"findings": "not-a-list"})
    runs_dir = tmp_path / "runs"
    monkeypatch.setenv("FACTORY_RUNS_DIR", str(runs_dir))
    monkeypatch.setenv("FACTORY_SCRIPTED_FIXTURES_DIR", str(fixtures))
    monkeypatch.setenv("FACTORY_SCENARIO", "semantic-invalid")

    assert main(["validate", str(PINGPONG_DIR)]) == 1
    capsys.readouterr()

    run_dir = sorted(path for path in runs_dir.iterdir() if path.is_dir())[0]
    prom_text = (run_dir / "metrics.prom").read_text(encoding="utf-8")
    assert 'code="' not in prom_text
    families = _parsed_families(prom_text)
    _assert_bounded_metric_labels(families)

    assert (
        _sample_value(
            families,
            "factory_harness_model_errors_total",
            stage="spec_gate",
            status="semantic_review_invalid",
        )
        == 1.0
    )
    assert (
        _sample_value(
            families,
            "factory_harness_model_errors_total",
            stage="spec_gate",
            status="model_output_invalid",
        )
        == 0.0
    )
    assert (
        _sample_value(families, "factory_harness_model_schema_retries_total", stage="spec_gate")
        == 2.0
    )
    assert (
        _sample_value(
            families,
            "factory_harness_stage_runs_total",
            stage="spec_gate",
            outcome="rejected",
        )
        == 1.0
    )
    assert (
        _sample_value(
            families,
            "factory_harness_runs_total",
            mode="scripted",
            outcome="rejected_spec",
        )
        == 1.0
    )


def test_metrics_prom_covers_deterministic_rejection_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    runs_dir = tmp_path / "runs"
    monkeypatch.setenv("FACTORY_RUNS_DIR", str(runs_dir))
    monkeypatch.setenv(
        "FACTORY_SCRIPTED_FIXTURES_DIR",
        str(REPO_ROOT / "fixtures" / "scripted"),
    )

    assert main(["validate", str(REJECTION_CASE)]) == 1
    capsys.readouterr()

    run_dir = sorted(path for path in runs_dir.iterdir() if path.is_dir())[0]
    prom_text = (run_dir / "metrics.prom").read_text(encoding="utf-8")
    assert 'code="' not in prom_text
    families = _parsed_families(prom_text)
    _assert_bounded_metric_labels(families)
    for family_name in catalog.applicable_families("spec_gate"):
        assert family_name in families, family_name

    assert (
        _sample_value(
            families,
            "factory_harness_stage_runs_total",
            stage="spec_gate",
            outcome="rejected",
        )
        == 1.0
    )
    assert (
        _sample_value(
            families,
            "factory_harness_runs_total",
            mode="scripted",
            outcome="rejected_spec",
        )
        == 1.0
    )
    assert (
        _sample_value(
            families,
            "factory_harness_model_errors_total",
            stage="spec_gate",
            status="semantic_review_invalid",
        )
        == 0.0
    )
    assert _sample_value(families, "factory_harness_checkpoints_total", stage="spec_gate") == 1.0
