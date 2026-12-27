"""CLI for the read-only ratchet lessons ledger and regression runner."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path
from xml.etree import ElementTree

from service_factory.ratchet import (
    BOUNDARIES,
    LAYERS,
    RatchetReport,
    check_ratchet,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Validate the ratchet lessons ledger and boundary anchors."
    )
    parser.add_argument("--repo-root", type=Path, default=REPO_ROOT)
    parser.add_argument(
        "--run-regressions",
        action="store_true",
        help="Run every referenced regression node and verify JUnit results.",
    )
    return parser


def _print_summary(report: RatchetReport, *, ok: bool) -> None:
    status = "ok" if ok else "failed"
    print(f"ratchet: {status}")
    print(f"lessons: {report.lesson_count}")
    layer_parts = [f"{layer}={report.layer_counts.get(layer, 0)}" for layer in LAYERS]
    print("layers: " + ", ".join(layer_parts))
    boundary_parts = [
        f"{boundary}={report.boundary_counts.get(boundary, 0)}" for boundary in BOUNDARIES
    ]
    print("boundaries: " + ", ".join(boundary_parts))
    print(f"regression_nodes: {len(report.regression_nodes)}")
    fixtures = ", ".join(report.fixtures) if report.fixtures else "(none)"
    print(f"fixtures: {fixtures}")


def _print_findings(findings: Sequence[str]) -> None:
    for finding in findings:
        print(f"finding: {finding}", file=sys.stderr)


def _expected_classname(path_part: str) -> str:
    return path_part.removesuffix(".py").replace("/", ".")


def _verify_regressions(repo_root: Path, nodes: list[str]) -> list[str]:
    findings: list[str] = []
    if not nodes:
        return findings
    with tempfile.TemporaryDirectory(prefix="check-ratchet-") as temp_dir:
        junit_path = Path(temp_dir) / "junit.xml"
        command = [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            f"--junitxml={junit_path}",
            "-p",
            "_service_factory_ratchet_guard",
            *nodes,
        ]
        env = os.environ.copy()
        pythonpath = [str(Path(__file__).resolve().parent)]
        if env.get("PYTHONPATH"):
            pythonpath.append(env["PYTHONPATH"])
        env["PYTHONPATH"] = os.pathsep.join(pythonpath)
        result = subprocess.run(command, cwd=repo_root, env=env, check=False)
        returncode = result.returncode
        if not junit_path.is_file():
            findings.append(
                "regression run did not produce JUnit XML "
                f"(pytest exit {returncode}) for nodes: " + ", ".join(nodes)
            )
            return findings
        try:
            root = ElementTree.parse(junit_path).getroot()
        except (ElementTree.ParseError, OSError, LookupError) as exc:
            findings.append(
                "regression run produced invalid JUnit XML for nodes ("
                + ", ".join(nodes)
                + f"): {exc}"
            )
            return findings
        testcases = list(root.iter("testcase"))
        failed_nodes: set[str] = set()
        for node in nodes:
            path_part, function_name = node.split("::", 1)
            expected_classname = _expected_classname(path_part)
            matching = [
                testcase
                for testcase in testcases
                if testcase.get("classname") == expected_classname
                and (
                    testcase.get("name") == function_name
                    or (testcase.get("name") or "").startswith(f"{function_name}[")
                )
            ]
            if not matching:
                failed_nodes.add(node)
                findings.append(f"regression node did not execute (missing from JUnit XML): {node}")
                continue
            problems: list[str] = []
            for testcase in matching:
                statuses = [
                    status
                    for status in ("failure", "error", "skipped")
                    if testcase.find(status) is not None
                ]
                if statuses:
                    case_name = testcase.get("name") or function_name
                    problems.append(f"{case_name} {','.join(statuses)}")
            if problems:
                failed_nodes.add(node)
                findings.append(
                    f"regression node failed or skipped: {node} ({'; '.join(problems)})"
                )
        if returncode != 0 and not failed_nodes:
            findings.append(
                f"regression pytest exited with status {returncode} for nodes: " + ", ".join(nodes)
            )
        elif returncode != 0:
            findings.append(
                f"regression pytest exited with status {returncode} with failed nodes: "
                + ", ".join(sorted(failed_nodes))
            )
    return findings


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    repo_root = Path(args.repo_root)
    report = check_ratchet(repo_root)
    findings = list(report.findings)
    if report.ok and args.run_regressions:
        findings.extend(_verify_regressions(repo_root, list(report.regression_nodes)))
    ok = report.ok and not findings
    _print_summary(report, ok=ok)
    _print_findings(findings)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
