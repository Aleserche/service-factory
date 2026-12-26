#!/usr/bin/env python3
"""Docker-backed evaluation gate for the public demo."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

_ENV_PREFIXES_TO_CLEAR = ("FACTORY_", "KAFKA_")


@dataclass(frozen=True)
class EvalStep:
    name: str
    command: tuple[str, ...]


def eval_steps() -> tuple[EvalStep, ...]:
    return (
        EvalStep("offline PingPong demo", ("make", "demo")),
        EvalStep(
            "scripted echo-chain LocalTarget end-to-end",
            (
                "uv",
                "run",
                "pytest",
                "-q",
                "packages/factory/tests/test_build_pipeline.py::"
                "test_scripted_resume_green_for_pingpong_and_echo_chain",
            ),
        ),
        EvalStep(
            "fault suite 3/3",
            (
                "uv",
                "run",
                "pytest",
                "-q",
                "packages/factory/tests/test_fault_resilience.py::"
                "test_fault_crash_resume_completes_green_without_duplicate_side_effect",
                "packages/factory/tests/test_fault_resilience.py::"
                "test_fault_duplicate_model_output_is_suppressed",
                "packages/factory/tests/test_fault_resilience.py::"
                "test_fault_flaky_tool_is_repaired_within_limits",
            ),
        ),
        EvalStep(
            "harness metrics coverage",
            (
                "uv",
                "run",
                "pytest",
                "-q",
                "packages/factory/tests/test_metrics_coverage_full.py",
            ),
        ),
        EvalStep(
            "five consecutive LocalTarget runs",
            (
                "uv",
                "run",
                "pytest",
                "-q",
                "packages/factory/tests/test_consecutive_runs.py",
            ),
        ),
    )


def _clean_environment() -> dict[str, str]:
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(_ENV_PREFIXES_TO_CLEAR)
    }
    env["PYTHONUNBUFFERED"] = "1"
    return env


def run_eval(repo_root: Path) -> int:
    env = _clean_environment()
    for index, step in enumerate(eval_steps(), start=1):
        print(f"[{index}/{len(eval_steps())}] {step.name}", flush=True)
        completed = subprocess.run(
            step.command,
            cwd=repo_root,
            env=env,
            check=False,
        )
        if completed.returncode != 0:
            print(
                f"error: eval step failed ({step.name}): exit {completed.returncode}",
                file=sys.stderr,
            )
            return completed.returncode or 1
    print("eval: pass", flush=True)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=Path(__file__).resolve().parents[1],
    )
    args = parser.parse_args(argv)
    return run_eval(args.repo_root.resolve())


if __name__ == "__main__":
    raise SystemExit(main())
