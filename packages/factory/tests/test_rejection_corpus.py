from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from service_factory.spec.corpus import run_rejection_corpus

REPO_ROOT = Path(__file__).resolve().parents[3]
SPECS_ROOT = REPO_ROOT / "specs"
REJECTIONS = SPECS_ROOT / "corpus" / "rejections"


def _snapshot(root: Path) -> dict[str, bytes]:
    return {
        str(path.relative_to(root)): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def test_rejection_corpus_cases_reject_with_expected_codes_and_locations() -> None:
    before = _snapshot(REJECTIONS)
    report = run_rejection_corpus(SPECS_ROOT)
    after = _snapshot(REJECTIONS)

    assert len(report.cases) >= 9
    assert report.all_passed, report.format_failures()
    assert report.passed_count == len(report.cases)
    assert report.failed_cases == []

    case_names = {case.case for case in report.cases}
    assert {
        "schema-invalid-yaml",
        "invalid-service-name",
        "unsupported-capability",
        "openapi-unsupported-method",
        "openapi-security",
        "events-invalid-topic",
        "requires-contract-mismatch",
        "dod-missing-references",
        "dod-invalid-capture",
        "secret-in-spec",
        "private-address-in-spec",
        "private-ipv4-in-spec",
        "events-invalid-schema-type",
    } <= case_names
    for case in report.cases:
        assert case.actual_status == "rejected"
        assert case.actual_errors

    assert before == after
    for forbidden in ("workspace", "build", "dist", "runs"):
        assert not (REJECTIONS / forbidden).exists()
        assert not any(case_dir.joinpath(forbidden).exists() for case_dir in REJECTIONS.iterdir())


def test_rejection_corpus_runner_reports_failing_expectations(tmp_path: Path) -> None:
    case_dir = tmp_path / "specs" / "corpus" / "rejections" / "wrong-expectation"
    case_dir.mkdir(parents=True)
    shutil.copyfile(
        REJECTIONS / "schema-invalid-yaml" / "spec.yaml",
        case_dir / "spec.yaml",
    )
    (case_dir / "expected.yaml").write_text(
        "expect:\n"
        "  status: rejected\n"
        "  errors_include:\n"
        '    - {code: unsupported_feature, location_prefix: "spec.yaml:requires"}\n',
        encoding="utf-8",
    )

    report = run_rejection_corpus(tmp_path / "specs")
    assert not report.all_passed
    assert report.failed_cases and report.failed_cases[0].case == "wrong-expectation"
    failures = report.format_failures()
    assert "wrong-expectation" in failures
    assert "unsupported_feature@spec.yaml:requires" in failures
    with pytest.raises(AssertionError):
        report.assert_passed()


def test_empty_corpus_is_not_passing(tmp_path: Path) -> None:
    report = run_rejection_corpus(tmp_path / "specs")
    assert report.cases == []
    assert not report.all_passed
    with pytest.raises(AssertionError):
        report.assert_passed()
