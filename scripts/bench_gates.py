#!/usr/bin/env python3
"""Paired serial vs parallel verifier-gate benchmark on the PingPong fixture."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from factory_harness.limits import LimitTracker, RunLimits
from factory_harness.redaction import Redactor
from factory_harness.state.store import RunStore
from factory_harness.version import FACTORY_VERSION
from service_factory.gates import runner as gate_runner
from service_factory.gates.evidence import GateEvidence
from service_factory.gates.isolation import gate_room_path
from service_factory.gates.runner import run_verifier_gates
from service_factory.golden_path.manifest import load_template_manifest
from service_factory.planner.models import Plan
from service_factory.render import render_workspace
from service_factory.spec.deterministic import run_deterministic_validation
from service_factory.spec.models import NormalizedSpec

REPO_ROOT = Path(__file__).resolve().parents[1]
SPEC_DIR = REPO_ROOT / "specs" / "pingpong"
PLANNER_FIXTURE = REPO_ROOT / "fixtures" / "scripted" / "default" / "planner" / "1.json"
BUILDER_DIR = REPO_ROOT / "fixtures" / "scripted" / "default" / "builder"
GATE_IDS = ("G3", "G4", "G5")
RUN_ID = "bench-gates"


class BenchError(RuntimeError):
    """Raised when the benchmark environment or fixture is not usable."""


@dataclass(frozen=True)
class RunResult:
    timings: dict[str, float]
    total: float
    gates: list[GateEvidence]
    workspaces: dict[str, Path]

    @property
    def passed(self) -> bool:
        return [gate.gate_id for gate in self.gates] == list(GATE_IDS) and all(
            gate.status == "pass" for gate in self.gates
        )


def used_isolated_workspaces(
    workspaces: Mapping[str, Path], workspace: Path, run_dir: Path
) -> bool:
    """Returns whether each benchmarked gate ran in its designated room."""

    return all(
        (actual := workspaces.get(gate_id)) != workspace
        and actual == gate_room_path(run_dir, gate_id, workspace)
        for gate_id in GATE_IDS
    )


def _clean_environment() -> None:
    for key in list(os.environ):
        if key.startswith(("FACTORY_", "KAFKA_")):
            os.environ.pop(key, None)


def _require_docker() -> None:
    if shutil.which("docker") is None:
        raise BenchError("docker CLI is required to run the gate benchmark")
    completed = subprocess.run(
        ["docker", "info", "--format", "{{.ServerVersion}}"],
        capture_output=True,
        text=True,
        check=False,
    )
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout).strip().splitlines()
        message = detail[-1] if detail else f"exit {completed.returncode}"
        raise BenchError(f"docker daemon is not available: {message}")


def _apply_scripted_builder(workspace: Path) -> None:
    for fixture in sorted(BUILDER_DIR.glob("*.json")):
        payload = json.loads(fixture.read_text(encoding="utf-8"))
        for call in payload.get("tool_calls", []):
            function = call.get("function", {})
            if function.get("name") != "write_file":
                continue
            arguments = json.loads(function["arguments"])
            target = workspace / arguments["path"]
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(arguments["content"], encoding="utf-8")


def _render_fixture(tmp_root: Path) -> Path:
    manifest = load_template_manifest()
    validated = run_deterministic_validation(SPEC_DIR, manifest)
    if validated.spec is None:
        findings = "; ".join(f"{item.rule_id}: {item.message}" for item in validated.errors)
        raise BenchError(f"PingPong spec validation failed: {findings or 'unknown error'}")
    spec = NormalizedSpec.model_validate(validated.spec.model_dump(mode="json"))
    plan_payload = json.loads(PLANNER_FIXTURE.read_text(encoding="utf-8"))["structured"]["plan"]
    plan = Plan.model_validate(plan_payload).model_copy(update={"spec_digest": spec.spec_digest})
    rendered = render_workspace(
        spec=spec,
        plan=plan,
        manifest=manifest,
        run_dir=tmp_root / "render",
        redactor=Redactor(),
    )
    workspace = rendered.workspace_root
    _apply_scripted_builder(workspace)
    return workspace


def _install_timing_wrappers(
    durations: dict[str, float], workspaces: dict[str, Path]
) -> Callable[[], None]:
    lock = threading.Lock()
    original_static = gate_runner._gate_static_quality
    original_pytest = gate_runner._gate_pytest

    def record(gate_id: str, elapsed: float, workspace: Path) -> None:
        with lock:
            durations[gate_id] = elapsed
            workspaces[gate_id] = workspace

    def timed_static(**kwargs: Any) -> GateEvidence:
        started = time.perf_counter()
        try:
            return original_static(**kwargs)
        finally:
            record("G3", time.perf_counter() - started, kwargs["workspace"])

    def timed_pytest(**kwargs: Any) -> GateEvidence:
        gate_id = str(kwargs["gate_id"])
        started = time.perf_counter()
        try:
            return original_pytest(**kwargs)
        finally:
            record(gate_id, time.perf_counter() - started, kwargs["workspace"])

    gate_runner._gate_static_quality = timed_static
    gate_runner._gate_pytest = timed_pytest

    def restore() -> None:
        gate_runner._gate_static_quality = original_static
        gate_runner._gate_pytest = original_pytest

    return restore


def _run_once(workspace: Path, run_dir: Path, *, parallel_gates: bool) -> RunResult:
    run_dir.mkdir(parents=True, exist_ok=True)
    durations: dict[str, float] = {}
    workspaces: dict[str, Path] = {}
    restore = _install_timing_wrappers(durations, workspaces)
    try:
        with RunStore(run_dir / "state.sqlite3") as store:
            store.create_run(RUN_ID, "pingpong", "scripted", FACTORY_VERSION)
            limits = LimitTracker(RunLimits())
            limits.begin_stage("verifier_repair")
            started = time.perf_counter()
            try:
                gates = run_verifier_gates(
                    workspace=workspace,
                    run_dir=run_dir,
                    store=store,
                    run_id=RUN_ID,
                    limits=limits,
                    redactor=Redactor(),
                    attempt=0,
                    parallel_gates=parallel_gates,
                )
            finally:
                total = time.perf_counter() - started
                limits.end_stage("verifier_repair")
    finally:
        restore()
    missing = [gate_id for gate_id in GATE_IDS if gate_id not in durations]
    if missing:
        raise BenchError(f"gate timings were not recorded for: {', '.join(missing)}")
    return RunResult(timings=durations, total=total, gates=gates, workspaces=workspaces)


def _fmt(seconds: float) -> str:
    return f"{seconds:.2f}s"


def _print_summary(label: str, values: list[float]) -> None:
    print(
        f"  {label}: median {_fmt(statistics.median(values))} "
        f"min {_fmt(min(values))} max {_fmt(max(values))}"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--samples",
        type=int,
        default=3,
        help="number of paired serial/parallel samples to run (default: 3)",
    )
    args = parser.parse_args(argv)
    if args.samples < 1:
        parser.error("--samples must be at least 1")

    _clean_environment()
    try:
        _require_docker()
        with tempfile.TemporaryDirectory(prefix="sf-bench-gates-") as temp_dir:
            tmp_root = Path(temp_dir)
            workspace = _render_fixture(tmp_root)
            serial_totals: list[float] = []
            parallel_totals: list[float] = []
            savings: list[float] = []
            failures: list[str] = []

            print(f"{'sample':<7}{'mode':<10}{'G3':>9}{'G4':>9}{'G5':>9}{'total':>10}")
            for sample in range(1, args.samples + 1):
                results = {}
                pair_valid = True
                for mode, parallel in (("serial", False), ("parallel", True)):
                    run_dir = tmp_root / f"sample-{sample}" / mode / "run"
                    result = _run_once(workspace, run_dir, parallel_gates=parallel)
                    results[mode] = result
                    isolated = not parallel or used_isolated_workspaces(
                        result.workspaces, workspace, run_dir
                    )
                    valid = result.passed and isolated
                    pair_valid = pair_valid and valid
                    cells = "".join(f"{_fmt(result.timings[gate_id]):>9}" for gate_id in GATE_IDS)
                    status = "" if valid else "  invalid"
                    print(f"{sample:<7}{mode:<10}{cells}{_fmt(result.total):>10}{status}")
                    if not isolated:
                        failures.append(
                            f"sample {sample} {mode}: gates did not all run in isolated rooms"
                        )
                    if not result.passed:
                        failed = [
                            f"{gate.gate_id}={gate.status}"
                            for gate in result.gates
                            if gate.status != "pass"
                        ]
                        failures.append(f"sample {sample} {mode}: {', '.join(failed) or 'missing'}")
                if not pair_valid:
                    continue
                serial_total = results["serial"].total
                parallel_total = results["parallel"].total
                saving = serial_total - parallel_total
                percent = saving / serial_total * 100 if serial_total > 0 else 0.0
                print(f"  pair {sample} saving: {_fmt(saving)} ({percent:.1f}% of serial total)")
                serial_totals.append(serial_total)
                parallel_totals.append(parallel_total)
                savings.append(saving)

            print(f"summary ({len(savings)}/{args.samples} valid paired samples)")
            if savings:
                _print_summary("serial total  ", serial_totals)
                _print_summary("parallel total", parallel_totals)
                _print_summary("saving        ", savings)
                faster = sum(1 for saving in savings if saving > 0)
                print(f"  parallel faster in {faster}/{len(savings)} valid pairs")
            if failures:
                print("benchmark failures: " + "; ".join(failures), file=sys.stderr)
                return 1
            return 0
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
