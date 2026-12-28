from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]
POC_PATH = REPO_ROOT / "scripts" / "m02_review_reuse_poc.py"


def _load_poc() -> Any:
    spec = importlib.util.spec_from_file_location("m02_review_reuse_poc", POC_PATH)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_review_reuse_poc_negative_and_positive_cases() -> None:
    module = _load_poc()
    result = module.self_test()
    assert result["passed"] is True, result["failures"]
    assert result["cases"]["positive_exact_match"]["reusable"] is True
    assert result["cases"]["positive_exact_match"]["reusable_scope"] == "unit_evidence_only"
    for case in (
        "different_operational_assumptions",
        "dependency_changed_component_same",
        "rubric_changed",
        "configuration_changed",
        "stale_evidence_epoch",
        "evidence_tampering",
        "artifact_tampering",
        "different_topology",
        "path_traversal_artifact",
        "path_traversal_artifact_sealed",
        "missing_artifact",
        "corrupt_record",
        "incomplete_scan",
        "symlink_present",
        "missing_dependency_resolution",
        "provenance_tampering",
        "service_verdict_not_reused",
    ):
        assert result["cases"][case]["reusable"] is False, case
    assert result["cases"]["same_code_different_context_finding_not_reused"] == []
    reused = result["cases"]["confirmed_finding_reused_when_context_matches"]
    assert len(reused) == 1
    assert reused[0]["provenance"] == "inherited_unverified"
    assert reused[0]["reused_as"] == "confirmed_finding_input"
    assert "severity" not in reused[0]
