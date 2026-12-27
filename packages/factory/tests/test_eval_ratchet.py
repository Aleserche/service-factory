from __future__ import annotations

import copy
import importlib.util
import json
import sys
from typing import Any

import pytest
from build_helpers import REPO_ROOT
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


def test_deterministic_vector_includes_only_sorted_counters_and_round_trips() -> None:
    eval_module = _load_eval_module()
    report = {
        "overall": "pass",
        "manual_edits": {"count": 0, "entries": []},
        "gates": _gates(),
    }
    verification = {"status": "pass", "repair_attempts": 0, "stop_reason": None}
    metrics = {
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
        }
    }

    vector = eval_module.deterministic_vector(report, verification, metrics)

    assert vector["overall"] == "pass"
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


def test_compare_baseline_rejects_deterministic_drift() -> None:
    eval_module = _load_eval_module()
    baseline = _baseline_document()
    current = copy.deepcopy(baseline)
    current["scenarios"]["pingpong"]["deterministic"]["overall"] = "fail"
    findings = eval_module.compare_baseline(baseline, current)
    assert findings
    assert any("pingpong" in finding and "deterministic" in finding for finding in findings)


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
