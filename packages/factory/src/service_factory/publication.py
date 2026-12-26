"""Sanitized publication of per-run artifacts for the public demo tree."""

from __future__ import annotations

import json
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from factory_harness.redaction import Redactor, scan_sensitive_text

PUBLISHED_RUN_FILES: tuple[str, ...] = (
    "report.json",
    "report.md",
    "trace.jsonl",
    "metrics.json",
    "metrics.prom",
)

_PEM_PRIVATE_KEY_RE = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")
_KUBECONFIG_KIND_RE = re.compile(r"(?m)^\s*kind:\s*Config\s*$")


class PublicationError(RuntimeError):
    """Raised when a run snapshot cannot be published safely."""


class PublicationScanError(PublicationError):
    """Raised when published content still contains sensitive material."""


@dataclass(frozen=True)
class PublishedFinding:
    """A sensitive-data finding in a published tree; never stores matched text."""

    path: str
    line: int
    code: str

    def format(self) -> str:
        return f"{self.path}:{self.line}: {self.code}"


def _scan_text(text: str) -> list[tuple[int, str]]:
    findings = [(finding.line, finding.code) for finding in scan_sensitive_text(text)]
    for regex, code in (
        (_PEM_PRIVATE_KEY_RE, "private_key_detected"),
        (_KUBECONFIG_KIND_RE, "kubeconfig_detected"),
    ):
        for match in regex.finditer(text):
            findings.append((text.count("\n", 0, match.start()) + 1, code))
    findings.sort()
    return findings


def _validate_report(document: Any) -> None:
    if not isinstance(document, dict):
        raise PublicationError("report.json must contain a JSON object")
    if document.get("overall") != "pass":
        raise PublicationError("cannot publish a run whose report overall status is not pass")
    gates = document.get("gates")
    if not isinstance(gates, list) or not gates:
        raise PublicationError("cannot publish a report without gates")
    for gate in gates:
        if not isinstance(gate, dict) or gate.get("status") != "pass":
            gate_id = gate.get("gate_id") if isinstance(gate, dict) else "unknown"
            raise PublicationError(f"cannot publish a run with non-pass gate {gate_id}")
    manual_edits = document.get("manual_edits")
    if not isinstance(manual_edits, dict) or manual_edits.get("count") != 0:
        raise PublicationError("cannot publish a run with manual edits")


def _sanitized_path_replacements(run_path: Path) -> tuple[tuple[str, str], ...]:
    resolved = run_path.resolve()
    replacements: list[tuple[str, str]] = [
        (str(resolved), f"runs/{resolved.name}"),
    ]
    if resolved.parent.name == "runs":
        replacements.append((str(resolved.parent.parent), "<repo>"))
    return tuple(replacements)


def sanitize_run_artifacts(
    run_dir: str | Path,
    *,
    redactor: Redactor | None = None,
    require_pass: bool = True,
) -> dict[str, str]:
    """Reads, redacts and scans the publishable files of one run."""
    run_path = Path(run_dir)
    active_redactor = redactor or Redactor()
    if not run_path.is_dir():
        raise PublicationError(f"run directory not found: {run_path}")
    missing = [name for name in PUBLISHED_RUN_FILES if not (run_path / name).is_file()]
    if missing:
        raise PublicationError("run is missing publishable artifacts: " + ", ".join(missing))
    path_replacements = _sanitized_path_replacements(run_path)

    sanitized: dict[str, str] = {}
    for name in PUBLISHED_RUN_FILES:
        try:
            raw = (run_path / name).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise PublicationError(f"cannot read publishable artifact {name}") from exc
        cleaned = active_redactor.redact_text(raw)
        for source, replacement in path_replacements:
            cleaned = cleaned.replace(source, replacement)
        if name == "report.json" and require_pass:
            try:
                _validate_report(json.loads(cleaned))
            except json.JSONDecodeError as exc:
                raise PublicationError("report.json is not valid JSON") from exc
        findings = _scan_text(cleaned)
        if findings:
            codes = sorted({code for _, code in findings})
            raise PublicationScanError(
                f"publishable artifact {name} still contains sensitive material: "
                + ", ".join(codes)
            )
        sanitized[name] = cleaned if cleaned.endswith("\n") or cleaned == "" else cleaned + "\n"
    return sanitized


def publish_run_snapshot(
    run_dir: str | Path,
    dest_dir: str | Path,
    *,
    redactor: Redactor | None = None,
    require_pass: bool = True,
) -> list[Path]:
    """Publishes a sanitized, all-or-nothing snapshot of a single run."""
    sanitized = sanitize_run_artifacts(run_dir, redactor=redactor, require_pass=require_pass)
    destination = Path(dest_dir)
    destination.mkdir(parents=True, exist_ok=True)

    written: list[Path] = []
    for name in PUBLISHED_RUN_FILES:
        target = destination / name
        handle, temp_name = tempfile.mkstemp(prefix=f".{name}.", dir=destination)
        try:
            with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as stream:
                stream.write(sanitized[name])
            os.chmod(temp_name, 0o644)
            os.replace(temp_name, target)
        finally:
            if os.path.exists(temp_name):
                os.unlink(temp_name)
        written.append(target)

    for stale in sorted(destination.iterdir()):
        if stale.is_file() and stale.name not in PUBLISHED_RUN_FILES:
            stale.unlink()
    return written


def scan_published_tree(path: str | Path) -> list[PublishedFinding]:
    """Scans every text file under a published tree for sensitive material."""
    root = Path(path)
    if not root.is_dir():
        raise PublicationError(f"published tree not found: {root}")
    findings: list[PublishedFinding] = []
    for candidate in sorted(root.rglob("*")):
        if not candidate.is_file():
            continue
        try:
            text = candidate.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            findings.append(
                PublishedFinding(
                    path=str(candidate.relative_to(root)),
                    line=1,
                    code="non_text_published_file",
                )
            )
            continue
        relative = str(candidate.relative_to(root)).replace(os.sep, "/")
        for line, code in _scan_text(text):
            findings.append(PublishedFinding(path=relative, line=line, code=code))
    return findings


def require_clean_published_tree(path: str | Path) -> None:
    """Raises when a published tree contains sensitive material."""
    findings = scan_published_tree(path)
    if findings:
        summary = "; ".join(finding.format() for finding in findings[:10])
        extra = f" (+{len(findings) - 10} more)" if len(findings) > 10 else ""
        raise PublicationScanError(f"published tree scan failed: {summary}{extra}")


__all__ = [
    "PUBLISHED_RUN_FILES",
    "PublicationError",
    "PublicationScanError",
    "PublishedFinding",
    "publish_run_snapshot",
    "require_clean_published_tree",
    "sanitize_run_artifacts",
    "scan_published_tree",
]
