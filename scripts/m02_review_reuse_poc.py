"""Deterministic M02 review-reuse proof of concept.

Research-only evidence identity and invalidation rules derived from the M02 ADR.
This module is NOT imported by the production acceptance pipeline and does not
integrate review reuse into gating or generation.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

CONTEXT_KEY = "context_identity"
SUBJECT_KEY = "subject_identity"


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def digest(value: Any) -> str:
    return "sha256:" + hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def record_digest(record: dict[str, Any]) -> str:
    payload = {key: value for key, value in record.items() if key != "integrity_digest"}
    return digest(payload)


def seal_record(record: dict[str, Any]) -> dict[str, Any]:
    sealed = dict(record)
    sealed["integrity_digest"] = record_digest(sealed)
    return sealed


def current_identity(
    *,
    unit_kind: str,
    unit_id: str,
    scope: list[str],
    files: dict[str, str],
    dependency_closure: dict[str, str],
    factory_git_sha: str,
    template_manifest_digest: str,
    spec_digest: str,
    contracts_digest: str,
    config_digest: str,
    assumptions_digest: str,
    topology_digest: str,
    runtime_digest: str,
    capabilities_digest: str,
    rubric_digest: str,
    protocol_digest: str,
    reviewer_identity: str,
    evidence_epoch: int,
    source_scan_complete: bool = True,
    symlink_paths: list[str] | None = None,
    dependency_resolution_complete: bool = True,
) -> dict[str, dict[str, Any]]:
    return {
        SUBJECT_KEY: {
            "scope": sorted(scope),
            "files_digest": digest(dict(sorted(files.items()))),
            "dependency_closure_digest": digest(dict(sorted(dependency_closure.items()))),
            "source_scan_complete": source_scan_complete,
            "symlink_paths": sorted(symlink_paths or []),
            "dependency_resolution_complete": dependency_resolution_complete,
        },
        CONTEXT_KEY: {
            "unit_kind": unit_kind,
            "unit_id": unit_id,
            "factory_git_sha": factory_git_sha,
            "template_manifest_digest": template_manifest_digest,
            "spec_digest": spec_digest,
            "contracts_digest": contracts_digest,
            "config_digest": config_digest,
            "assumptions_digest": assumptions_digest,
            "topology_digest": topology_digest,
            "runtime_digest": runtime_digest,
            "capabilities_digest": capabilities_digest,
            "rubric_digest": rubric_digest,
            "protocol_digest": protocol_digest,
            "reviewer_identity": reviewer_identity,
            "evidence_epoch": evidence_epoch,
        },
    }


def build_review_record(
    current: dict[str, dict[str, Any]],
    *,
    findings: list[dict[str, Any]] | None = None,
    artifacts: dict[str, str] | None = None,
    scores: dict[str, float] | None = None,
    verdict: str | None = None,
) -> dict[str, Any]:
    return seal_record(
        {
            "schema_version": "1",
            "unit_kind": current[CONTEXT_KEY]["unit_kind"],
            "unit_id": current[CONTEXT_KEY]["unit_id"],
            "subject_identity": current[SUBJECT_KEY],
            "context_identity": current[CONTEXT_KEY],
            "findings": findings or [],
            "artifacts": artifacts or {},
            "scores": scores or {},
            "verdict": verdict,
        }
    )


def _safe_artifact_path(path: str) -> bool:
    if not isinstance(path, str) or not path or path.startswith("/") or "\\" in path:
        return False
    return ".." not in path.split("/")


def _verify_artifacts(record: dict[str, Any], current_artifacts: dict[str, str]) -> list[str]:
    problems: list[str] = []
    for path, expected_digest in sorted(record.get("artifacts", {}).items()):
        if not _safe_artifact_path(path):
            problems.append(f"path_outside_root:{path}")
            continue
        actual = current_artifacts.get(path)
        if actual is None:
            problems.append(f"artifact_missing:{path}")
        elif actual != expected_digest:
            problems.append(f"artifact_digest_mismatch:{path}")
    return problems


def reuse_unit(
    cached: dict[str, Any],
    current: dict[str, dict[str, Any]],
    *,
    current_artifacts: dict[str, str],
) -> dict[str, Any]:
    reasons: list[str] = []
    if not isinstance(cached, dict):
        return {"reusable": False, "reasons": ["corrupt_record"], "reusable_scope": None}
    if cached.get("integrity_digest") != record_digest(cached):
        reasons.append("tampered_record_integrity")
    cached_subject = cached.get("subject_identity", {})
    cached_context = cached.get("context_identity", {})
    if cached_subject.get("files_digest") != current[SUBJECT_KEY]["files_digest"]:
        reasons.append("subject_digest_changed")
    if cached_subject.get("scope") != current[SUBJECT_KEY]["scope"]:
        reasons.append("scope_changed")
    if (
        cached_subject.get("dependency_closure_digest")
        != current[SUBJECT_KEY]["dependency_closure_digest"]
    ):
        reasons.append("dependency_closure_changed")
    if (
        cached_subject.get("source_scan_complete") is not True
        or current[SUBJECT_KEY].get("source_scan_complete") is not True
    ):
        reasons.append("incomplete_scan")
    if cached_subject.get("symlink_paths") or current[SUBJECT_KEY].get("symlink_paths"):
        reasons.append("symlink_present")
    if (
        cached_subject.get("dependency_resolution_complete") is not True
        or current[SUBJECT_KEY].get("dependency_resolution_complete") is not True
    ):
        reasons.append("missing_dependency")
    for key in (
        "unit_kind",
        "unit_id",
        "factory_git_sha",
        "template_manifest_digest",
        "spec_digest",
        "contracts_digest",
        "config_digest",
        "assumptions_digest",
        "topology_digest",
        "runtime_digest",
        "capabilities_digest",
        "rubric_digest",
        "protocol_digest",
        "reviewer_identity",
        "evidence_epoch",
    ):
        if cached_context.get(key) != current[CONTEXT_KEY].get(key):
            reasons.append(f"{key}_changed")
    reasons.extend(_verify_artifacts(cached, current_artifacts))
    return {
        "reusable": not reasons,
        "reasons": sorted(set(reasons)),
        "reusable_scope": "unit_evidence_only" if not reasons else None,
    }


def reusable_confirmed_findings(
    cached: dict[str, Any],
    current: dict[str, dict[str, Any]],
    *,
    current_artifacts: dict[str, str],
) -> list[dict[str, Any]]:
    """Returns only confirmed findings whose evidence context still matches."""

    if cached.get("integrity_digest") != record_digest(cached):
        return []
    if _verify_artifacts(cached, current_artifacts):
        return []
    reusable: list[dict[str, Any]] = []
    for finding in cached.get("findings", []):
        if finding.get("status") != "confirmed":
            continue
        finding_context = finding.get("context_identity", {})
        # Findings are context-sensitive: rubric, assumptions, topology and
        # dependency/subject digests must still apply. Never propagate severity across
        # a different operational context.
        if finding_context != current[CONTEXT_KEY]:
            continue
        if finding.get("subject_digest") != digest(current[SUBJECT_KEY]):
            continue
        reusable.append(
            {
                "id": finding["id"],
                "failure_class": finding["failure_class"],
                "source_severity": finding["severity"],
                "evidence_anchor": finding["evidence_anchor"],
                "provenance": "inherited_unverified",
                "reused_as": "confirmed_finding_input",
            }
        )
    return reusable


def acceptance_reuse_decision() -> dict[str, Any]:
    """Acceptance is never a cache hit; it is recomputed from current evidence."""

    return {
        "reusable": False,
        "reason": "acceptance_adjudication_always_recomputed",
    }


def _identity(**overrides: Any) -> dict[str, dict[str, Any]]:
    base: dict[str, Any] = {
        "unit_kind": "shared_component_review",
        "unit_id": "component:kafka-adapter",
        "scope": ["src/service/adapters/outbound/kafka.py"],
        "files": {"src/service/adapters/outbound/kafka.py": "sha256:aaa"},
        "dependency_closure": {"consumer-poller": "sha256:dep1"},
        "factory_git_sha": "commit-abc",
        "template_manifest_digest": "sha256:tmpl",
        "spec_digest": "sha256:spec",
        "contracts_digest": "sha256:contracts",
        "config_digest": "sha256:config",
        "assumptions_digest": "sha256:assumptions",
        "topology_digest": "sha256:topology",
        "runtime_digest": "sha256:runtime",
        "capabilities_digest": "sha256:caps",
        "rubric_digest": "sha256:rubric-v2",
        "protocol_digest": "sha256:protocol",
        "reviewer_identity": "reviewer-a",
        "evidence_epoch": 7,
    }
    base.update(overrides)
    return current_identity(**base)


def self_test() -> dict[str, Any]:
    current = _identity()
    artifacts = {"reviews/R1.md": "sha256:evidence"}
    finding = {
        "id": "NEW-01",
        "failure_class": "worker-pool-probe-starvation",
        "severity": "High",
        "status": "confirmed",
        "evidence_anchor": "src/service/adapters/outbound/kafka.py:140",
        "subject_digest": digest(current[SUBJECT_KEY]),
        "context_identity": current[CONTEXT_KEY],
    }
    cached = build_review_record(
        current,
        findings=[finding],
        artifacts=artifacts,
        scores={"Correctness & robustness": 6.0},
        verdict="Accepted",
    )
    cases: dict[str, dict[str, Any]] = {}
    cases["positive_exact_match"] = reuse_unit(cached, current, current_artifacts=artifacts)
    cases["different_operational_assumptions"] = reuse_unit(
        cached,
        _identity(assumptions_digest="sha256:assumptions-unbounded"),
        current_artifacts=artifacts,
    )
    cases["dependency_changed_component_same"] = reuse_unit(
        cached,
        _identity(dependency_closure={"consumer-poller": "sha256:dep2"}),
        current_artifacts=artifacts,
    )
    cases["rubric_changed"] = reuse_unit(
        cached, _identity(rubric_digest="sha256:rubric-v3"), current_artifacts=artifacts
    )
    cases["configuration_changed"] = reuse_unit(
        cached, _identity(config_digest="sha256:config-2"), current_artifacts=artifacts
    )
    cases["stale_evidence_epoch"] = reuse_unit(
        cached, _identity(evidence_epoch=8), current_artifacts=artifacts
    )
    tampered = json.loads(json.dumps(cached))
    tampered["verdict"] = "Rejected"
    cases["evidence_tampering"] = reuse_unit(tampered, current, current_artifacts=artifacts)
    cases["artifact_tampering"] = reuse_unit(
        cached,
        current,
        current_artifacts={"reviews/R1.md": "sha256:tampered"},
    )
    cases["different_topology"] = reuse_unit(
        cached, _identity(topology_digest="sha256:topology-3-replicas"), current_artifacts=artifacts
    )
    cases["same_code_different_context_finding_not_reused"] = reusable_confirmed_findings(
        cached,
        _identity(topology_digest="sha256:topology-3-replicas"),
        current_artifacts=artifacts,
    )
    cases["path_traversal_artifact"] = reuse_unit(
        cached,
        current,
        current_artifacts={"../outside": "sha256:evidence"},
    )
    traversal_record = build_review_record(
        current, artifacts={"../escape": "sha256:evidence"}, findings=[finding]
    )
    cases["path_traversal_artifact_sealed"] = reuse_unit(
        traversal_record, current, current_artifacts={"../escape": "sha256:evidence"}
    )
    cases["missing_artifact"] = reuse_unit(cached, current, current_artifacts={})
    cases["corrupt_record"] = reuse_unit(["not-a-record"], current, current_artifacts=artifacts)
    cases["incomplete_scan"] = reuse_unit(
        cached, _identity(source_scan_complete=False), current_artifacts=artifacts
    )
    cases["symlink_present"] = reuse_unit(
        cached, _identity(symlink_paths=["src/link"]), current_artifacts=artifacts
    )
    cases["missing_dependency_resolution"] = reuse_unit(
        cached,
        _identity(dependency_resolution_complete=False),
        current_artifacts=artifacts,
    )
    provenance_tampered = json.loads(json.dumps(cached))
    provenance_tampered["findings"][0]["provenance"] = "forged"
    cases["provenance_tampering"] = reuse_unit(
        provenance_tampered, current, current_artifacts=artifacts
    )
    cases["confirmed_finding_reused_when_context_matches"] = reusable_confirmed_findings(
        cached, current, current_artifacts=artifacts
    )
    cases["service_verdict_not_reused"] = acceptance_reuse_decision()
    expected = {
        "positive_exact_match": True,
        "different_operational_assumptions": False,
        "dependency_changed_component_same": False,
        "rubric_changed": False,
        "configuration_changed": False,
        "stale_evidence_epoch": False,
        "evidence_tampering": False,
        "artifact_tampering": False,
        "different_topology": False,
        "path_traversal_artifact": False,
        "path_traversal_artifact_sealed": False,
        "missing_artifact": False,
        "corrupt_record": False,
        "incomplete_scan": False,
        "symlink_present": False,
        "missing_dependency_resolution": False,
        "provenance_tampering": False,
        "same_code_different_context_finding_not_reused": False,
        "confirmed_finding_reused_when_context_matches": True,
        "service_verdict_not_reused": False,
    }
    failures: list[str] = []
    for name, want in expected.items():
        result = cases[name]
        got = (
            result["reusable"]
            if isinstance(result, dict) and "reusable" in result
            else bool(result)
        )
        if got != want:
            failures.append(f"{name}: expected reusable={want}, got {result!r}")
    if cases["positive_exact_match"]["reusable_scope"] != "unit_evidence_only":
        failures.append("full unit reuse must not claim acceptance")
    return {
        "schema_version": "1",
        "poc": "review_reuse_identity",
        "passed": not failures,
        "cases": cases,
        "failures": failures,
    }


if __name__ == "__main__":
    result = self_test()
    print(json.dumps(result, indent=2, sort_keys=True))
    raise SystemExit(0 if result["passed"] else 1)
