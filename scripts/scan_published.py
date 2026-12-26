#!/usr/bin/env python3
"""Scans published run evidence for secrets, private addresses and machine paths."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from service_factory.publication import PublicationError, scan_published_tree


def scan_paths(paths: list[Path]) -> list[str]:
    findings: list[str] = []
    for path in paths:
        for finding in scan_published_tree(path):
            findings.append(f"{path}: {finding.format()}")
    return findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "paths",
        nargs="*",
        type=Path,
        help="published directories to scan (default: docs/runs)",
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=Path(__file__).resolve().parents[1],
    )
    args = parser.parse_args(argv)
    repo_root = args.repo_root.resolve()
    paths = [path if path.is_absolute() else repo_root / path for path in args.paths]
    if not paths:
        paths = [repo_root / "docs" / "runs"]
    try:
        findings = scan_paths(paths)
    except PublicationError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if findings:
        for finding in findings:
            print(f"finding: {finding}")
        print(f"scan: fail ({len(findings)} findings)")
        return 1
    print(f"scan: pass ({len(paths)} published path(s) clean)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
