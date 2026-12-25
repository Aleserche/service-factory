"""Rejection-corpus runner over specs/corpus/rejections/<case>/ folders."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from service_factory.golden_path.manifest import GoldenPathManifest, load_template_manifest
from service_factory.spec.deterministic import run_deterministic_validation
from service_factory.spec.models import ValidationFinding, verdict_from_deterministic

_DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")


class ExpectedError(BaseModel):
    """One expected code and location prefix in a corpus expected.yaml."""

    model_config = ConfigDict(extra="forbid")

    code: str
    location_prefix: str


class ExpectedSpec(BaseModel):
    """Expected rejection outcome for a corpus case."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["rejected"]
    errors_include: list[ExpectedError] = Field(default_factory=list)


class ExpectedFile(BaseModel):
    """Expected YAML document shape."""

    model_config = ConfigDict(extra="forbid")

    expect: ExpectedSpec


class CorpusCaseResult(BaseModel):
    """Per-case outcome of running deterministic validation and checking expectations."""

    model_config = ConfigDict(extra="forbid")

    case: str
    passed: bool
    actual_status: str
    missing: list[str] = Field(default_factory=list)
    details: list[str] = Field(default_factory=list)
    actual_errors: list[ValidationFinding] = Field(default_factory=list)


class CorpusReport(BaseModel):
    """Full rejection-corpus report with per-case pass/fail details."""

    cases: list[CorpusCaseResult] = Field(default_factory=list)

    @property
    def all_passed(self) -> bool:
        return bool(self.cases) and all(case.passed for case in self.cases)

    @property
    def passed_count(self) -> int:
        return sum(1 for case in self.cases if case.passed)

    @property
    def failed_cases(self) -> list[CorpusCaseResult]:
        return [case for case in self.cases if not case.passed]

    def format_failures(self) -> str:
        lines: list[str] = []
        for case in self.failed_cases:
            lines.append(f"case {case.case}: status={case.actual_status}")
            for detail in case.details:
                lines.append(f"  - {detail}")
            for missing in case.missing:
                lines.append(f"  - missing {missing}")
            for error in case.actual_errors:
                lines.append(f"  - actual {error.code} at {error.location}: {error.message}")
        return "\n".join(lines)

    def assert_passed(self) -> None:
        if not self.all_passed:
            raise AssertionError(self.format_failures() or "rejection corpus is empty")


def _default_specs_root() -> Path:
    for parent in Path(__file__).resolve().parents:
        if (parent / "specs" / "corpus" / "rejections").is_dir():
            return parent / "specs"
    return Path.cwd() / "specs"


def _run_case(case_dir: Path, golden: GoldenPathManifest) -> CorpusCaseResult:
    details: list[str] = []
    expected_path = case_dir / "expected.yaml"
    try:
        expected_raw = yaml.safe_load(expected_path.read_text(encoding="utf-8"))
        expected = ExpectedFile.model_validate(expected_raw)
    except (OSError, UnicodeDecodeError, yaml.YAMLError, ValidationError) as exc:
        return CorpusCaseResult(
            case=case_dir.name,
            passed=False,
            actual_status="not_run",
            details=[f"invalid or missing expected.yaml: {exc}"],
        )

    validation = run_deterministic_validation(case_dir, golden)
    verdict = verdict_from_deterministic(validation)

    if validation.spec is not None:
        details.append("deterministic validation unexpectedly produced a NormalizedSpec")
    if not _DIGEST_RE.fullmatch(validation.spec_digest):
        details.append("spec_digest is not a sha256:<hex> digest")
    if validation.spec_digest != verdict.spec_digest:
        details.append("verdict spec_digest does not match deterministic result")
    if verdict.status != expected.expect.status:
        details.append(f"expected status {expected.expect.status!r}, got {verdict.status!r}")
    if not validation.errors:
        details.append("no deterministic errors reported")
    if verdict.errors != validation.errors:
        details.append("verdict errors differ from deterministic errors")

    missing: list[str] = []
    for requirement in expected.expect.errors_include:
        matched = any(
            finding.code == requirement.code
            and finding.location.startswith(requirement.location_prefix)
            for finding in verdict.errors
        )
        if not matched:
            missing.append(f"{requirement.code}@{requirement.location_prefix}")

    passed = not details and not missing
    return CorpusCaseResult(
        case=case_dir.name,
        passed=passed,
        actual_status=verdict.status,
        missing=missing,
        details=details,
        actual_errors=verdict.errors,
    )


def run_rejection_corpus(
    specs_root: Path | None = None,
    manifest: GoldenPathManifest | None = None,
) -> CorpusReport:
    """Runs deterministic validation over every rejection corpus case without writing artifacts."""

    root = Path(specs_root) if specs_root is not None else _default_specs_root()
    rejections_dir = root / "corpus" / "rejections"
    if not rejections_dir.is_dir() and root.name == "rejections":
        rejections_dir = root
    golden = manifest if manifest is not None else load_template_manifest()
    case_dirs = (
        sorted(path for path in rejections_dir.iterdir() if path.is_dir())
        if rejections_dir.is_dir()
        else []
    )
    return CorpusReport(cases=[_run_case(case_dir, golden) for case_dir in case_dirs])
