from __future__ import annotations

import copy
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
PINGPONG_SPEC_DIGEST = "sha256:a862ff68ebb3a0cf0237cfbe239b15505f19220ddb151ee266d8aa9c87d531e8"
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


def _parsed_families(prom_text: str) -> dict[str, list[dict[str, Any]]]:
    families: dict[str, list[dict[str, Any]]] = {}
    for family in text_string_to_metric_families(prom_text):
        name = f"{family.name}_total" if family.type == "counter" else family.name
        families[name] = [
            {"name": sample.name, "labels": dict(sample.labels), "value": sample.value}
            for sample in family.samples
        ]
    return families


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
            for key, value in sample["labels"].items():
                assert key in allowed_keys, (family_name, key, value)
                if key == "le":
                    assert value == "+Inf" or re.fullmatch(r"[0-9.]+", value)
                else:
                    assert value in allowed_values[key], (family_name, key, value)


def _metric_value(
    families: dict[str, list[dict[str, Any]]],
    family_name: str,
    **labels: str,
) -> float:
    for sample in families.get(family_name, []):
        if sample["labels"] == labels:
            return float(sample["value"])
    raise AssertionError(f"sample not found: {family_name} {labels}")


def _write_fixture(
    fixtures_dir: Path,
    scenario: str,
    stage: str,
    index: int,
    structured: Any,
) -> None:
    path = fixtures_dir / scenario / stage / f"{index}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "structured": structured,
        "tokens_in": 10,
        "tokens_out": 2,
        "finish_reason": "stop",
        "tool_calls": [],
    }
    path.write_text(json.dumps(payload), encoding="utf-8")


def _valid_planner_output() -> dict[str, Any]:
    return {
        "plan": {
            "schema_version": "1",
            "service_name": "pingpong",
            "spec_digest": PINGPONG_SPEC_DIGEST,
            "operations": [
                {
                    "method": "POST",
                    "path": "/ping",
                    "operation_id": "ping",
                    "use_case": "publish_pong",
                }
            ],
            "events": [
                {
                    "name": "pong",
                    "role": "produced",
                    "topic": "pingpong.pongs.v1",
                    "handler": "publish_pong",
                }
            ],
        },
        "dod_preview": {
            "schema_version": "1",
            "spec_digest": PINGPONG_SPEC_DIGEST,
            "checks": [
                {
                    "id": "ping-accepted",
                    "type": "http_smoke",
                    "description": "POST /ping accepts a ping",
                },
                {
                    "id": "pong-emitted",
                    "type": "kafka_event",
                    "description": "A pong event is observed after ping-accepted",
                },
            ],
        },
    }


def test_run_metrics_cover_planner_families_with_bounded_labels(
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

    assert main(["run", str(PINGPONG_DIR)]) == 0
    capsys.readouterr()

    run_dir = sorted(path for path in runs_dir.iterdir() if path.is_dir())[0]
    run_id = run_dir.name
    prom_text = (run_dir / "metrics.prom").read_text(encoding="utf-8")
    families = _parsed_families(prom_text)
    _assert_bounded_metric_labels(families)

    for family_name in (
        "factory_harness_stage_runs_total",
        "factory_harness_stage_duration_seconds",
        "factory_harness_model_calls_total",
        "factory_harness_model_call_duration_seconds",
        "factory_harness_model_tokens_total",
        "factory_harness_model_schema_retries_total",
        "factory_harness_model_errors_total",
        "factory_harness_context_tokens",
        "factory_harness_checkpoints_total",
        "factory_harness_context_compactions_total",
        "factory_harness_limit_hits_total",
    ):
        assert family_name in families, family_name
        assert any(
            sample["labels"].get("stage") == "planner" or family_name.endswith("limit_hits_total")
            for sample in families[family_name]
        ), family_name

    assert (
        _metric_value(
            families,
            "factory_harness_stage_runs_total",
            stage="planner",
            outcome="pass",
        )
        == 1.0
    )
    assert (
        _metric_value(
            families,
            "factory_harness_model_calls_total",
            stage="planner",
            adapter="scripted",
            outcome="success",
        )
        == 1.0
    )
    assert (
        _metric_value(
            families,
            "factory_harness_model_tokens_total",
            stage="planner",
            direction="input",
        )
        == 120.0
    )
    assert (
        _metric_value(
            families,
            "factory_harness_model_tokens_total",
            stage="planner",
            direction="output",
        )
        == 80.0
    )
    assert (
        _metric_value(
            families,
            "factory_harness_context_tokens",
            stage="planner",
            kind="selected",
        )
        > 0
    )
    assert (
        _metric_value(
            families,
            "factory_harness_context_tokens",
            stage="planner",
            kind="available",
        )
        == 30000.0
    )
    assert _metric_value(families, "factory_harness_checkpoints_total", stage="planner") == 1.0

    for forbidden in (
        run_id,
        "pingpong",
        "specs/pingpong",
        "spec.yaml",
        "pingpong.pongs.v1",
        "publish_pong",
    ):
        assert forbidden not in prom_text


def _pause_run(
    runs_dir: Path,
    capsys: pytest.CaptureFixture[str],
) -> tuple[Path, str]:
    assert main(["run", str(PINGPONG_DIR)]) == 0
    captured = capsys.readouterr()
    run_id = next(
        line.split(": ", 1)[1] for line in captured.out.splitlines() if line.startswith("run_id: ")
    )
    return runs_dir / run_id, run_id


def _assert_applicable_families_present(
    families: dict[str, list[dict[str, Any]]],
    metrics_doc: dict[str, Any],
    *,
    include_run_outcome: bool,
) -> None:
    run_outcome_families = {
        "factory_harness_run_duration_seconds",
        "factory_harness_runs_total",
    }
    for stage in ("spec_gate", "planner", "human_gate"):
        for family_name in catalog.applicable_families(stage):
            if not include_run_outcome and family_name in run_outcome_families:
                continue
            prom_samples = families.get(family_name) or []
            doc_samples = metrics_doc["harness_metrics"].get(family_name, {}).get("samples") or []
            assert prom_samples, (stage, family_name)
            assert doc_samples, (stage, family_name)
            if family_name in run_outcome_families:
                assert any(sample["labels"].get("mode") for sample in prom_samples), (
                    stage,
                    family_name,
                )
                assert any(sample["labels"].get("mode") for sample in doc_samples), (
                    stage,
                    family_name,
                )
            elif "stage" in catalog.METRIC_FAMILIES[family_name].labels:
                assert any(sample["labels"].get("stage") == stage for sample in prom_samples), (
                    stage,
                    family_name,
                )
                assert any(sample["labels"].get("stage") == stage for sample in doc_samples), (
                    stage,
                    family_name,
                )


def test_run_metrics_cover_e01_human_gate_and_terminal_families(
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

    # Paused run: human gate families are emitted, terminal run families are not yet.
    pause_dir, pause_id = _pause_run(runs_dir, capsys)
    prom_text = (pause_dir / "metrics.prom").read_text(encoding="utf-8")
    families = _parsed_families(prom_text)
    _assert_bounded_metric_labels(families)
    metrics_doc = json.loads((pause_dir / "metrics.json").read_text(encoding="utf-8"))
    assert metrics_doc["status"] == "paused_for_approval"
    _assert_applicable_families_present(families, metrics_doc, include_run_outcome=False)
    for family_name in (
        "factory_harness_run_duration_seconds",
        "factory_harness_runs_total",
    ):
        assert not families.get(family_name)
        assert metrics_doc["harness_metrics"][family_name]["samples"] == []
    assert (
        _metric_value(
            families,
            "factory_harness_stage_runs_total",
            stage="human_gate",
            outcome="pass",
        )
        == 1.0
    )
    assert _metric_value(families, "factory_harness_checkpoints_total", stage="human_gate") == 1.0
    assert _metric_value(families, "factory_harness_human_gate_pause_duration_seconds") == 0.0
    for decision in ("yes", "no"):
        assert (
            _metric_value(
                families,
                "factory_harness_human_gate_decisions_total",
                decision=decision,
            )
            == 0.0
        )

    # Approved run: merged metrics cover every applicable E01 family after terminal outcome.
    assert main(["approve", pause_id, "--by", "Alice", "--note", "ok"]) == 0
    capsys.readouterr()
    prom_text = (pause_dir / "metrics.prom").read_text(encoding="utf-8")
    families = _parsed_families(prom_text)
    _assert_bounded_metric_labels(families)
    metrics_doc = json.loads((pause_dir / "metrics.json").read_text(encoding="utf-8"))
    assert metrics_doc["status"] == "approved_pending_builder"
    _assert_applicable_families_present(families, metrics_doc, include_run_outcome=True)
    assert (
        _metric_value(
            families,
            "factory_harness_runs_total",
            mode="scripted",
            outcome="approved_pending_builder",
        )
        == 1.0
    )
    assert any(
        sample["name"] == "factory_harness_run_duration_seconds_count"
        and sample["labels"] == {"mode": "scripted"}
        and float(sample["value"]) == 1.0
        for sample in families["factory_harness_run_duration_seconds"]
    )
    assert (
        _metric_value(
            families,
            "factory_harness_human_gate_decisions_total",
            decision="yes",
        )
        == 1.0
    )
    assert (
        _metric_value(
            families,
            "factory_harness_human_gate_decisions_total",
            decision="no",
        )
        == 0.0
    )
    assert _metric_value(families, "factory_harness_human_gate_pause_duration_seconds") >= 0.0
    assert (
        _metric_value(
            families,
            "factory_harness_model_calls_total",
            stage="planner",
            adapter="scripted",
            outcome="success",
        )
        == 1.0
    )
    for forbidden in (
        pause_id,
        "pingpong",
        "specs/pingpong",
        "spec.yaml",
        "pingpong.pongs.v1",
        "publish_pong",
    ):
        assert forbidden not in prom_text

    # Rejected run: merged metrics also cover every applicable E01 family.
    reject_dir, reject_id = _pause_run(runs_dir, capsys)
    assert main(["reject", reject_id, "--by", "Carol", "--note", "no go"]) == 0
    capsys.readouterr()
    prom_text = (reject_dir / "metrics.prom").read_text(encoding="utf-8")
    families = _parsed_families(prom_text)
    _assert_bounded_metric_labels(families)
    metrics_doc = json.loads((reject_dir / "metrics.json").read_text(encoding="utf-8"))
    assert metrics_doc["status"] == "rejected_by_human"
    _assert_applicable_families_present(families, metrics_doc, include_run_outcome=True)
    assert (
        _metric_value(
            families,
            "factory_harness_runs_total",
            mode="scripted",
            outcome="rejected_by_human",
        )
        == 1.0
    )
    assert any(
        sample["name"] == "factory_harness_run_duration_seconds_count"
        and sample["labels"] == {"mode": "scripted"}
        and float(sample["value"]) == 1.0
        for sample in families["factory_harness_run_duration_seconds"]
    )
    assert (
        _metric_value(
            families,
            "factory_harness_human_gate_decisions_total",
            decision="no",
        )
        == 1.0
    )
    assert (
        _metric_value(
            families,
            "factory_harness_human_gate_decisions_total",
            decision="yes",
        )
        == 0.0
    )
    for forbidden in (reject_id, "pingpong", "specs/pingpong", "publish_pong"):
        assert forbidden not in prom_text


def test_run_metrics_cover_plan_failed_outcome_with_bounded_labels(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fixtures = tmp_path / "fixtures"
    scenario = "coverage-bad"
    _write_fixture(fixtures, scenario, "spec_gate", 1, {"findings": []})
    invalid = copy.deepcopy(_valid_planner_output())
    invalid["plan"]["events"] = []
    for index in (1, 2, 3):
        _write_fixture(fixtures, scenario, "planner", index, invalid)
    runs_dir = tmp_path / "runs"
    monkeypatch.setenv("FACTORY_RUNS_DIR", str(runs_dir))
    monkeypatch.setenv("FACTORY_SCRIPTED_FIXTURES_DIR", str(fixtures))
    monkeypatch.setenv("FACTORY_SCENARIO", scenario)

    assert main(["run", str(PINGPONG_DIR)]) == 1
    capsys.readouterr()

    run_dir = sorted(path for path in runs_dir.iterdir() if path.is_dir())[0]
    run_id = run_dir.name
    prom_text = (run_dir / "metrics.prom").read_text(encoding="utf-8")
    families = _parsed_families(prom_text)
    _assert_bounded_metric_labels(families)

    assert (
        _metric_value(
            families,
            "factory_harness_runs_total",
            mode="scripted",
            outcome="plan_failed",
        )
        == 1.0
    )
    assert any(
        sample["name"] == "factory_harness_run_duration_seconds_count"
        and sample["labels"] == {"mode": "scripted"}
        for sample in families["factory_harness_run_duration_seconds"]
    )
    assert (
        _metric_value(
            families,
            "factory_harness_stage_runs_total",
            stage="planner",
            outcome="fail",
        )
        == 1.0
    )
    assert (
        _metric_value(
            families,
            "factory_harness_model_errors_total",
            stage="planner",
            status="plan_coverage_invalid",
        )
        == 1.0
    )
    for forbidden in (run_id, "pingpong", "pingpong.pongs.v1", "publish_pong"):
        assert forbidden not in prom_text
