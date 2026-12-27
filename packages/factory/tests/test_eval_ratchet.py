from __future__ import annotations

import contextlib
import copy
import importlib.util
import json
import os
import sys
from collections.abc import Generator
from enum import StrEnum
from pathlib import Path
from typing import Any

import pytest
from build_helpers import REPO_ROOT
from factory_harness.faults import InjectedCrash
from service_factory.ratchet import RatchetReport

SCENARIOS = (
    "pingpong",
    "echo-chain",
    "fault-crash-resume",
    "fault-duplicate-output",
    "fault-flaky-tool",
)


def _load_eval_module() -> Any:
    module_name = "service_factory_eval_ratchet_script"
    if module_name in sys.modules:
        return sys.modules[module_name]
    path = REPO_ROOT / "scripts" / "eval_ratchet.py"
    spec = importlib.util.spec_from_file_location(module_name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(module_name, None)
        raise
    return module


def _gates() -> list[dict[str, str]]:
    return [{"gate_id": f"G{index}", "status": "pass"} for index in range(1, 10)]


def _base_vector(scenario: str = "pingpong") -> dict[str, Any]:
    counters: dict[str, list[dict[str, Any]]] = {
        "factory_harness_limit_hits_total": [
            {"labels": {"limit": "max_iterations", "stage": "builder"}, "value": 0.0}
        ],
        "factory_harness_repair_attempts_total": [
            {"labels": {"stage": "verifier_repair"}, "value": 0.0}
        ],
    }
    if scenario == "fault-crash-resume":
        counters["factory_harness_fault_injections_total"] = [
            {
                "labels": {"fault": "crash_after_side_effect", "stage": "builder"},
                "value": 1.0,
            }
        ]
        counters["factory_harness_checkpoint_resumes_total"] = [
            {"labels": {"stage": "builder"}, "value": 2.0}
        ]
    elif scenario == "fault-duplicate-output":
        counters["factory_harness_fault_injections_total"] = [
            {"labels": {"fault": "duplicate_response", "stage": "builder"}, "value": 1.0}
        ]
        counters["factory_harness_duplicate_suppressions_total"] = [
            {"labels": {"stage": "builder", "tool": "write_file"}, "value": 7.0}
        ]
    elif scenario == "fault-flaky-tool":
        counters["factory_harness_fault_injections_total"] = [
            {"labels": {"fault": "transient_failure", "stage": "builder"}, "value": 1.0}
        ]
        counters["factory_harness_tool_calls_total"] = [
            {
                "labels": {"outcome": "error", "stage": "builder", "tool": "write_file"},
                "value": 1.0,
            },
            {
                "labels": {"outcome": "success", "stage": "builder", "tool": "write_file"},
                "value": 7.0,
            },
        ]
    return {
        "status": "completed",
        "overall": "pass",
        "gates": [[f"G{index}", "pass"] for index in range(1, 10)],
        "manual_edits": 0,
        "verification": {"status": "pass", "repair_attempts": 0, "stop_reason": None},
        "counters": counters,
    }


def _environment() -> dict[str, str]:
    return {
        "platform": "Linux-test-1",
        "machine": "x86_64",
        "python": "3.14.0",
        "workload": "ratchet-held-out-v1",
    }


def _baseline_document(
    *,
    environment: dict[str, str] | None = None,
    scenarios: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "schema_version": "1",
        "valid": True,
        "samples": 3,
        "environment": environment if environment is not None else _environment(),
        "scenarios": (
            scenarios
            if scenarios is not None
            else {
                "pingpong": {
                    "group": "pingpong",
                    "deterministic": {"overall": "pass", "gates": [["G1", "pass"]]},
                    "durations_s": [10.0, 11.0, 12.0],
                }
            }
        ),
    }


def _ok_report() -> RatchetReport:
    return RatchetReport(
        ok=True,
        findings=(),
        lesson_count=1,
        layer_counts={"harness": 1, "harness_memory": 1, "loop": 1, "graph": 1},
        boundary_counts={"verifier": 1, "evidence": 1, "approval": 1},
        regression_nodes=(),
        fixtures=("echo-chain", "fault-suite", "pingpong"),
    )


def _fake_run_documents(
    eval_module: Any, scenario: str
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any]]:
    base = _base_vector(scenario)
    harness_metrics = {
        family: {
            "type": "counter",
            "samples": [
                {
                    "labels": dict(sample["labels"]),
                    "name": family,
                    "value": sample["value"],
                }
                for sample in samples
            ],
        }
        for family, samples in base["counters"].items()
    }
    report = {
        "overall": "pass",
        "manual_edits": {"count": 0, "entries": []},
        "gates": _gates(),
    }
    verification = {"payload": {"status": "pass", "repair_attempts": 0, "stop_reason": None}}
    metrics = {"status": "completed", "harness_metrics": harness_metrics}
    vector = eval_module.deterministic_vector(report, verification["payload"], metrics)
    return report, verification, metrics, vector


def _install_fake_evaluation(
    monkeypatch: pytest.MonkeyPatch,
    eval_module: Any,
    *,
    metrics_status: str = "completed",
    resume_status: str = "completed",
) -> list[list[str]]:
    calls: list[list[str]] = []
    runs: dict[str, str] = {}
    state: dict[str, Any] = {"next_run": 0, "crashed": set()}
    scenario_by_script = {
        scenario.scripted_scenario: scenario.name for scenario in eval_module.SCENARIOS
    }

    def fake_cli(argv: list[str]) -> tuple[int, str, str]:
        calls.append(list(argv))
        if argv[0] == "run" and "--resume" not in argv:
            runs_dir = Path(os.environ["FACTORY_RUNS_DIR"])
            scenario_name = scenario_by_script[os.environ["FACTORY_SCENARIO"]]
            state["next_run"] += 1
            run_id = f"fake-run-{state['next_run']}"
            runs[run_id] = scenario_name
            run_dir = runs_dir / run_id
            run_dir.mkdir(parents=True, exist_ok=True)
            report, verification, metrics, _ = _fake_run_documents(eval_module, scenario_name)
            metrics["status"] = metrics_status
            (run_dir / "report.json").write_text(json.dumps(report), encoding="utf-8")
            (run_dir / "metrics.json").write_text(json.dumps(metrics), encoding="utf-8")
            verification_path = (
                run_dir / "artifacts" / "verifier_repair" / "verification_report.json"
            )
            verification_path.parent.mkdir(parents=True, exist_ok=True)
            verification_path.write_text(json.dumps(verification), encoding="utf-8")
            return 0, f"run_id: {run_id}\nstatus: paused_for_approval\n", ""
        if argv[0] == "approve":
            return 0, f"run_id: {argv[1]}\nstatus: approved_pending_builder\n", ""
        if argv[0] == "run" and "--resume" in argv:
            run_id = argv[-1]
            if runs[run_id] == "fault-crash-resume" and run_id not in state["crashed"]:
                state["crashed"].add(run_id)
                raise InjectedCrash()
            return 0, f"status: {resume_status}\n", ""
        raise AssertionError(argv)

    @contextlib.contextmanager
    def fake_broker() -> Generator[str]:
        yield "127.0.0.1:1"

    monkeypatch.setattr(eval_module, "_invoke_cli", fake_cli)
    monkeypatch.setattr(eval_module, "_kafka_broker", fake_broker)
    monkeypatch.setattr(eval_module, "_require_docker", lambda: None)
    monkeypatch.setattr(eval_module, "check_ratchet", lambda root: _ok_report())
    return calls


def test_deterministic_vector_includes_only_sorted_counters_and_round_trips() -> None:
    eval_module = _load_eval_module()
    report = {
        "overall": "pass",
        "manual_edits": {"count": 0, "entries": []},
        "gates": _gates(),
    }
    verification = {"status": "pass", "repair_attempts": 0, "stop_reason": None}
    metrics = {
        "status": "completed",
        "harness_metrics": {
            "factory_harness_tool_calls_total": {
                "type": "counter",
                "samples": [
                    {
                        "labels": {"tool": "write_file", "stage": "builder"},
                        "name": "factory_harness_tool_calls_total",
                        "value": 3.0,
                    },
                    {
                        "labels": {"stage": "builder", "tool": "read_file"},
                        "name": "factory_harness_tool_calls_total",
                        "value": 1.0,
                    },
                ],
            },
            "factory_harness_tool_call_duration_seconds": {
                "type": "histogram",
                "samples": [{"labels": {"le": "+Inf"}, "value": 0.5}],
            },
            "factory_harness_stage_duration_seconds": {
                "type": "gauge",
                "samples": [{"labels": {"stage": "builder"}, "value": 0.25}],
            },
            "factory_harness_limit_hits_total": {
                "type": "counter",
                "samples": [{"labels": {"limit": "max_iterations"}, "value": 0.0}],
            },
            "factory_harness_context_tokens": {
                "type": "gauge",
                "samples": [{"labels": {"stage": "builder"}, "value": 42.0}],
            },
        },
    }

    vector = eval_module.deterministic_vector(report, verification, metrics)

    assert vector["overall"] == "pass"
    assert vector["status"] == "completed"
    assert vector["gates"] == [[f"G{index}", "pass"] for index in range(1, 10)]
    assert vector["manual_edits"] == 0
    assert vector["verification"] == {
        "status": "pass",
        "repair_attempts": 0,
        "stop_reason": None,
    }
    assert set(vector["counters"]) == {
        "factory_harness_tool_calls_total",
        "factory_harness_limit_hits_total",
    }
    tool_calls = vector["counters"]["factory_harness_tool_calls_total"]
    assert [list(sample["labels"]) for sample in tool_calls] == [
        ["stage", "tool"],
        ["stage", "tool"],
    ]
    assert [sample["labels"] for sample in tool_calls] == [
        {"stage": "builder", "tool": "read_file"},
        {"stage": "builder", "tool": "write_file"},
    ]
    assert [sample["value"] for sample in tool_calls] == [1.0, 3.0]
    assert json.loads(json.dumps(vector)) == vector


@pytest.mark.parametrize("scenario", SCENARIOS)
def test_validate_vector_accepts_valid_vectors(scenario: str) -> None:
    eval_module = _load_eval_module()
    assert eval_module.validate_vector(scenario, _base_vector(scenario)) == []


@pytest.mark.parametrize(
    ("label", "mutate"),
    [
        ("overall", lambda vector: vector.__setitem__("overall", "fail")),
        ("gates", lambda vector: vector["gates"][3].__setitem__(1, "fail")),
        ("manual_edits", lambda vector: vector.__setitem__("manual_edits", 1)),
        (
            "repair_attempts",
            lambda vector: vector["verification"].__setitem__("repair_attempts", 1),
        ),
        (
            "verification_status",
            lambda vector: vector["verification"].__setitem__("status", "fail"),
        ),
        (
            "limit_hits",
            lambda vector: vector["counters"]["factory_harness_limit_hits_total"][0].__setitem__(
                "value", 1.0
            ),
        ),
    ],
)
def test_validate_vector_rejects_generic_invariants(label: str, mutate: Any) -> None:
    eval_module = _load_eval_module()
    vector = _base_vector("pingpong")
    mutate(vector)
    findings = eval_module.validate_vector("pingpong", vector)
    assert findings, label
    assert any("pingpong" in finding for finding in findings)


@pytest.mark.parametrize("zero", [False, 0.0])
def test_validate_vector_requires_integer_zero_for_edit_and_repair_counts(
    zero: bool | float,
) -> None:
    eval_module = _load_eval_module()
    vector = _base_vector()
    vector["manual_edits"] = zero
    vector["verification"]["repair_attempts"] = zero

    findings = eval_module.validate_vector("pingpong", vector)

    assert any("manual_edits" in finding for finding in findings)
    assert any("verification.repair_attempts" in finding for finding in findings)


@pytest.mark.parametrize(
    ("scenario", "family", "labels", "value", "expected_fragment"),
    [
        (
            "fault-crash-resume",
            "factory_harness_fault_injections_total",
            {"fault": "crash_after_side_effect", "stage": "builder"},
            0.0,
            "factory_harness_fault_injections_total",
        ),
        (
            "fault-crash-resume",
            "factory_harness_checkpoint_resumes_total",
            {"stage": "builder"},
            0.0,
            "factory_harness_checkpoint_resumes_total",
        ),
        (
            "fault-duplicate-output",
            "factory_harness_fault_injections_total",
            {"fault": "duplicate_response", "stage": "builder"},
            0.0,
            "factory_harness_fault_injections_total",
        ),
        (
            "fault-duplicate-output",
            "factory_harness_duplicate_suppressions_total",
            {"stage": "builder", "tool": "write_file"},
            6.0,
            "factory_harness_duplicate_suppressions_total",
        ),
        (
            "fault-flaky-tool",
            "factory_harness_fault_injections_total",
            {"fault": "transient_failure", "stage": "builder"},
            0.0,
            "factory_harness_fault_injections_total",
        ),
        (
            "fault-flaky-tool",
            "factory_harness_tool_calls_total",
            {"outcome": "error", "stage": "builder", "tool": "write_file"},
            2.0,
            "factory_harness_tool_calls_total",
        ),
        (
            "fault-flaky-tool",
            "factory_harness_tool_calls_total",
            {"outcome": "success", "stage": "builder", "tool": "write_file"},
            6.0,
            "factory_harness_tool_calls_total",
        ),
        (
            "pingpong",
            "factory_harness_repair_attempts_total",
            {"stage": "verifier_repair"},
            1.0,
            "factory_harness_repair_attempts_total",
        ),
        (
            "echo-chain",
            "factory_harness_repair_attempts_total",
            {"stage": "verifier_repair"},
            1.0,
            "factory_harness_repair_attempts_total",
        ),
    ],
)
def test_validate_vector_rejects_wrong_or_missing_expected_counters(
    scenario: str,
    family: str,
    labels: dict[str, str],
    value: float,
    expected_fragment: str,
) -> None:
    eval_module = _load_eval_module()
    vector = _base_vector(scenario)
    samples = vector["counters"].get(family)
    if samples is None:
        vector["counters"][family] = [{"labels": labels, "value": value}]
    else:
        matching = [sample for sample in samples if sample["labels"] == labels]
        if matching:
            matching[0]["value"] = value
        else:
            samples.append({"labels": labels, "value": value})
    findings = eval_module.validate_vector(scenario, vector)
    assert findings
    assert any(expected_fragment in finding for finding in findings)
    assert any(scenario in finding for finding in findings)


@pytest.mark.parametrize(
    ("scenario", "family", "labels"),
    [
        (
            "fault-crash-resume",
            "factory_harness_fault_injections_total",
            {"fault": "crash_after_side_effect", "stage": "builder"},
        ),
        (
            "fault-crash-resume",
            "factory_harness_checkpoint_resumes_total",
            {"stage": "builder"},
        ),
        (
            "fault-duplicate-output",
            "factory_harness_fault_injections_total",
            {"fault": "duplicate_response", "stage": "builder"},
        ),
        (
            "fault-duplicate-output",
            "factory_harness_duplicate_suppressions_total",
            {"stage": "builder", "tool": "write_file"},
        ),
        (
            "fault-flaky-tool",
            "factory_harness_fault_injections_total",
            {"fault": "transient_failure", "stage": "builder"},
        ),
        (
            "fault-flaky-tool",
            "factory_harness_tool_calls_total",
            {"outcome": "error", "stage": "builder", "tool": "write_file"},
        ),
        (
            "fault-flaky-tool",
            "factory_harness_tool_calls_total",
            {"outcome": "success", "stage": "builder", "tool": "write_file"},
        ),
        (
            "pingpong",
            "factory_harness_repair_attempts_total",
            {"stage": "verifier_repair"},
        ),
        (
            "echo-chain",
            "factory_harness_repair_attempts_total",
            {"stage": "verifier_repair"},
        ),
    ],
)
def test_validate_vector_rejects_missing_family_or_label(
    scenario: str, family: str, labels: dict[str, str]
) -> None:
    eval_module = _load_eval_module()
    vector = _base_vector(scenario)
    samples = vector["counters"].get(family)
    assert samples is not None
    vector["counters"][family] = [sample for sample in samples if sample["labels"] != labels]
    findings = eval_module.validate_vector(scenario, vector)
    assert findings
    assert any(family in finding for finding in findings)
    assert any(scenario in finding for finding in findings)


@pytest.mark.parametrize("scenario", SCENARIOS)
def test_validate_vector_requires_limit_hits_family_with_zero_samples(scenario: str) -> None:
    eval_module = _load_eval_module()

    missing = _base_vector(scenario)
    del missing["counters"]["factory_harness_limit_hits_total"]
    findings = eval_module.validate_vector(scenario, missing)
    assert any("factory_harness_limit_hits_total" in finding for finding in findings)
    assert any(scenario in finding for finding in findings)

    empty = _base_vector(scenario)
    empty["counters"]["factory_harness_limit_hits_total"] = []
    findings = eval_module.validate_vector(scenario, empty)
    assert any("factory_harness_limit_hits_total" in finding for finding in findings)
    assert any(scenario in finding for finding in findings)

    malformed = _base_vector(scenario)
    malformed["counters"]["factory_harness_limit_hits_total"].append("not-a-sample")
    findings = eval_module.validate_vector(scenario, malformed)
    assert any("factory_harness_limit_hits_total" in finding for finding in findings)
    assert any("sample" in finding or "malformed" in finding for finding in findings)

    bad_value = _base_vector(scenario)
    bad_value["counters"]["factory_harness_limit_hits_total"][0]["value"] = "zero"
    findings = eval_module.validate_vector(scenario, bad_value)
    assert any("factory_harness_limit_hits_total" in finding for finding in findings)

    malformed_labels = _base_vector(scenario)
    malformed_labels["counters"]["factory_harness_limit_hits_total"][0]["labels"] = {"limit": []}
    findings = eval_module.validate_vector(scenario, malformed_labels)
    assert any("factory_harness_limit_hits_total" in finding for finding in findings)
    assert any("label" in finding for finding in findings)
    assert any(scenario in finding for finding in findings)


@pytest.mark.parametrize(
    "labels",
    [
        {"limit": []},
        {"limit": {"nested": "value"}},
        {"limit": 1},
        {"limit": None},
        {"limit": True},
        {1: "max_iterations"},
    ],
)
def test_validate_vector_rejects_non_string_counter_labels(labels: dict[Any, Any]) -> None:
    eval_module = _load_eval_module()
    vector = _base_vector("pingpong")
    vector["counters"]["factory_harness_limit_hits_total"][0]["labels"] = labels
    findings = eval_module.validate_vector("pingpong", vector)
    assert any(
        "factory_harness_limit_hits_total" in finding and "label" in finding for finding in findings
    )

    vector = _base_vector("pingpong")
    vector["counters"]["factory_harness_repair_attempts_total"][0]["labels"] = labels
    findings = eval_module.validate_vector("pingpong", vector)
    assert any("label" in finding for finding in findings)


def test_deterministic_vector_preserves_malformed_counter_samples_for_validation() -> None:
    eval_module = _load_eval_module()
    report = {
        "overall": "pass",
        "manual_edits": {"count": 0, "entries": []},
        "gates": _gates(),
    }
    verification = {"status": "pass", "repair_attempts": 0, "stop_reason": None}
    metrics = {
        "harness_metrics": {
            "factory_harness_limit_hits_total": {
                "type": "counter",
                "samples": [
                    {"labels": {"limit": "max_iterations"}, "value": 0.0},
                    "not-a-sample",
                    {"labels": "not-a-mapping", "value": 0.0},
                ],
            },
            "factory_harness_repair_attempts_total": {
                "type": "counter",
                "samples": [{"labels": {"stage": "verifier_repair"}, "value": 0.0}],
            },
        }
    }
    vector = eval_module.deterministic_vector(report, verification, metrics)
    samples = vector["counters"]["factory_harness_limit_hits_total"]
    assert "not-a-sample" in samples
    assert {"labels": "not-a-mapping", "value": 0.0} in samples
    assert len(samples) == 3
    findings = eval_module.validate_vector("pingpong", vector)
    assert any("factory_harness_limit_hits_total" in finding for finding in findings)


class _CounterLabel(StrEnum):
    STAGE = "stage"
    VERIFIER_REPAIR = "verifier_repair"


@pytest.mark.parametrize("label_value", [_CounterLabel.VERIFIER_REPAIR, 42])
def test_deterministic_vector_round_trips_string_subclass_labels(
    label_value: _CounterLabel | int,
) -> None:
    eval_module = _load_eval_module()
    report, verification, metrics, _ = _fake_run_documents(eval_module, "pingpong")
    family = "factory_harness_repair_attempts_total"
    metrics["harness_metrics"][family]["samples"][0]["labels"] = {_CounterLabel.STAGE: label_value}

    vector = eval_module.deterministic_vector(report, verification["payload"], metrics)
    round_tripped = json.loads(json.dumps(vector, sort_keys=True, allow_nan=False))
    findings = eval_module.validate_vector("pingpong", round_tripped)
    if isinstance(label_value, StrEnum):
        assert findings == []
        assert round_tripped["counters"][family][0]["labels"] == {"stage": "verifier_repair"}
    else:
        assert any(family in finding and "malformed labels" in finding for finding in findings)
        assert round_tripped["counters"][family][0]["labels"] == {"stage": 42}


def test_deterministic_vector_preserves_colliding_normalized_labels() -> None:
    class DistinctLabel(str):
        __eq__ = object.__eq__
        __hash__ = object.__hash__

    eval_module = _load_eval_module()
    report, verification, metrics, _ = _fake_run_documents(eval_module, "pingpong")
    family = "factory_harness_repair_attempts_total"
    labels = {DistinctLabel("stage"): 42, "stage": "verifier_repair"}
    assert len(labels) == 2
    metrics["harness_metrics"][family]["samples"][0]["labels"] = labels

    vector = eval_module.deterministic_vector(report, verification["payload"], metrics)
    round_tripped = json.loads(json.dumps(vector, sort_keys=True, allow_nan=False))
    findings = eval_module.validate_vector("pingpong", round_tripped)

    assert any(family in finding and "malformed labels" in finding for finding in findings)


def _cyclic_list() -> list[Any]:
    value: list[Any] = []
    value.append(value)
    return value


def _cyclic_dict() -> dict[str, Any]:
    value: dict[str, Any] = {}
    value["self"] = value
    return value


def _deep_list() -> list[Any]:
    value: list[Any] = []
    for _ in range(1500):
        value = [value]
    return value


class _BrokenRepr:
    def __repr__(self) -> str:
        raise ValueError("no representation")


@pytest.mark.parametrize(
    "malformed_samples",
    [
        [
            {"labels": {1: "bad", "limit": "valid"}, "value": 0.0},
        ],
        [
            {"labels": {"limit": []}, "value": 0.0},
            {"labels": {"limit": None}, "value": 0.0},
            {"labels": {"limit": {"nested": ["value"]}}, "value": 0.0},
        ],
        [
            {"labels": {"limit": {"bad"}}, "value": 0.0},
            {"labels": {"limit": b"bytes"}, "value": 0.0},
        ],
        [
            "not-a-sample",
            42,
            None,
            {"not-a-set"},
            b"bytes",
            {"labels": "not-a-mapping", "value": 0.0},
            {"labels": {"limit": 1}, "value": 0.0},
        ],
        [{"labels": {"limit": _cyclic_list()}, "value": 0.0}],
        [{"labels": {"limit": _cyclic_dict()}, "value": 0.0}],
        [{"labels": {"limit": 10**4300}, "value": 0.0}],
        [{"labels": {"limit": "max_iterations"}, "value": 10**4300}],
        [10**4300],
        [{"labels": {"limit": _deep_list()}, "value": 0.0}],
        [{"labels": {"limit": _BrokenRepr()}, "value": 0.0}],
        [{"labels": b"bytes", "value": 0.0}],
        [{"labels": {"limit": "max_iterations"}, "value": float("inf")}],
    ],
    ids=[
        "mixed-keys",
        "nested-none-list-labels",
        "non-json-label-values",
        "non-dict-samples",
        "cyclic-list-label",
        "cyclic-dict-label",
        "oversized-int-label",
        "oversized-int-counter-value",
        "oversized-int-sample",
        "deeply-nested-label",
        "broken-repr-label",
        "non-json-label-mapping",
        "non-finite-counter-value",
    ],
)
def test_deterministic_vector_is_json_safe_for_malformed_samples(
    malformed_samples: list[Any],
) -> None:
    eval_module = _load_eval_module()
    report = {
        "overall": "pass",
        "manual_edits": {"count": 0, "entries": []},
        "gates": _gates(),
    }
    verification = {"status": "pass", "repair_attempts": 0, "stop_reason": None}
    metrics = {
        "harness_metrics": {
            "factory_harness_limit_hits_total": {
                "type": "counter",
                "samples": [
                    {"labels": {"limit": "max_iterations"}, "value": 0.0},
                    *malformed_samples,
                ],
            },
            "factory_harness_repair_attempts_total": {
                "type": "counter",
                "samples": [{"labels": {"stage": "verifier_repair"}, "value": 0.0}],
            },
        }
    }
    vector = eval_module.deterministic_vector(report, verification, metrics)
    serialized = json.dumps(vector, sort_keys=True, allow_nan=False)
    round_tripped = json.loads(serialized)
    samples = round_tripped["counters"]["factory_harness_limit_hits_total"]
    assert len(samples) == len(malformed_samples) + 1
    findings = eval_module.validate_vector("pingpong", round_tripped)
    assert any("factory_harness_limit_hits_total" in finding for finding in findings)
    assert any(
        "sample" in finding or "label" in finding or "value" in finding for finding in findings
    )


def test_compare_baseline_checks_deterministic_even_when_durations_are_invalid() -> None:
    eval_module = _load_eval_module()
    baseline = _baseline_document()

    drifted = copy.deepcopy(baseline)
    drifted["scenarios"]["pingpong"]["durations_s"] = [1.0, "bad"]
    drifted["scenarios"]["pingpong"]["deterministic"]["overall"] = "fail"
    findings = eval_module.compare_baseline(baseline, drifted)
    assert any("deterministic" in finding for finding in findings)
    assert any("durations_s" in finding for finding in findings)

    same = copy.deepcopy(baseline)
    same["scenarios"]["pingpong"]["durations_s"] = []
    findings = eval_module.compare_baseline(baseline, same)
    assert any("durations_s" in finding for finding in findings)
    assert not any("deterministic" in finding for finding in findings)


def test_compare_baseline_handles_huge_int_durations_and_checks_deterministic() -> None:
    eval_module = _load_eval_module()
    baseline = _baseline_document()

    drifted = copy.deepcopy(baseline)
    drifted["scenarios"]["pingpong"]["durations_s"] = [10**400, 11.0, 12.0]
    drifted["scenarios"]["pingpong"]["deterministic"]["overall"] = "fail"
    findings = eval_module.compare_baseline(baseline, drifted)
    assert any("durations_s" in finding for finding in findings)
    assert any("deterministic" in finding for finding in findings)

    same = copy.deepcopy(baseline)
    same["scenarios"]["pingpong"]["durations_s"] = [10**400, 11.0, 12.0]
    findings = eval_module.compare_baseline(baseline, same)
    assert any("durations_s" in finding for finding in findings)
    assert not any("deterministic" in finding for finding in findings)


def test_summarize_durations_reports_spread_and_rejects_invalid_input() -> None:
    eval_module = _load_eval_module()
    summary = eval_module.summarize_durations([1, 2, 3])
    assert summary == {
        "median": 2.0,
        "min": 1.0,
        "max": 3.0,
        "sigma": 1.0,
        "noise_floor_2sigma": 2.0,
    }
    constant = eval_module.summarize_durations([5, 5])
    assert constant["sigma"] == 0.0
    assert constant["noise_floor_2sigma"] == 0.0
    single = eval_module.summarize_durations([5.0])
    assert single == {
        "median": 5.0,
        "min": 5.0,
        "max": 5.0,
        "sigma": 0.0,
        "noise_floor_2sigma": 0.0,
    }
    with pytest.raises(ValueError):
        eval_module.summarize_durations([])
    for invalid in ([float("nan")], [1.0, float("inf")], [float("-inf")]):
        with pytest.raises(ValueError):
            eval_module.summarize_durations(invalid)
    with pytest.raises(ValueError, match="non-negative"):
        eval_module.summarize_durations([1.0, -1.0])


def test_environment_document_has_stable_non_empty_fields() -> None:
    eval_module = _load_eval_module()
    environment = eval_module.environment_document()
    assert set(environment) == {"platform", "machine", "python", "workload"}
    assert environment["workload"] == "ratchet-held-out-v1"
    assert all(isinstance(value, str) and value.strip() for value in environment.values())
    assert eval_module.environment_document() == environment


def test_compare_baseline_identical_documents_have_no_findings() -> None:
    eval_module = _load_eval_module()
    baseline = _baseline_document()
    current = copy.deepcopy(baseline)
    assert eval_module.compare_baseline(baseline, current) == []


def test_compare_baseline_rejects_capture_without_validity() -> None:
    eval_module = _load_eval_module()
    current = _baseline_document()
    legacy = copy.deepcopy(current)
    del legacy["valid"]

    findings = eval_module.compare_baseline(legacy, current)

    assert any("baseline" in finding and "valid" in finding for finding in findings)


def test_compare_baseline_rejects_deterministic_drift() -> None:
    eval_module = _load_eval_module()
    baseline = _baseline_document()
    current = copy.deepcopy(baseline)
    current["scenarios"]["pingpong"]["deterministic"]["overall"] = "fail"
    findings = eval_module.compare_baseline(baseline, current)
    assert findings
    assert any("pingpong" in finding and "deterministic" in finding for finding in findings)


@pytest.mark.parametrize(
    ("candidate_value", "expected_findings"),
    [
        (False, ["scenario pingpong: deterministic vector changed from baseline"]),
        (0.0, []),
    ],
)
def test_compare_baseline_distinguishes_nested_booleans_from_numbers(
    candidate_value: bool | float, expected_findings: list[str]
) -> None:
    eval_module = _load_eval_module()
    baseline = _baseline_document()
    baseline["scenarios"]["pingpong"]["deterministic"] = {"counter": [{"value": 0}]}
    current = copy.deepcopy(baseline)
    current["scenarios"]["pingpong"]["deterministic"]["counter"][0]["value"] = candidate_value

    assert eval_module.compare_baseline(baseline, current) == expected_findings


@pytest.mark.parametrize(
    ("leaf", "expected_findings"),
    [
        ("0", []),
        ("0.0", []),
        ("false", ["scenario pingpong: deterministic vector changed from baseline"]),
    ],
)
def test_compare_baseline_handles_deeply_nested_json(
    leaf: str, expected_findings: list[str]
) -> None:
    eval_module = _load_eval_module()
    baseline = _baseline_document()
    current = copy.deepcopy(baseline)
    prefix = '{"nested":' + "[" * 600
    suffix = "]" * 600 + "}"
    baseline["scenarios"]["pingpong"]["deterministic"] = json.loads(prefix + "0" + suffix)
    current["scenarios"]["pingpong"]["deterministic"] = json.loads(prefix + leaf + suffix)

    assert eval_module.compare_baseline(baseline, current) == expected_findings


def test_compare_baseline_reports_missing_and_extra_scenarios() -> None:
    eval_module = _load_eval_module()
    baseline = _baseline_document()
    baseline["scenarios"]["echo-chain"] = copy.deepcopy(baseline["scenarios"]["pingpong"])
    current = copy.deepcopy(baseline)
    del current["scenarios"]["echo-chain"]
    current["scenarios"]["extra-scenario"] = copy.deepcopy(baseline["scenarios"]["pingpong"])
    findings = eval_module.compare_baseline(baseline, current)
    joined = "\n".join(findings)
    assert "echo-chain" in joined
    assert "extra-scenario" in joined


@pytest.mark.parametrize(
    "entry",
    [
        {"deterministic": {"overall": "pass"}},
        {"durations_s": [1.0, 2.0]},
        {"deterministic": "bad", "durations_s": [1.0, 2.0]},
        {"deterministic": {"overall": "pass"}, "durations_s": "bad"},
        {"deterministic": {"overall": "pass"}, "durations_s": []},
        {"deterministic": {"overall": "pass"}, "durations_s": [1.0, "bad"]},
        {"deterministic": {"overall": "pass"}, "durations_s": [1.0, float("inf")]},
        "not-an-object",
    ],
)
def test_compare_baseline_reports_broken_scenario_entries(entry: Any) -> None:
    eval_module = _load_eval_module()
    baseline = _baseline_document()
    current = copy.deepcopy(baseline)
    current["scenarios"]["pingpong"] = entry
    findings = eval_module.compare_baseline(baseline, current)
    assert findings
    assert any("pingpong" in finding for finding in findings)


@pytest.mark.parametrize("side", ["baseline", "current"])
def test_compare_baseline_rejects_negative_durations_without_a_timing_verdict(side: str) -> None:
    eval_module = _load_eval_module()
    baseline = _baseline_document()
    current = copy.deepcopy(baseline)
    invalid = baseline if side == "baseline" else current
    invalid["scenarios"]["pingpong"]["durations_s"] = [-1.0, -1.0, -1.0]

    findings = eval_module.compare_baseline(baseline, current)

    assert findings == [f"{side} scenario pingpong: durations_s[0] must be non-negative"]
    assert eval_module.baseline_notes(baseline, current) == []


def test_compare_baseline_wall_comparison_noise_handling() -> None:
    eval_module = _load_eval_module()
    baseline = _baseline_document()

    within = copy.deepcopy(baseline)
    within["scenarios"]["pingpong"]["durations_s"] = [10.5, 11.5, 12.5]
    assert eval_module.compare_baseline(baseline, within) == []

    slower = copy.deepcopy(baseline)
    slower["scenarios"]["pingpong"]["durations_s"] = [20.0, 21.0, 22.0]
    slowdown_findings = eval_module.compare_baseline(baseline, slower)
    assert slowdown_findings
    assert any(
        "pingpong" in finding and ("wall" in finding.lower() or "regression" in finding.lower())
        for finding in slowdown_findings
    )

    faster = copy.deepcopy(baseline)
    faster["scenarios"]["pingpong"]["durations_s"] = [1.0, 2.0, 3.0]
    assert eval_module.compare_baseline(baseline, faster) == []

    fewer_samples = copy.deepcopy(baseline)
    fewer_samples["scenarios"]["pingpong"]["durations_s"] = [20.0]
    assert eval_module.compare_baseline(baseline, fewer_samples) == []


@pytest.mark.parametrize(
    ("durations", "expected_notes"),
    [
        ([1.0, 2.0, 3.0], ["faster than baseline beyond noise floor; informational only"]),
        ([20.0], ["insufficient samples for noise comparison"]),
        ([10.5, 11.5, 12.5], []),
        ([20.0, 21.0, 22.0], []),
    ],
)
def test_baseline_notes_report_only_informational_timing_outcomes(
    durations: list[float], expected_notes: list[str]
) -> None:
    eval_module = _load_eval_module()
    baseline = _baseline_document()
    current = copy.deepcopy(baseline)
    current["scenarios"]["pingpong"]["durations_s"] = durations

    assert eval_module.baseline_notes(baseline, current) == [
        f"scenario pingpong: {note}" for note in expected_notes
    ]


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("valid", False),
        ("schema_version", "2"),
        ("environment", {**_environment(), "platform": "DifferentPlatform-1"}),
        ("scenarios", {"pingpong": {"deterministic": None, "durations_s": [1.0]}}),
    ],
)
def test_baseline_notes_skip_invalid_or_incompatible_documents(field: str, value: Any) -> None:
    eval_module = _load_eval_module()
    baseline = _baseline_document()
    current = copy.deepcopy(baseline)
    current["scenarios"]["pingpong"]["durations_s"] = [1.0]
    current[field] = value

    assert eval_module.baseline_notes(baseline, current) == []


def test_compare_baseline_mismatched_environment_skips_wall_regression() -> None:
    eval_module = _load_eval_module()
    baseline = _baseline_document()
    other_environment = _environment()
    other_environment["platform"] = "DifferentPlatform-1"
    current = _baseline_document(environment=other_environment)
    current["scenarios"]["pingpong"]["durations_s"] = [20.0, 21.0, 22.0]
    findings = eval_module.compare_baseline(baseline, current)
    assert len(findings) == 1
    assert "incompatible" in findings[0]
    assert "environment" in findings[0]
    assert not any(
        "wall" in finding.lower() or "regression" in finding.lower() for finding in findings
    )


def test_compare_baseline_rejects_malformed_documents() -> None:
    eval_module = _load_eval_module()
    baseline = _baseline_document()
    current = copy.deepcopy(baseline)
    current["schema_version"] = "2"
    findings = eval_module.compare_baseline(baseline, current)
    assert any("schema_version" in finding for finding in findings)

    current = copy.deepcopy(baseline)
    current["environment"].pop("platform")
    current["environment"]["workload"] = "other-workload"
    findings = eval_module.compare_baseline(baseline, current)
    joined = "\n".join(findings)
    assert "environment.platform" in joined
    assert "environment.workload" in joined

    current = copy.deepcopy(baseline)
    current["scenarios"] = []
    findings = eval_module.compare_baseline(baseline, current)
    assert any("scenarios" in finding for finding in findings)

    findings = eval_module.compare_baseline("not-a-document", baseline)
    assert any("baseline" in finding for finding in findings)


def test_main_rejects_non_positive_samples_before_touching_docker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    eval_module = _load_eval_module()
    called: list[bool] = []
    monkeypatch.setattr(eval_module, "_require_docker", lambda: called.append(True))
    with pytest.raises(SystemExit) as excinfo:
        eval_module.main(["--samples", "0"])
    assert excinfo.value.code != 0
    assert called == []


@pytest.mark.parametrize(
    ("metrics_status", "resume_status", "expected"),
    [
        ("running", "completed", "metrics.json status"),
        ("completed", "running", "resume CLI status"),
    ],
)
def test_evaluation_rejects_nonterminal_status_with_green_artifacts(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    metrics_status: str,
    resume_status: str,
    expected: str,
) -> None:
    eval_module = _load_eval_module()
    _install_fake_evaluation(
        monkeypatch, eval_module, metrics_status=metrics_status, resume_status=resume_status
    )

    assert eval_module.main(["--samples", "1"]) == 1
    error = capsys.readouterr().err
    assert expected in error
    assert "'running'" in error and "'completed'" in error


@pytest.mark.parametrize(
    ("first_reason", "second_reason"),
    [(None, "drift"), (False, 0)],
    ids=["changed-reason", "false-vs-zero"],
)
def test_drifted_capture_cannot_be_used_as_baseline(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    first_reason: Any,
    second_reason: Any,
) -> None:
    eval_module = _load_eval_module()
    _install_fake_evaluation(monkeypatch, eval_module)
    run_sample = eval_module._run_sample
    drift = True

    def sample(repo_root: Path, scenario: Any, *, runs_dir: Path) -> Any:
        result = run_sample(repo_root, scenario, runs_dir=runs_dir)
        result.duration_s = 1.0
        if drift and scenario.name == "pingpong":
            stop_reason = second_reason if "sample-2" in runs_dir.parts else first_reason
            result.deterministic["verification"]["stop_reason"] = stop_reason
        return result

    monkeypatch.setattr(eval_module, "_run_sample", sample)
    rejected = tmp_path / "rejected.json"
    clean = tmp_path / "clean.json"
    assert eval_module.main(["--samples", "2", "--json-out", str(rejected)]) == 1
    captured = capsys.readouterr()
    assert "pingpong: deterministic vector drifted in sample 2" in captured.err
    assert "summary pingpong: deterministic outcomes identical in 1/2 samples" in captured.out
    drift = False
    assert eval_module.main(["--samples", "2", "--json-out", str(clean)]) == 0

    current = json.loads(clean.read_text())
    invalid = json.loads(rejected.read_text())
    findings = eval_module.compare_baseline(invalid, current)
    assert invalid["valid"] is False
    assert any("baseline" in finding and "valid" in finding for finding in findings)
    assert current["valid"] is True
    assert eval_module.compare_baseline(current, current) == []


def test_evaluation_prints_baseline_notes_and_keeps_capture_valid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    eval_module = _load_eval_module()
    _install_fake_evaluation(monkeypatch, eval_module)
    baseline = tmp_path / "baseline.json"
    current = tmp_path / "current.json"
    assert eval_module.main(["--samples", "1", "--json-out", str(baseline)]) == 0
    capsys.readouterr()

    assert (
        eval_module.main(
            ["--samples", "1", "--baseline", str(baseline), "--json-out", str(current)]
        )
        == 0
    )
    assert (
        "baseline note: scenario pingpong: insufficient samples for noise comparison"
        in capsys.readouterr().out
    )
    assert json.loads(current.read_text(encoding="utf-8"))["valid"] is True


def test_main_rejects_same_json_out_and_baseline_file_aliases(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    eval_module = _load_eval_module()
    monkeypatch.setattr(eval_module, "check_ratchet", lambda root: _ok_report())
    docker_calls: list[bool] = []
    monkeypatch.setattr(eval_module, "_require_docker", lambda: docker_calls.append(True))

    def unexpected_evaluation(*args: Any, **kwargs: Any) -> list[str]:
        raise AssertionError("evaluation must not run for aliased output paths")

    monkeypatch.setattr(eval_module, "_run_evaluation", unexpected_evaluation)
    target = tmp_path / "eval.json"
    original = '{"schema_version": "1", "sentinel": true}\n'
    target.write_text(original, encoding="utf-8")

    code = eval_module.main(
        [
            "--repo-root",
            str(REPO_ROOT),
            "--json-out",
            str(target),
            "--baseline",
            str(tmp_path / "." / target.name),
        ]
    )
    captured = capsys.readouterr()
    assert code == 1
    assert docker_calls == []
    assert "same" in captured.err.lower()
    assert target.read_text(encoding="utf-8") == original

    alias = tmp_path / "alias.json"
    os.link(target, alias)
    code = eval_module.main(
        [
            "--repo-root",
            str(REPO_ROOT),
            "--json-out",
            str(alias),
            "--baseline",
            str(target),
        ]
    )
    captured = capsys.readouterr()
    assert code == 1
    assert docker_calls == []
    assert "same" in captured.err.lower()
    assert target.read_text(encoding="utf-8") == original


def test_main_anchors_relative_paths_from_caller_cwd_before_chdir(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    eval_module = _load_eval_module()
    calls = _install_fake_evaluation(monkeypatch, eval_module)
    monkeypatch.chdir(tmp_path)
    baseline = tmp_path / "baseline.json"
    baseline.write_text("not-json", encoding="utf-8")

    code = eval_module.main(
        [
            "--repo-root",
            str(REPO_ROOT),
            "--samples",
            "1",
            "--json-out",
            "artifacts/current.json",
            "--baseline",
            "baseline.json",
        ]
    )
    captured = capsys.readouterr()
    assert code == 1
    assert calls
    assert (tmp_path / "artifacts" / "current.json").is_file()
    assert json.loads((tmp_path / "artifacts" / "current.json").read_text())["valid"] is False
    assert not (REPO_ROOT / "artifacts" / "current.json").exists()
    assert str(baseline.resolve()) in captured.err
    assert baseline.read_text(encoding="utf-8") == "not-json"
    assert Path.cwd() == tmp_path


def test_main_checks_ratchet_before_docker(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    eval_module = _load_eval_module()
    report = RatchetReport(
        ok=False,
        findings=("broken ledger",),
        lesson_count=0,
        layer_counts={"harness": 0},
        boundary_counts={},
        regression_nodes=(),
        fixtures=(),
    )
    monkeypatch.setattr(eval_module, "check_ratchet", lambda root: report)

    def fail_docker() -> None:
        raise AssertionError("docker must not be checked when the ratchet fails")

    monkeypatch.setattr(eval_module, "_require_docker", fail_docker)
    code = eval_module.main(["--repo-root", str(REPO_ROOT)])
    captured = capsys.readouterr()
    assert code == 1
    assert "broken ledger" in captured.err
