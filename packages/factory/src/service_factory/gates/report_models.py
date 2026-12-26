"""Typed RunReport, gate-evidence facts contract and manual-edit measurement models."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from service_factory.gates.evidence import GateEvidence

GATE_NAMES: dict[str, str] = {
    "G1": "spec_validated",
    "G2": "plan_approved",
    "G3": "static_quality",
    "G4": "unit_tests",
    "G5": "integration_tests",
    "G6": "container_build",
    "G7": "deploy_ready",
    "G8": "smoke_e2e",
    "G9": "observability",
}
REQUIRED_GATE_IDS: tuple[str, ...] = tuple(GATE_NAMES)

REQUIRED_FACTS_BY_GATE: dict[str, tuple[str, ...]] = {
    "G1": ("verdict_status", "error_count", "spec_digest", "matches_spec_digest"),
    "G2": (
        "plan_valid",
        "dod_preview_valid",
        "coverage_valid",
        "approval_decision",
        "spec_digest",
        "plan_digest",
        "dod_digest",
        "template_manifest_digest",
        "digests_match",
        "factory_version",
        "factory_version_match",
    ),
    "G3": ("commands",),
    "G4": (
        "tests",
        "passed",
        "failed",
        "errors",
        "skipped",
        "parse_ok",
        "junit",
    ),
    "G5": (
        "tests",
        "passed",
        "failed",
        "errors",
        "skipped",
        "parse_ok",
        "junit",
        "http_tests",
        "kafka_tests",
        "contract_schema_tests",
    ),
    "G6": ("build_ok", "image_digest"),
    "G7": ("target_kind", "healthy", "deploy_ok", "ready_ok"),
    "G8": (
        "target_kind",
        "run_marker",
        "http_smoke_checks",
        "kafka_event_checks",
        "passed_checks",
        "all_passed",
        "checks",
    ),
    "G9": ("target_kind", "required_series_present"),
}
REQUIRED_FACTS_BY_TARGET: dict[str, dict[str, tuple[str, ...]]] = {
    "G7": {
        "local": ("target_kind", "healthy", "deploy_ok", "ready_ok"),
        "kubernetes": (
            "target_kind",
            "healthy",
            "deploy_ok",
            "ready_ok",
            "sync_revision",
            "release_commit",
            "sync_revision_match",
            "image_digest",
            "g6_image_digest",
            "image_digest_match",
            "ready_replicas",
        ),
    },
    "G9": {
        "local": (
            "target_kind",
            "required_series_present",
            "missing_series",
            "dashboard_valid",
            "dashboard_queries",
            "dashboard_missing_series",
        ),
        "kubernetes": (
            "target_kind",
            "required_series_present",
            "missing_series",
            "dashboard_configmap_applied",
            "dashboard_configmap_name",
            "namespace",
            "dashboard_queries",
        ),
    },
}


class ReportSpec(BaseModel):
    """Service identity and normalized spec digest."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1)
    digest: str = Field(min_length=1)


class ReportValidation(BaseModel):
    """Validation verdict status and committed verdict digest."""

    model_config = ConfigDict(extra="forbid")

    status: str = Field(min_length=1)
    digest: str


class ReportApproval(BaseModel):
    """Recorded human approval binding."""

    model_config = ConfigDict(extra="forbid")

    decision: str
    approver: str
    decided_at: str
    spec_digest: str
    plan_digest: str
    dod_digest: str
    template_manifest_digest: str
    factory_version: str


class ReportTarget(BaseModel):
    """Selected release target identity."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["local", "kubernetes"]
    namespace: str | None = None


class ReportMetrics(BaseModel):
    """Harness metrics summary embedded in the report plus snapshot links."""

    model_config = ConfigDict(extra="forbid")

    summary: dict[str, Any]
    metrics_json: str
    metrics_prom: str


class ManualEditEntry(BaseModel):
    """One unexplained workspace delta or unaccounted canonical source file."""

    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1)
    reason: Literal["unexplained_delta", "unaccounted_source_file", "missing_attributed_file"]
    expected_sha256: str | None = None
    actual_sha256: str | None = None


class ManualEdits(BaseModel):
    """Measured manual edits: count and listed entries."""

    model_config = ConfigDict(extra="forbid")

    count: int = Field(ge=0)
    entries: list[ManualEditEntry]


class RunReport(BaseModel):
    """Machine-verifiable DoD run report with exact AD-12 top-level fields."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["1"]
    run_id: str = Field(min_length=1)
    mode: Literal["scripted", "live"]
    factory_version: str = Field(min_length=1)
    created_at: str = Field(min_length=1)
    spec: ReportSpec
    validation: ReportValidation
    approval: ReportApproval
    target: ReportTarget
    limits: dict[str, Any]
    gates: list[GateEvidence]
    metrics: ReportMetrics
    manual_edits: ManualEdits
    overall: Literal["pass", "fail"]


__all__ = [
    "GATE_NAMES",
    "REQUIRED_FACTS_BY_GATE",
    "REQUIRED_FACTS_BY_TARGET",
    "REQUIRED_GATE_IDS",
    "ManualEditEntry",
    "ManualEdits",
    "ReportApproval",
    "ReportMetrics",
    "ReportSpec",
    "ReportTarget",
    "ReportValidation",
    "RunReport",
]
