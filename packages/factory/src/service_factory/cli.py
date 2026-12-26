"""Command-line interface for the service factory."""

from __future__ import annotations

import argparse
import sys

from factory_harness.redaction import Redactor

from service_factory.config import load_config
from service_factory.pipeline.stages import run_pipeline, run_validate


def build_parser() -> argparse.ArgumentParser:
    """Builds the factory CLI argument parser."""
    parser = argparse.ArgumentParser(
        prog="factory",
        description="Golden-path spec-to-service factory.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    validate = subparsers.add_parser(
        "validate",
        help="validate a spec folder before generation",
    )
    validate.add_argument("spec_folder", help="path to the spec folder")
    run = subparsers.add_parser(
        "run",
        help="run the validate and planner stages for a spec folder",
    )
    run.add_argument("spec_folder", help="path to the spec folder")
    return parser


def main(argv: list[str] | None = None) -> int:
    """Runs the factory CLI and returns a process exit code."""
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "validate":
        handler = run_validate
    elif args.command == "run":
        handler = run_pipeline
    else:
        return 2

    try:
        config = load_config()
    except Exception as exc:
        redactor = Redactor()
        print(redactor.redact_text(f"error: {exc}"), file=sys.stderr)
        return 2

    try:
        return handler(args.spec_folder, config=config)
    except Exception as exc:
        redactor = Redactor(secret_values=[config.api_key] if config.api_key else [])
        print(redactor.redact_text(f"error: {exc}"), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
