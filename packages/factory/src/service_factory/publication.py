"""Sanitized publication of per-run artifacts for the public demo tree."""

from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from factory_harness.redaction import Redactor, scan_sensitive_text
from pydantic import ValidationError

from service_factory.gates.report_models import REQUIRED_GATE_IDS, RunReport
from service_factory.gates.reporter import report_overall

PUBLISHED_RUN_FILES: tuple[str, ...] = (
    "report.json",
    "report.md",
    "trace.jsonl",
    "metrics.json",
    "metrics.prom",
)

_PEM_PRIVATE_KEY_RE = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")
_KUBECONFIG_KIND_RE = re.compile(r"(?m)^\s*kind:\s*Config\s*$")
_SENSITIVE_FILENAME_RE = re.compile(
    r"(?i)(?:\b(?:api[_-]?key|token|secret|password)[_-][A-Za-z0-9_-]{8,}\b"
    r"|(?:^|[_-])(?:credentials|kubeconfig)(?:[_.-]|$))"
)
_MACHINE_PATH_RES: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?<![\w:/])/(?:home|Users)/[A-Za-z0-9._-]+(?:/[A-Za-z0-9._+@%=-]+)*/?"),
    re.compile(
        r"(?<![\w:/])/(?:root|tmp|var/tmp|opt|private|var/folders)(?:/[A-Za-z0-9._+@%=-]+)*/?"
    ),
)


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
        *((pattern, "machine_path_detected") for pattern in _MACHINE_PATH_RES),
    ):
        for match in regex.finditer(text):
            findings.append((text.count("\n", 0, match.start()) + 1, code))
    findings.sort()
    return findings


def _validate_report(document: Any) -> RunReport:
    try:
        report = RunReport.model_validate(document)
    except ValidationError as exc:
        raise PublicationError("report.json does not match the run report schema") from exc
    if report.mode != "scripted":
        raise PublicationError("cannot publish a live-mode report; publication is offline only")
    if report.target.kind != "local":
        raise PublicationError(
            "cannot publish a Kubernetes target report; publication is local only"
        )
    if tuple(gate.gate_id for gate in report.gates) != REQUIRED_GATE_IDS:
        raise PublicationError("cannot publish a report without exactly gates G1-G9")
    if report.overall != "pass":
        raise PublicationError("cannot publish a run whose report overall status is not pass")
    for gate in report.gates:
        if gate.status != "pass":
            raise PublicationError(f"cannot publish a run with non-pass gate {gate.gate_id}")
    if report.manual_edits.count != 0:
        raise PublicationError("cannot publish a run with manual edits")
    if report_overall(report.gates) != "pass":
        raise PublicationError("cannot publish a report with invalid or failing gate evidence")
    return report


def _validate_metrics(document: Any, report: RunReport) -> None:
    if not isinstance(document, dict):
        raise PublicationError("metrics.json must contain a JSON object")
    metrics_run_id = document.get("run_id")
    if not isinstance(metrics_run_id, str) or metrics_run_id != report.run_id:
        raise PublicationError("cannot publish metrics whose run_id does not match the report")
    if document.get("status") != "completed":
        raise PublicationError("cannot publish a run whose metrics status is not completed")
    if document.get("mode") not in (None, "scripted"):
        raise PublicationError("cannot publish non-scripted metrics")
    if document.get("manual_edits") not in (None, 0):
        raise PublicationError("cannot publish metrics with manual edits")
    families = document.get("harness_metrics")
    if not isinstance(families, dict) or not families:
        raise PublicationError("cannot publish metrics without harness_metrics")
    limit_family = families.get("factory_harness_limit_hits_total")
    if not isinstance(limit_family, dict):
        raise PublicationError("cannot publish metrics without limit-hit samples")
    samples = limit_family.get("samples")
    if not isinstance(samples, list):
        raise PublicationError("cannot publish metrics with invalid limit-hit samples")
    if any(float(sample.get("value") or 0.0) != 0.0 for sample in samples):
        raise PublicationError("cannot publish a run that hit a configured limit")


def validate_publishable_run(report_document: Any, metrics_document: Any) -> None:
    """Validates that a scripted local run has passing report and completed metrics."""
    report = _validate_report(report_document)
    _validate_metrics(metrics_document, report)


def _sanitized_path_replacements(run_path: Path) -> tuple[tuple[str, str], ...]:
    resolved = run_path.resolve()
    replacements: list[tuple[str, str]] = [
        (str(resolved), f"runs/{resolved.name}"),
    ]
    if resolved.parent.name == "runs":
        replacements.append((str(resolved.parent.parent), "<repo>"))
    return tuple(replacements)


def _sanitize_paths(text: str, replacements: tuple[tuple[str, str], ...]) -> str:
    cleaned = text
    for source, replacement in replacements:
        cleaned = cleaned.replace(source, replacement)
    for pattern in _MACHINE_PATH_RES:
        cleaned = pattern.sub("<path>", cleaned)
    return cleaned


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
    report_document: Any = None
    for name in PUBLISHED_RUN_FILES:
        try:
            raw = (run_path / name).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise PublicationError(f"cannot read publishable artifact {name}") from exc
        cleaned = _sanitize_paths(active_redactor.redact_text(raw), path_replacements)
        if require_pass and name == "report.json":
            try:
                report_document = json.loads(cleaned)
            except json.JSONDecodeError as exc:
                raise PublicationError("report.json is not valid JSON") from exc
            _validate_report(report_document)
        if require_pass and name == "metrics.json":
            if report_document is None:
                raise PublicationError("report.json must be validated before metrics.json")
            try:
                metrics_document = json.loads(cleaned)
            except json.JSONDecodeError as exc:
                raise PublicationError("metrics.json is not valid JSON") from exc
            _validate_metrics(metrics_document, _validate_report(report_document))
        findings = _scan_text(cleaned)
        if findings:
            codes = sorted({code for _, code in findings})
            raise PublicationScanError(
                f"publishable artifact {name} still contains sensitive material: "
                + ", ".join(codes)
            )
        sanitized[name] = cleaned if cleaned.endswith("\n") or cleaned == "" else cleaned + "\n"
    return sanitized


def _write_published_file(path: Path, content: str) -> None:
    with path.open("w", encoding="utf-8", newline="\n") as stream:
        stream.write(content)
    os.chmod(path, 0o644)


def _swap_directory(staged_dir: Path, destination: Path) -> None:
    if destination.exists() and not destination.is_dir():
        raise PublicationError(f"publication destination is not a directory: {destination}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    if os.stat(staged_dir).st_dev != os.stat(destination.parent).st_dev:
        raise PublicationError("publication staging and destination must be on the same filesystem")
    backup: Path | None = None
    try:
        if destination.exists():
            backup = Path(
                tempfile.mkdtemp(prefix=f".{destination.name}.old.", dir=destination.parent)
            )
            backup.rmdir()
            os.replace(destination, backup)
            try:
                os.replace(staged_dir, destination)
            except Exception:
                os.replace(backup, destination)
                backup = None
                raise
            shutil.rmtree(backup, ignore_errors=True)
            backup = None
        else:
            os.replace(staged_dir, destination)
    finally:
        if backup is not None and backup.exists():
            if not destination.exists():
                os.replace(backup, destination)
            else:
                shutil.rmtree(backup, ignore_errors=True)


def replace_directory(staged_dir: str | Path, destination: str | Path) -> None:
    """Atomically promotes a staged directory over the destination, with rollback."""
    staged = Path(staged_dir)
    if not staged.is_dir():
        raise PublicationError(f"staged publication directory not found: {staged}")
    _swap_directory(staged, Path(destination))


def publish_run_snapshot(
    run_dir: str | Path,
    dest_dir: str | Path,
    *,
    redactor: Redactor | None = None,
    require_pass: bool = True,
) -> list[Path]:
    """Publishes a sanitized snapshot of one run using an atomic directory swap."""
    sanitized = sanitize_run_artifacts(run_dir, redactor=redactor, require_pass=require_pass)
    destination = Path(dest_dir)
    if destination.exists() and not destination.is_dir():
        raise PublicationError(f"publication destination is not a directory: {destination}")
    destination.parent.mkdir(parents=True, exist_ok=True)

    staging: Path | None = Path(
        tempfile.mkdtemp(prefix=f".{destination.name}.", dir=destination.parent)
    )
    try:
        for name in PUBLISHED_RUN_FILES:
            _write_published_file(staging / name, sanitized[name])
        os.chmod(staging, 0o755)
        _swap_directory(staging, destination)
        staging = None
    finally:
        if staging is not None and staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
    return [destination / name for name in PUBLISHED_RUN_FILES]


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
        if _scan_text(relative) or any(
            _SENSITIVE_FILENAME_RE.search(part) for part in Path(relative).parts
        ):
            findings.append(
                PublishedFinding(
                    path="<redacted-path>",
                    line=1,
                    code="secret_filename_detected",
                )
            )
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


def write_published_json(
    dest_dir: str | Path,
    name: str,
    document: Any,
    *,
    redactor: Redactor | None = None,
) -> Path:
    """Atomically writes a redacted, scanned JSON metadata file into a tree."""
    if Path(name).name != name or not name.endswith(".json"):
        raise PublicationError(f"invalid published JSON filename: {name}")
    active_redactor = redactor or Redactor()
    text = json.dumps(active_redactor.redact_value(document), indent=2, sort_keys=True) + "\n"
    text = _sanitize_paths(text, ())
    findings = _scan_text(text)
    if findings:
        codes = sorted({code for _, code in findings})
        raise PublicationScanError(
            f"published metadata {name} still contains sensitive material: " + ", ".join(codes)
        )
    destination = Path(dest_dir)
    destination.mkdir(parents=True, exist_ok=True)
    target = destination / name
    temp = destination / f".{name}.tmp"
    _write_published_file(temp, text)
    os.replace(temp, target)
    return target


__all__ = [
    "PUBLISHED_RUN_FILES",
    "PublicationError",
    "PublicationScanError",
    "PublishedFinding",
    "publish_run_snapshot",
    "replace_directory",
    "require_clean_published_tree",
    "sanitize_run_artifacts",
    "scan_published_tree",
    "validate_publishable_run",
    "write_published_json",
]
