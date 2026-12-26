#!/usr/bin/env python3
"""Docker-backed evaluation gate for the public demo."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

_ENV_PREFIXES_TO_CLEAR = ("FACTORY_", "KAFKA_", "DEMO_")


@dataclass(frozen=True)
class EvalStep:
    name: str
    command: tuple[str, ...]


def eval_steps() -> tuple[EvalStep, ...]:
    return (
        EvalStep("offline PingPong demo", ("make", "demo")),
        EvalStep(
            "Docker-backed evaluation suite (echo-chain end-to-end, fault suite 3/3, "
            "metrics coverage, five consecutive runs, release/report and target tests)",
            ("uv", "run", "pytest", "-q", "-m", "docker"),
        ),
        EvalStep(
            "published evidence scan",
            ("uv", "run", "python", "scripts/scan_published.py", "docs/runs"),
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
