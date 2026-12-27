#!/usr/bin/env python3
"""Deterministic cohort economic report generator over local run directories."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from factory_harness.economics.aggregation import load_acceptance_file
from factory_harness.economics.cohort import (
    aggregate_run_dirs,
    load_model_attribution,
    render_cohort_markdown,
)
from factory_harness.economics.pricing import load_pricing_catalog
from factory_harness.redaction import Redactor
from factory_harness.state.store import RunStore


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def _run_mode(run_dir: Path) -> str:
    store = RunStore(run_dir / "state.sqlite3")
    try:
        return str(store.get_run(run_dir.name).get("mode") or "")
    finally:
        store.close()


def _select_run_dirs(
    runs_dir: Path,
    *,
    requested: list[str],
    mode: str,
) -> list[Path]:
    if requested:
        selected = [runs_dir / run_id for run_id in requested]
        missing = [
            path.name
            for path in selected
            if not path.is_dir() or not (path / "state.sqlite3").is_file()
        ]
        if missing:
            raise ValueError(f"run not found: {', '.join(missing)}")
    else:
        if not runs_dir.is_dir():
            raise ValueError(f"runs directory not found: {runs_dir}")
        selected = sorted(
            path
            for path in runs_dir.iterdir()
            if path.is_dir() and (path / "state.sqlite3").is_file()
        )
    if mode != "all":
        selected = [path for path in selected if _run_mode(path) == mode]
    if not selected:
        raise ValueError("no runs selected")
    return selected


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs-dir", type=Path, default=Path("runs"))
    parser.add_argument(
        "--run",
        action="append",
        default=[],
        help="run id under --runs-dir (repeatable; default: all matching runs)",
    )
    parser.add_argument("--mode", choices=("all", "live", "scripted"), default="all")
    parser.add_argument("--pricing", type=Path, default=None)
    parser.add_argument("--acceptance", type=Path, default=None)
    parser.add_argument("--attribution", type=Path, default=None)
    parser.add_argument("--quality-threshold", type=float, default=None)
    parser.add_argument("--output-json", type=Path, default=None)
    parser.add_argument("--output-md", type=Path, default=None)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        run_dirs = _select_run_dirs(args.runs_dir, requested=args.run, mode=args.mode)
        pricing = load_pricing_catalog(args.pricing) if args.pricing is not None else None
        acceptance = load_acceptance_file(args.acceptance) if args.acceptance is not None else None
        attribution = (
            load_model_attribution(args.attribution) if args.attribution is not None else None
        )
        document = aggregate_run_dirs(
            run_dirs,
            pricing=pricing,
            acceptance=acceptance,
            quality_threshold=args.quality_threshold,
            model_attribution=attribution,
        )
        redactor = Redactor()
        redacted = redactor.redact_value(document)
        markdown = redactor.redact_text(render_cohort_markdown(redacted))
        if args.output_json is not None:
            _atomic_write(
                args.output_json,
                json.dumps(redacted, indent=2, ensure_ascii=False, sort_keys=True) + "\n",
            )
        if args.output_md is not None:
            _atomic_write(args.output_md, markdown)
        if args.output_json is None and args.output_md is None:
            print(markdown, end="")
        else:
            print(f"runs: {redacted['cohort']['total_attempts']}")
            print(f"successful_attempts: {redacted['cohort']['successful_attempts']}")
            if args.output_json is not None:
                print(f"json: {args.output_json}")
            if args.output_md is not None:
                print(f"markdown: {args.output_md}")
        return 0
    except Exception as exc:
        print(Redactor().redact_text(f"error: {exc}"), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
