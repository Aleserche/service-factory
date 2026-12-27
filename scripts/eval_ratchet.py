#!/usr/bin/env python3
"""Noise-aware held-out ratchet evaluation over scripted CLI runs."""

from __future__ import annotations

import argparse
import json
import math
import os
import platform
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NoReturn

_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

import factory_harness.faults.controller as faults_controller_module  # noqa: E402
from demo import _invoke_cli, _kafka_broker, _run_id_from  # noqa: E402
from factory_harness.faults import InjectedCrash  # noqa: E402
from service_factory.ratchet import (  # noqa: E402
    BOUNDARIES,
    LAYERS,
    RatchetReport,
    check_ratchet,
    compare_metric_samples,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
SCHEMA_VERSION = "1"
WORKLOAD = "ratchet-held-out-v1"
_ENV_PREFIXES_TO_CLEAR = ("FACTORY_", "KAFKA_", "DEMO_")
_EXPECTED_GATES = [[f"G{index}", "pass"] for index in range(1, 10)]
_MAX_METRIC_JSON_DEPTH = 16


def _as_finite_float(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        converted = float(value)
    except OverflowError, TypeError, ValueError:
        return None
    if not math.isfinite(converted):
        return None
    return converted


def _json_safe(value: Any, ancestors: frozenset[int] = frozenset()) -> Any:
    """Keep malformed metric evidence representable and invalid after JSON encoding."""
    value_type = type(value)
    if value is None or value_type is bool:
        return value
    if issubclass(value_type, str):
        # Read the underlying string without calling subclass overrides.
        return str.__str__(value)
    if value_type is int or value_type is float:
        # Counters must fit in a finite float. This also rules out integers that
        # exceed Python's decimal conversion limit when encoding or decoding JSON.
        if _as_finite_float(value) is not None:
            return value
        return {"__unserializable__": ["non-finite or overflowing number"]}
    if id(value) in ancestors:
        return {"__unserializable__": ["cyclic container"]}
    if len(ancestors) >= _MAX_METRIC_JSON_DEPTH:
        return {"__unserializable__": ["excessive nesting"]}
    if value_type is dict:
        child_ancestors = ancestors | {id(value)}
        items = value.items()
        if all(issubclass(type(key), str) for key, _ in items):
            string_items = [(str.__str__(key), item) for key, item in items]
            if len({key for key, _ in string_items}) == len(string_items):
                return {
                    key: _json_safe(item, child_ancestors)
                    for key, item in sorted(string_items, key=lambda pair: pair[0])
                }
        # Keep every item if the keys cannot be represented as a JSON object.
        pairs = [
            [_json_safe(key, child_ancestors), _json_safe(item, child_ancestors)]
            for key, item in items
        ]
        pairs.sort(key=lambda pair: json.dumps(pair, sort_keys=True, separators=(",", ":")))
        return pairs
    if value_type is list or value_type is tuple:
        child_ancestors = ancestors | {id(value)}
        return [_json_safe(item, child_ancestors) for item in value]
    # A non-string marker value also keeps the marker invalid as a label mapping.
    return {"__unserializable__": ["unsupported type"]}


class EvalError(RuntimeError):
    """Raised when the held-out evaluation cannot complete."""


@dataclass(frozen=True)
class Scenario:
    name: str
    group: str
    spec_folder: str
    scripted_scenario: str
    crash_first_resume: bool = False


SCENARIOS: tuple[Scenario, ...] = (
    Scenario("pingpong", "pingpong", "specs/pingpong", "default"),
    Scenario("echo-chain", "echo-chain", "specs/echo-chain", "echo-chain"),
    Scenario(
        "fault-crash-resume",
        "fault-suite",
        "specs/pingpong",
        "fault-crash-resume",
        crash_first_resume=True,
    ),
    Scenario(
        "fault-duplicate-output",
        "fault-suite",
        "specs/pingpong",
        "fault-duplicate-output",
    ),
    Scenario(
        "fault-flaky-tool",
        "fault-suite",
        "specs/pingpong",
        "fault-flaky-tool",
    ),
)


@dataclass
class SampleResult:
    scenario: Scenario
    deterministic: dict[str, Any]
    duration_s: float
    findings: list[str]

    @property
    def passed(self) -> bool:
        return not self.findings


def _run_id_from_output(output: str) -> str:
    return _run_id_from(output)


def deterministic_vector(
    report: dict[str, Any],
    verification: dict[str, Any],
    metrics: dict[str, Any],
) -> dict[str, Any]:
    gates: list[list[Any]] = []
    raw_gates = report.get("gates")
    if isinstance(raw_gates, list):
        for gate in raw_gates:
            if isinstance(gate, dict):
                gates.append([gate.get("gate_id"), gate.get("status")])
    manual = report.get("manual_edits")
    manual_edits = manual.get("count") if isinstance(manual, dict) else manual

    counters: dict[str, list[Any]] = {}
    harness_metrics = metrics.get("harness_metrics")
    if isinstance(harness_metrics, dict):
        for family_name, family in harness_metrics.items():
            if not isinstance(family, dict) or family.get("type") != "counter":
                continue
            if str(family_name).endswith("_duration_seconds"):
                continue
            samples: list[Any] = []
            raw_samples = family.get("samples")
            if isinstance(raw_samples, list):
                for sample in raw_samples:
                    safe_sample = _json_safe(sample)
                    if isinstance(safe_sample, dict):
                        labels = safe_sample.get("labels")
                        if isinstance(labels, dict) and all(
                            isinstance(value, str) for value in labels.values()
                        ):
                            safe_sample = {"labels": labels, "value": safe_sample.get("value")}
                    samples.append(safe_sample)
            samples.sort(key=lambda item: json.dumps(item, sort_keys=True, separators=(",", ":")))
            counters[str(family_name)] = samples

    return {
        "status": metrics.get("status"),
        "overall": report.get("overall"),
        "gates": gates,
        "manual_edits": manual_edits,
        "verification": {
            "status": verification.get("status"),
            "repair_attempts": verification.get("repair_attempts"),
            "stop_reason": verification.get("stop_reason"),
        },
        "counters": counters,
    }


def _lookup_counter(
    vector: dict[str, Any],
    family: str,
    labels: dict[str, str],
) -> tuple[float | None, str | None]:
    counters = vector.get("counters")
    if not isinstance(counters, dict):
        return None, f"counter section is missing or malformed (expected {family} {labels})"
    samples = counters.get(family)
    if not isinstance(samples, list):
        return None, f"missing counter family {family} with labels {labels}"
    matches = [
        sample for sample in samples if isinstance(sample, dict) and sample.get("labels") == labels
    ]
    if not matches:
        return None, f"missing counter sample {family} with labels {labels}"
    if len(matches) > 1:
        return None, f"duplicate counter samples for {family} with labels {labels}"
    value = matches[0].get("value")
    converted = _as_finite_float(value)
    if converted is None:
        return None, f"counter {family} {labels} has invalid value {value!r}"
    return converted, None


def _expect_counter(
    scenario: str,
    vector: dict[str, Any],
    family: str,
    labels: dict[str, str],
    expected: float,
    *,
    minimum: bool = False,
) -> list[str]:
    value, error = _lookup_counter(vector, family, labels)
    if error is not None:
        return [f"{scenario}: {error}"]
    assert value is not None
    if minimum:
        if value < expected:
            return [f"{scenario}: counter {family} {labels} is {value:g}, expected >= {expected:g}"]
        return []
    if value != expected:
        return [f"{scenario}: counter {family} {labels} is {value:g}, expected {expected:g}"]
    return []


_SCENARIO_EXPECTATIONS: dict[str, list[tuple[str, dict[str, str], float, bool]]] = {
    "fault-crash-resume": [
        (
            "factory_harness_fault_injections_total",
            {"stage": "builder", "fault": "crash_after_side_effect"},
            1.0,
            True,
        ),
        (
            "factory_harness_checkpoint_resumes_total",
            {"stage": "builder"},
            1.0,
            True,
        ),
    ],
    "fault-duplicate-output": [
        (
            "factory_harness_fault_injections_total",
            {"stage": "builder", "fault": "duplicate_response"},
            1.0,
            False,
        ),
        (
            "factory_harness_duplicate_suppressions_total",
            {"stage": "builder", "tool": "write_file"},
            7.0,
            False,
        ),
    ],
    "fault-flaky-tool": [
        (
            "factory_harness_fault_injections_total",
            {"stage": "builder", "fault": "transient_failure"},
            1.0,
            False,
        ),
        (
            "factory_harness_tool_calls_total",
            {"stage": "builder", "tool": "write_file", "outcome": "error"},
            1.0,
            False,
        ),
        (
            "factory_harness_tool_calls_total",
            {"stage": "builder", "tool": "write_file", "outcome": "success"},
            7.0,
            False,
        ),
    ],
    "pingpong": [
        (
            "factory_harness_repair_attempts_total",
            {"stage": "verifier_repair"},
            0.0,
            False,
        ),
    ],
    "echo-chain": [
        (
            "factory_harness_repair_attempts_total",
            {"stage": "verifier_repair"},
            0.0,
            False,
        ),
    ],
}


def _validate_counter_samples(scenario: str, counters: dict[str, Any]) -> list[str]:
    findings: list[str] = []
    for family_name in sorted(counters, key=str):
        samples = counters[family_name]
        if not isinstance(samples, list):
            findings.append(f"{scenario}: counter family {family_name} must be a list of samples")
            continue
        for index, sample in enumerate(samples):
            if not isinstance(sample, dict):
                findings.append(
                    f"{scenario}: counter family {family_name} has malformed "
                    f"non-object sample at index {index}"
                )
                continue
            labels = sample.get("labels")
            if not isinstance(labels, dict) or not all(
                isinstance(key, str) and isinstance(label_value, str)
                for key, label_value in labels.items()
            ):
                findings.append(
                    f"{scenario}: counter family {family_name} sample at index {index} "
                    "has malformed labels"
                )
            value = sample.get("value")
            if _as_finite_float(value) is None:
                findings.append(
                    f"{scenario}: counter family {family_name} sample at index {index} "
                    f"has invalid value {value!r}"
                )
    return findings


def validate_vector(scenario: str, vector: dict[str, Any]) -> list[str]:
    if not isinstance(vector, dict):
        return [f"{scenario}: deterministic vector must be an object"]
    findings: list[str] = []
    run_status = vector.get("status")
    if run_status != "completed":
        findings.append(f"{scenario}: metrics.json status is {run_status!r}, expected 'completed'")
    overall = vector.get("overall")
    if overall != "pass":
        findings.append(f"{scenario}: overall is {overall!r}, expected 'pass'")
    gates = vector.get("gates")
    if gates != _EXPECTED_GATES:
        findings.append(f"{scenario}: gates are {gates!r}, expected all G1-G9 pass")
    manual_edits = vector.get("manual_edits")
    if type(manual_edits) is not int or manual_edits != 0:
        findings.append(f"{scenario}: manual_edits is {manual_edits!r}, expected integer 0")
    verification = vector.get("verification")
    if not isinstance(verification, dict):
        findings.append(f"{scenario}: verification section is missing or malformed")
    else:
        status = verification.get("status")
        if status != "pass":
            findings.append(f"{scenario}: verification.status is {status!r}, expected 'pass'")
        repair_attempts = verification.get("repair_attempts")
        if type(repair_attempts) is not int or repair_attempts != 0:
            findings.append(
                f"{scenario}: verification.repair_attempts is {repair_attempts!r}, "
                "expected integer 0"
            )

    counters = vector.get("counters")
    if not isinstance(counters, dict):
        findings.append(
            f"{scenario}: counters section is missing or malformed; "
            "missing required counter family factory_harness_limit_hits_total"
        )
    else:
        findings.extend(_validate_counter_samples(scenario, counters))
        if "factory_harness_limit_hits_total" not in counters:
            findings.append(
                f"{scenario}: missing required counter family factory_harness_limit_hits_total"
            )
        else:
            limit_samples = counters.get("factory_harness_limit_hits_total")
            if not isinstance(limit_samples, list) or not limit_samples:
                findings.append(
                    f"{scenario}: counter family factory_harness_limit_hits_total "
                    "must be a non-empty list of zero-valued samples"
                )
            else:
                for sample in limit_samples:
                    if not isinstance(sample, dict):
                        continue
                    value = sample.get("value")
                    converted = _as_finite_float(value)
                    if converted is None or converted != 0.0:
                        findings.append(
                            f"{scenario}: factory_harness_limit_hits_total "
                            f"{sample.get('labels')} value is {value!r}, expected 0"
                        )

    expectations = _SCENARIO_EXPECTATIONS.get(scenario)
    if expectations is None:
        findings.append(f"{scenario}: unknown scenario")
    else:
        for family, labels, expected, minimum in expectations:
            findings.extend(
                _expect_counter(
                    scenario,
                    vector,
                    family,
                    labels,
                    expected,
                    minimum=minimum,
                )
            )
    return findings


def summarize_durations(values: Sequence[float]) -> dict[str, float]:
    try:
        samples = [float(value) for value in values]
    except (OverflowError, TypeError, ValueError) as exc:
        raise ValueError("duration samples must be finite numbers") from exc
    if not samples:
        raise ValueError("duration samples must be non-empty")
    if any(not math.isfinite(sample) for sample in samples):
        raise ValueError("duration samples must be finite")
    if any(sample < 0 for sample in samples):
        raise ValueError("duration samples must be non-negative")
    sigma = float(statistics.stdev(samples)) if len(samples) >= 2 else 0.0
    return {
        "median": float(statistics.median(samples)),
        "min": float(min(samples)),
        "max": float(max(samples)),
        "sigma": sigma,
        "noise_floor_2sigma": 2.0 * sigma,
    }


def environment_document() -> dict[str, str]:
    return {
        "platform": platform.platform(),
        "machine": platform.machine(),
        "python": platform.python_version(),
        "workload": WORKLOAD,
    }


def _validate_environment(environment: Any, label: str) -> tuple[list[str], bool]:
    if not isinstance(environment, dict):
        return [f"{label}: environment must be an object"], False
    findings: list[str] = []
    valid = True
    for key in ("platform", "machine", "python"):
        value = environment.get(key)
        if not isinstance(value, str) or not value.strip():
            findings.append(f"{label}: environment.{key} must be a non-empty string")
            valid = False
    if environment.get("workload") != WORKLOAD:
        findings.append(
            f"{label}: environment.workload must be {WORKLOAD!r}, "
            f"got {environment.get('workload')!r}"
        )
        valid = False
    return findings, valid


def _validate_document(
    document: Any,
    label: str,
) -> tuple[list[str], Any, bool, dict[str, Any] | None]:
    if not isinstance(document, dict):
        return [f"{label}: document must be a JSON object"], None, False, None
    if document.get("valid") is not True:
        return (
            [f"{label}: evaluation is invalid or lacks a validity record (requires valid=true)"],
            None,
            False,
            None,
        )
    findings: list[str] = []
    if document.get("schema_version") != SCHEMA_VERSION:
        findings.append(
            f"{label}: schema_version must be {SCHEMA_VERSION!r}, "
            f"got {document.get('schema_version')!r}"
        )
    env_findings, env_valid = _validate_environment(document.get("environment"), label)
    findings.extend(env_findings)
    scenarios = document.get("scenarios")
    if not isinstance(scenarios, dict):
        findings.append(f"{label}: scenarios must be an object")
        scenarios = None
    return findings, document.get("environment"), env_valid, scenarios


def _validate_scenario_entry(
    entry: Any, label: str
) -> tuple[list[str], dict[str, Any] | None, list[float] | None]:
    if not isinstance(entry, dict):
        return [f"{label}: must be an object"], None, None
    findings: list[str] = []
    deterministic = entry.get("deterministic")
    if not isinstance(deterministic, dict):
        findings.append(f"{label}: deterministic must be an object")
        deterministic = None
    durations = entry.get("durations_s")
    valid_durations: list[float] | None = None
    if not isinstance(durations, list):
        findings.append(f"{label}: durations_s must be a list of numbers")
    elif not durations:
        findings.append(f"{label}: durations_s must be non-empty")
    else:
        parsed: list[float] = []
        for index, value in enumerate(durations):
            converted = _as_finite_float(value)
            if converted is None:
                findings.append(f"{label}: durations_s[{index}] must be a finite number")
                break
            if converted < 0:
                findings.append(f"{label}: durations_s[{index}] must be non-negative")
                break
            parsed.append(converted)
        else:
            valid_durations = parsed
    return findings, deterministic, valid_durations


def _strict_json_equal(left: Any, right: Any) -> bool:
    """Compare JSON values iteratively, with booleans distinct from numbers."""
    pending = [(left, right)]
    while pending:
        left, right = pending.pop()
        left_type, right_type = type(left), type(right)
        if left_type is not right_type and not (
            left_type in (int, float) and right_type in (int, float)
        ):
            return False

        if left_type is dict:
            if left.keys() != right.keys():
                return False
            pending.extend((left[key], right[key]) for key in left)
        elif left_type is list:
            if len(left) != len(right):
                return False
            pending.extend(zip(left, right, strict=True))
        elif left_type not in (int, float, str, bool, type(None)) or left != right:
            return False
    return True


def _compare_baseline(
    baseline: dict[str, Any],
    current: dict[str, Any],
) -> tuple[list[str], list[str]]:
    findings: list[str] = []
    notes: list[str] = []
    base_findings, base_env, base_env_valid, base_scenarios = _validate_document(
        baseline, "baseline"
    )
    curr_findings, curr_env, curr_env_valid, curr_scenarios = _validate_document(current, "current")
    findings.extend(base_findings)
    findings.extend(curr_findings)
    if base_scenarios is None or curr_scenarios is None:
        return findings, notes

    base_names = set(base_scenarios)
    curr_names = set(curr_scenarios)
    for name in sorted(base_names - curr_names):
        findings.append(f"scenario {name}: missing from current document")
    for name in sorted(curr_names - base_names):
        findings.append(f"scenario {name}: missing from baseline document")

    documents_valid = not findings
    timing_entries: list[tuple[str, list[float], list[float]]] = []
    for name in sorted(base_names & curr_names):
        base_entry = base_scenarios[name]
        curr_entry = curr_scenarios[name]
        base_entry_findings, base_deterministic, base_durations = _validate_scenario_entry(
            base_entry, f"baseline scenario {name}"
        )
        curr_entry_findings, curr_deterministic, curr_durations = _validate_scenario_entry(
            curr_entry, f"current scenario {name}"
        )
        findings.extend(base_entry_findings)
        findings.extend(curr_entry_findings)
        if base_entry_findings or curr_entry_findings:
            documents_valid = False
        if (
            base_deterministic is not None
            and curr_deterministic is not None
            and not _strict_json_equal(base_deterministic, curr_deterministic)
        ):
            findings.append(f"scenario {name}: deterministic vector changed from baseline")
        if base_durations is not None and curr_durations is not None:
            timing_entries.append((name, base_durations, curr_durations))

    skip_wall = False
    if base_env != curr_env:
        findings.append(
            "incompatible measurement environment: baseline and current "
            "environment metadata differ; timing comparison skipped"
        )
        skip_wall = True
    if not base_env_valid or not curr_env_valid:
        skip_wall = True
    if skip_wall:
        return findings, notes

    for name, base_durations, curr_durations in timing_entries:
        try:
            comparison = compare_metric_samples(base_durations, curr_durations)
        except ValueError as exc:
            findings.append(f"scenario {name}: cannot compare wall durations: {exc}")
            continue
        if comparison.verdict == "above_noise":
            findings.append(
                f"scenario {name}: wall time regression above noise floor "
                f"(baseline mean {comparison.baseline_mean:.3f}s, "
                f"current mean {comparison.candidate_mean:.3f}s, "
                f"delta {comparison.delta:.3f}s, "
                f"2-sigma floor {comparison.noise_floor:.3f}s)"
            )
        elif documents_valid and comparison.verdict == "below_noise":
            notes.append(
                f"scenario {name}: faster than baseline beyond noise floor; informational only"
            )
        elif documents_valid and comparison.verdict == "insufficient_samples":
            notes.append(f"scenario {name}: insufficient samples for noise comparison")
    return findings, notes


def compare_baseline(baseline: dict[str, Any], current: dict[str, Any]) -> list[str]:
    findings, _ = _compare_baseline(baseline, current)
    return findings


def baseline_notes(baseline: dict[str, Any], current: dict[str, Any]) -> list[str]:
    """Return informational timing outcomes for compatible, valid captures."""
    _, notes = _compare_baseline(baseline, current)
    return notes


def _resolve_output_paths(
    json_out: Path | None, baseline: Path | None
) -> tuple[Path | None, Path | None]:
    resolved_json = json_out.expanduser().resolve() if json_out is not None else None
    resolved_baseline = baseline.expanduser().resolve() if baseline is not None else None
    if resolved_json is not None and resolved_baseline is not None:
        same_path = resolved_json == resolved_baseline
        if not same_path and resolved_json.exists() and resolved_baseline.exists():
            same_path = os.path.samefile(resolved_json, resolved_baseline)
        if same_path:
            raise EvalError("--json-out and --baseline must not refer to the same file")
    return resolved_json, resolved_baseline


def _clean_environment() -> None:
    for key in list(os.environ):
        if key.startswith(_ENV_PREFIXES_TO_CLEAR):
            os.environ.pop(key, None)


def _configure_environment(
    repo_root: Path,
    runs_dir: Path,
    scenario: Scenario,
    *,
    kafka_bootstrap: str,
) -> None:
    _clean_environment()
    os.environ.update(
        {
            "FACTORY_CONFIG": str(repo_root / "config" / "factory.toml"),
            "FACTORY_MODEL_MODE": "scripted",
            "FACTORY_SCENARIO": scenario.scripted_scenario,
            "FACTORY_TARGET": "local",
            "FACTORY_RUNS_DIR": str(runs_dir),
            "FACTORY_SCRIPTED_FIXTURES_DIR": str(repo_root / "fixtures" / "scripted"),
            "KAFKA_BOOTSTRAP_SERVERS": kafka_bootstrap,
            "PYTHONUNBUFFERED": "1",
        }
    )


def _require_docker() -> None:
    if shutil.which("docker") is None:
        raise EvalError("docker CLI is required to run the held-out ratchet evaluation")
    completed = subprocess.run(
        ["docker", "info", "--format", "{{.ServerVersion}}"],
        capture_output=True,
        text=True,
        check=False,
    )
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout).strip().splitlines()
        message = detail[-1] if detail else f"exit {completed.returncode}"
        raise EvalError(f"docker daemon is not available: {message}")


def _cli_detail(output: str, error: str, code: int) -> str:
    lines = (error or output).strip().splitlines()
    return lines[-1] if lines else f"exit {code}"


def _raise_crash() -> NoReturn:
    raise InjectedCrash()


def _resume_with_expected_crash(scenario: Scenario, run_id: str) -> None:
    original = faults_controller_module._default_crash_handler
    faults_controller_module._default_crash_handler = _raise_crash
    try:
        try:
            code, output, error = _invoke_cli(["run", "--resume", run_id])
        except InjectedCrash:
            return
    finally:
        faults_controller_module._default_crash_handler = original
    raise EvalError(
        f"{scenario.name}: first resume did not inject the expected crash "
        f"(exit {code}): {_cli_detail(output, error, code)}"
    )


def _load_json_object(path: Path, label: str) -> dict[str, Any]:
    if not path.is_file():
        raise EvalError(f"{label}: missing required file {path}")
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise EvalError(f"{label}: unreadable {path}: {exc}") from exc
    if not isinstance(document, dict):
        raise EvalError(f"{label}: {path} must contain a JSON object")
    return document


def _run_sample(
    repo_root: Path,
    scenario: Scenario,
    *,
    runs_dir: Path,
) -> SampleResult:
    started = time.perf_counter()
    code, output, error = _invoke_cli(["run", str(repo_root / scenario.spec_folder)])
    if code != 0:
        raise EvalError(
            f"{scenario.name}: factory run failed (exit {code}): {_cli_detail(output, error, code)}"
        )
    run_id = _run_id_from_output(output)
    code, output, error = _invoke_cli(
        [
            "approve",
            run_id,
            "--by",
            "Ratchet Eval",
            "--note",
            "held-out evaluation",
        ]
    )
    if code != 0:
        raise EvalError(
            f"{scenario.name}: factory approve failed "
            f"(exit {code}): {_cli_detail(output, error, code)}"
        )
    if scenario.crash_first_resume:
        _resume_with_expected_crash(scenario, run_id)
    code, output, error = _invoke_cli(["run", "--resume", run_id])
    if code != 0:
        raise EvalError(
            f"{scenario.name}: factory resume failed "
            f"(exit {code}): {_cli_detail(output, error, code)}"
        )
    duration_s = time.perf_counter() - started

    run_dir = runs_dir / run_id
    report = _load_json_object(run_dir / "report.json", f"{scenario.name}: report")
    metrics = _load_json_object(run_dir / "metrics.json", f"{scenario.name}: metrics")
    verification_document = _load_json_object(
        run_dir / "artifacts" / "verifier_repair" / "verification_report.json",
        f"{scenario.name}: verification_report",
    )
    payload = verification_document.get("payload")
    if not isinstance(payload, dict):
        raise EvalError(f"{scenario.name}: verification_report payload must be an object")
    vector = deterministic_vector(report, payload, metrics)
    findings = validate_vector(scenario.name, vector)
    cli_statuses = [
        line.removeprefix("status:").strip()
        for line in output.splitlines()
        if line.startswith("status:")
    ]
    if cli_statuses != ["completed"]:
        findings.append(
            f"{scenario.name}: resume CLI status lines yielded {cli_statuses!r}, "
            "expected 'completed'"
        )
    return SampleResult(
        scenario=scenario,
        deterministic=vector,
        duration_s=duration_s,
        findings=findings,
    )


def _print_ratchet_summary(report: RatchetReport) -> None:
    status = "ok" if report.ok else "failed"
    print(f"ratchet: {status}")
    print(f"lessons: {report.lesson_count}")
    layers = ", ".join(f"{layer}={report.layer_counts.get(layer, 0)}" for layer in LAYERS)
    print(f"layers: {layers}")
    boundaries = ", ".join(
        f"{boundary}={report.boundary_counts.get(boundary, 0)}" for boundary in BOUNDARIES
    )
    print(f"boundaries: {boundaries}")
    fixtures = ", ".join(report.fixtures) if report.fixtures else "(none)"
    print(f"fixtures: {fixtures}")


def _run_evaluation(
    repo_root: Path,
    *,
    samples: int,
    json_out: Path | None,
    baseline_path: Path | None,
) -> list[str]:
    scenario_results: dict[str, list[SampleResult]] = {scenario.name: [] for scenario in SCENARIOS}
    with tempfile.TemporaryDirectory(prefix="sf-eval-ratchet-") as temp_dir:
        temp_root = Path(temp_dir)
        with _kafka_broker() as broker:
            os.chdir(repo_root)
            for sample_index in range(1, samples + 1):
                for scenario in SCENARIOS:
                    runs_dir = temp_root / f"sample-{sample_index}" / scenario.name / "runs"
                    runs_dir.mkdir(parents=True, exist_ok=True)
                    _configure_environment(
                        repo_root,
                        runs_dir,
                        scenario,
                        kafka_bootstrap=broker,
                    )
                    result = _run_sample(repo_root, scenario, runs_dir=runs_dir)
                    scenario_results[scenario.name].append(result)
                    verdict = "pass" if result.passed else "fail"
                    print(
                        f"sample {sample_index}/{samples} {scenario.name}: "
                        f"{result.duration_s:.3f}s deterministic {verdict}"
                    )

    findings: list[str] = []
    for scenario in SCENARIOS:
        results = scenario_results[scenario.name]
        first = results[0]
        for sample_index, result in enumerate(results, start=1):
            for finding in result.findings:
                findings.append(f"sample {sample_index}: {finding}")

        matching = 1  # The first sample is the reference.
        for sample_index, result in enumerate(results[1:], start=2):
            same_vector = _strict_json_equal(result.deterministic, first.deterministic)
            same_pass_status = result.passed == first.passed
            if same_vector and same_pass_status:
                matching += 1
            if not same_vector:
                findings.append(
                    f"{scenario.name}: deterministic vector drifted in sample {sample_index}"
                )
            if not same_pass_status:
                findings.append(
                    f"{scenario.name}: deterministic pass status changed in sample {sample_index}"
                )
        print(
            f"summary {scenario.name}: deterministic outcomes identical in "
            f"{matching}/{len(results)} samples"
        )
        durations = summarize_durations([result.duration_s for result in results])
        print(
            f"  wall_s: median {durations['median']:.3f} "
            f"min {durations['min']:.3f} max {durations['max']:.3f} "
            f"sigma {durations['sigma']:.3f} "
            f"2-sigma-floor {durations['noise_floor_2sigma']:.3f}"
        )

    document = {
        "schema_version": SCHEMA_VERSION,
        "valid": not findings,
        "samples": samples,
        "environment": environment_document(),
        "scenarios": {
            scenario.name: {
                "group": scenario.group,
                "deterministic": scenario_results[scenario.name][0].deterministic,
                "durations_s": [result.duration_s for result in scenario_results[scenario.name]],
            }
            for scenario in SCENARIOS
        },
    }

    if baseline_path is not None:
        try:
            baseline_document = json.loads(baseline_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            findings.append(f"baseline: cannot read {baseline_path}: {exc}")
        else:
            baseline_findings, notes = _compare_baseline(baseline_document, document)
            findings.extend(baseline_findings)
            status = "ok" if not baseline_findings else f"{len(baseline_findings)} finding(s)"
            print(f"baseline: {baseline_path} ({status})")
            for note in notes:
                print(f"baseline note: {note}")

    if json_out is not None:
        document["valid"] = not findings
        json_out.parent.mkdir(parents=True, exist_ok=True)
        json_out.write_text(
            json.dumps(document, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        print(f"json_out: {json_out}")
    return findings


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--samples",
        type=int,
        default=3,
        help="number of held-out samples to run (default: 3)",
    )
    parser.add_argument(
        "--json-out",
        type=Path,
        default=None,
        help="write the full evaluation document as JSON",
    )
    parser.add_argument(
        "--baseline",
        type=Path,
        default=None,
        help="compare against a recorded evaluation JSON document",
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=REPO_ROOT,
        help="repository root (defaults to the checkout containing this script)",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.samples < 1:
        parser.error("--samples must be at least 1")
    repo_root = Path(args.repo_root).resolve()
    try:
        report = check_ratchet(repo_root)
    except Exception as exc:
        print(f"error: ratchet check failed: {exc}", file=sys.stderr)
        return 1
    if not report.ok:
        _print_ratchet_summary(report)
        for finding in report.findings:
            print(f"finding: {finding}", file=sys.stderr)
        return 1
    try:
        json_out, baseline_path = _resolve_output_paths(args.json_out, args.baseline)
    except EvalError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    original_cwd = Path.cwd()
    original_environment = dict(os.environ)
    try:
        _clean_environment()
        _require_docker()
        findings = _run_evaluation(
            repo_root,
            samples=args.samples,
            json_out=json_out,
            baseline_path=baseline_path,
        )
        _print_ratchet_summary(report)
        for finding in findings:
            print(f"finding: {finding}", file=sys.stderr)
        return 1 if findings else 0
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        os.chdir(original_cwd)
        os.environ.clear()
        os.environ.update(original_environment)


if __name__ == "__main__":
    raise SystemExit(main())
