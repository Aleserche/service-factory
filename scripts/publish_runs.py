#!/usr/bin/env python3
"""Regenerates sanitized public evidence under docs/runs/{pingpong,faults,consecutive}."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

from demo import DEMO_SPEC, _kafka_broker  # noqa: E402
from demo import run_demo as _run_demo  # noqa: E402
from factory_harness.metrics import write_aggregate_files  # noqa: E402
from factory_harness.redaction import Redactor  # noqa: E402
from service_factory.publication import (  # noqa: E402
    publish_run_snapshot,
    replace_directory,
    require_clean_published_tree,
    write_published_json,
)

FAULT_SCENARIOS: tuple[tuple[str, str], ...] = (
    ("fault-crash-resume", "crash_after_side_effect"),
    ("fault-duplicate-output", "duplicate_response"),
    ("fault-flaky-tool", "transient_failure"),
)
FAULT_RUN_COUNT = 3
CONSECUTIVE_RUN_COUNT = 5
_ENV_PREFIXES_TO_CLEAR = ("FACTORY_", "KAFKA_", "DEMO_")
_RUN_ID_RE = re.compile(r"^run_id:\s*(\S+)\s*$", re.MULTILINE)


class PublishError(RuntimeError):
    """Raised when public evidence cannot be generated or validated."""


def _offline_env(
    repo_root: Path,
    runs_dir: Path,
    *,
    kafka_bootstrap: str,
    scenario: str,
) -> dict[str, str]:
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(_ENV_PREFIXES_TO_CLEAR)
    }
    env.update(
        {
            "FACTORY_CONFIG": str(repo_root / "config" / "factory.toml"),
            "FACTORY_MODEL_MODE": "scripted",
            "FACTORY_SCENARIO": scenario,
            "FACTORY_TARGET": "local",
            "FACTORY_RUNS_DIR": str(runs_dir),
            "FACTORY_SCRIPTED_FIXTURES_DIR": str(repo_root / "fixtures" / "scripted"),
            "KAFKA_BOOTSTRAP_SERVERS": kafka_bootstrap,
            "PYTHONUNBUFFERED": "1",
        }
    )
    return env


def _cli(
    repo_root: Path,
    env: dict[str, str],
    *args: str,
    expect_codes: tuple[int, ...] = (0,),
) -> subprocess.CompletedProcess[str]:
    completed = subprocess.run(
        [sys.executable, "-m", "service_factory.cli", *args],
        cwd=repo_root,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if completed.returncode not in expect_codes:
        detail = (completed.stderr or completed.stdout).strip().splitlines()
        message = detail[-1] if detail else f"exit {completed.returncode}"
        raise PublishError(f"factory {' '.join(args[:2])} failed: {message}")
    return completed


def _parse_run_id(output: str) -> str:
    match = _RUN_ID_RE.search(output)
    if match is None:
        raise PublishError("factory output did not include a run_id")
    return match.group(1)


def _validate_run(run_dir: Path) -> dict[str, Any]:
    report_path = run_dir / "report.json"
    metrics_path = run_dir / "metrics.json"
    if not report_path.is_file() or not metrics_path.is_file():
        raise PublishError(f"run {run_dir.name} did not write report/metrics")
    try:
        report = json.loads(report_path.read_text(encoding="utf-8"))
        metrics = json.loads(metrics_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise PublishError(f"run {run_dir.name} wrote unreadable report/metrics") from exc
    if report.get("overall") != "pass":
        raise PublishError(f"run {run_dir.name} report overall is not pass")
    if report.get("mode") != "scripted" or report.get("target", {}).get("kind") != "local":
        raise PublishError(f"run {run_dir.name} is not a scripted local run")
    gates = report.get("gates")
    if not isinstance(gates, list) or [gate.get("gate_id") for gate in gates] != [
        f"G{index}" for index in range(1, 10)
    ]:
        raise PublishError(f"run {run_dir.name} does not have exactly gates G1-G9")
    if any(not isinstance(gate, dict) or gate.get("status") != "pass" for gate in gates):
        raise PublishError(f"run {run_dir.name} has a non-pass gate")
    manual_edits = report.get("manual_edits")
    if not isinstance(manual_edits, dict) or manual_edits.get("count") != 0:
        raise PublishError(f"run {run_dir.name} has manual edits")
    if metrics.get("status") != "completed":
        raise PublishError(f"run {run_dir.name} metrics status is not completed")
    limit_samples = (
        metrics.get("harness_metrics", {})
        .get("factory_harness_limit_hits_total", {})
        .get("samples", [])
    )
    if any(float(sample.get("value") or 0.0) != 0.0 for sample in limit_samples):
        raise PublishError(f"run {run_dir.name} hit a configured limit")
    return metrics


def _fault_families_fired(metrics: dict[str, Any], expected_fault: str) -> bool:
    samples = (
        metrics.get("harness_metrics", {})
        .get("factory_harness_fault_injections_total", {})
        .get("samples", [])
    )
    return any(
        sample.get("labels", {}).get("fault") == expected_fault
        and float(sample.get("value") or 0.0) >= 1.0
        for sample in samples
    )


def _execute_run(
    repo_root: Path,
    runs_dir: Path,
    *,
    kafka_bootstrap: str,
    scenario: str,
    approval_artifact: Path | None,
) -> Path:
    env = _offline_env(repo_root, runs_dir, kafka_bootstrap=kafka_bootstrap, scenario=scenario)
    started = _cli(repo_root, env, "run", str(DEMO_SPEC))
    run_id = _parse_run_id(started.stdout)
    run_dir = runs_dir / run_id
    if approval_artifact is not None:
        _cli(
            repo_root,
            env,
            "approve",
            run_id,
            "--from-artifact",
            str(approval_artifact),
        )
    else:
        _cli(
            repo_root,
            env,
            "approve",
            run_id,
            "--by",
            "DemoApproval",
            "--note",
            "recorded approval for offline publication",
        )
    if scenario == "fault-crash-resume":
        crashed = _cli(repo_root, env, "run", "--resume", run_id, expect_codes=(42,))
        if crashed.returncode != 42:
            raise PublishError("fault-crash-resume did not exit with the injected crash code")
    _cli(repo_root, env, "run", "--resume", run_id)
    return run_dir


def publish_all(
    repo_root: Path,
    *,
    kafka_bootstrap: str | None = None,
) -> dict[str, Any]:
    """Runs fresh offline evidence and atomically publishes docs/runs/{...}."""
    repo_root = repo_root.resolve()
    approval = repo_root / "approvals" / "pingpong-demo.json"
    if not approval.is_file():
        raise PublishError("committed demo approval fixture is missing")
    redactor = Redactor()

    def execute(bootstrap: str) -> dict[str, Any]:
        runs_root = repo_root / "runs"
        runs_root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".publish-", dir=runs_root) as temp_name:
            temp_root = Path(temp_name)
            runs_dir = temp_root / "runs"
            runs_dir.mkdir(parents=True)
            staged_runs = temp_root / "staged" / "runs"
            staged_runs.mkdir(parents=True)

            demo_result = _run_demo(repo_root, kafka_bootstrap=bootstrap, publish=False)
            publish_run_snapshot(
                demo_result["run_dir"], staged_runs / "pingpong", redactor=redactor
            )

            fault_runs: list[Path] = []
            fault_scenarios_summary: list[dict[str, str]] = []
            for scenario, expected_fault in FAULT_SCENARIOS:
                run_dir = _execute_run(
                    repo_root,
                    runs_dir,
                    kafka_bootstrap=bootstrap,
                    scenario=scenario,
                    approval_artifact=None,
                )
                metrics = _validate_run(run_dir)
                if not _fault_families_fired(metrics, expected_fault):
                    raise PublishError(f"{scenario} did not record injected fault {expected_fault}")
                publish_run_snapshot(run_dir, staged_runs / "faults" / scenario, redactor=redactor)
                fault_runs.append(run_dir)
                fault_scenarios_summary.append(
                    {
                        "scenario": scenario,
                        "status": "pass",
                        "report": f"{scenario}/report.json",
                        "metrics": f"{scenario}/metrics.json",
                    }
                )
            write_aggregate_files(
                staged_runs / "faults", fault_runs, kind="fault_suite", redactor=redactor
            )
            write_published_json(
                staged_runs / "faults",
                "summary.json",
                {
                    "schema_version": "1",
                    "kind": "fault_suite",
                    "overall": "pass",
                    "passed": len(fault_runs),
                    "total": FAULT_RUN_COUNT,
                    "scenarios": fault_scenarios_summary,
                },
                redactor=redactor,
            )

            consecutive_runs: list[Path] = []
            consecutive_summary: list[dict[str, str]] = []
            for index in range(1, CONSECUTIVE_RUN_COUNT + 1):
                run_dir = _execute_run(
                    repo_root,
                    runs_dir,
                    kafka_bootstrap=bootstrap,
                    scenario="default",
                    approval_artifact=approval,
                )
                _validate_run(run_dir)
                publish_run_snapshot(
                    run_dir, staged_runs / "consecutive" / f"run-{index}", redactor=redactor
                )
                consecutive_runs.append(run_dir)
                consecutive_summary.append(
                    {
                        "run": f"run-{index}",
                        "status": "pass",
                        "report": f"run-{index}/report.json",
                        "metrics": f"run-{index}/metrics.json",
                    }
                )
            write_aggregate_files(
                staged_runs / "consecutive",
                consecutive_runs,
                kind="consecutive_runs",
                redactor=redactor,
            )
            write_published_json(
                staged_runs / "consecutive",
                "summary.json",
                {
                    "schema_version": "1",
                    "kind": "consecutive_runs",
                    "overall": "pass",
                    "passed": len(consecutive_runs),
                    "total": CONSECUTIVE_RUN_COUNT,
                    "manual_edits": 0,
                    "runs": consecutive_summary,
                },
                redactor=redactor,
            )
            require_clean_published_tree(staged_runs)
            destination = repo_root / "docs" / "runs"
            replace_directory(staged_runs, destination)
            require_clean_published_tree(destination)
            return {
                "published": destination,
                "faults": len(fault_runs),
                "consecutive": len(consecutive_runs),
            }

    if kafka_bootstrap is not None:
        return execute(kafka_bootstrap)
    with _kafka_broker() as bootstrap:
        return execute(bootstrap)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=Path(__file__).resolve().parents[1],
    )
    parser.add_argument(
        "--kafka-bootstrap",
        help="optional existing localhost Kafka bootstrap; by default a container is started",
    )
    args = parser.parse_args(argv)
    try:
        result = publish_all(args.repo_root.resolve(), kafka_bootstrap=args.kafka_bootstrap)
    except Exception as exc:
        print(Redactor().redact_text(f"error: {exc}"), file=sys.stderr)
        return 1
    print(f"published: {result['published'].relative_to(args.repo_root.resolve()).as_posix()}")
    print(f"faults: {result['faults']}/3 pass")
    print(f"consecutive: {result['consecutive']}/5 pass")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
