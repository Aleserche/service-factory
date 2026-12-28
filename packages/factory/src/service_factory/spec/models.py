"""Typed spec models, validation findings and verdict helpers."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Annotated, Any, Literal

from factory_harness.digests import canonical_sha256
from pydantic import BaseModel, ConfigDict, Field


class ApiResponse(BaseModel):
    """Normalized JSON response declared by an OpenAPI operation."""

    model_config = ConfigDict(extra="forbid")

    status_code: int = Field(ge=100, le=599)
    description: str | None = None
    content_type: str | None = None
    body_schema: dict[str, Any] | None = None


class ApiOperation(BaseModel):
    """Normalized OpenAPI operation."""

    model_config = ConfigDict(extra="forbid")

    method: str
    path: str
    operation_id: str | None = None
    summary: str | None = None
    request_schema: dict[str, Any] | None = None
    responses: list[ApiResponse] = Field(default_factory=list)


class EventSpec(BaseModel):
    """Normalized event contract entry."""

    model_config = ConfigDict(extra="forbid")

    name: str
    role: Literal["produced", "consumed"]
    topic: str
    key: str
    schema_version: int = Field(ge=1)
    payload_schema: dict[str, Any]


class HttpSmokeCheck(BaseModel):
    """Normalized HTTP smoke DoD check."""

    model_config = ConfigDict(extra="forbid")

    id: str
    type: Literal["http_smoke"] = "http_smoke"
    method: str
    path: str
    request_body: dict[str, Any] | None = None
    expect_status: int = Field(ge=100, le=599)
    expect_json_fields: dict[str, Any] = Field(default_factory=dict)
    capture: dict[str, str] = Field(default_factory=dict)


class KafkaEventCheck(BaseModel):
    """Normalized Kafka event DoD check."""

    model_config = ConfigDict(extra="forbid")

    id: str
    type: Literal["kafka_event"] = "kafka_event"
    after: str
    event: str
    key: str | None = None
    match: dict[str, Any] = Field(default_factory=dict)
    timeout_s: int = Field(default=30, gt=0)


DodCheck = Annotated[HttpSmokeCheck | KafkaEventCheck, Field(discriminator="type")]


class NormalizedSpec(BaseModel):
    """Canonical parsed spec consumed by downstream stages."""

    model_config = ConfigDict(extra="forbid")

    schema_version: str = "1"
    spec_digest: str = ""
    api_version: str = "service-factory/v1"
    service_name: str
    purpose: str
    requires: list[str]
    api: list[ApiOperation]
    events: list[EventSpec]
    dod: list[DodCheck]
    openapi_info: dict[str, str] | None = None


class CheckResult(BaseModel):
    """Recorded outcome of one deterministic validation rule."""

    model_config = ConfigDict(extra="forbid")

    rule_id: str
    status: Literal["pass", "fail"]


class ValidationFinding(BaseModel):
    """One itemized validation finding."""

    model_config = ConfigDict(extra="forbid")

    code: str
    rule_id: str
    location: str
    message: str
    feature: str | None = None
    severity: Literal["error", "warning"] = "error"


class ValidationVerdict(BaseModel):
    """Itemized validation verdict artifact payload."""

    model_config = ConfigDict(extra="forbid")

    schema_version: str = "1"
    spec_digest: str
    status: Literal["pass", "rejected"]
    errors: list[ValidationFinding] = Field(default_factory=list)
    warnings: list[ValidationFinding] = Field(default_factory=list)
    checks: list[CheckResult] = Field(default_factory=list)


@dataclass
class DeterministicValidation:
    """Result of running deterministic validation over a spec folder."""

    spec: NormalizedSpec | None
    checks: list[CheckResult] = field(default_factory=list)
    errors: list[ValidationFinding] = field(default_factory=list)
    warnings: list[ValidationFinding] = field(default_factory=list)
    spec_digest: str = ""


def compute_spec_digest(spec: NormalizedSpec) -> str:
    """Returns the canonical spec digest over normalized content.

    Presentation metadata (OpenAPI info title/version) is carried separately so the
    canonical semantic spec digest remains stable when only document metadata changes.
    """

    return canonical_sha256(spec.model_dump(mode="json", exclude={"spec_digest", "openapi_info"}))


def verdict_from_deterministic(
    result: DeterministicValidation,
    semantic_findings: list[ValidationFinding] | None = None,
) -> ValidationVerdict:
    """Builds a ValidationVerdict from deterministic results plus optional semantic findings."""

    semantic = list(semantic_findings or [])
    semantic_errors = [finding for finding in semantic if finding.severity == "error"]
    semantic_warnings = [finding for finding in semantic if finding.severity == "warning"]
    errors = [*result.errors, *semantic_errors]
    warnings = [*result.warnings, *semantic_warnings]
    status: Literal["pass", "rejected"] = "rejected" if errors else "pass"
    return ValidationVerdict(
        spec_digest=result.spec_digest,
        status=status,
        errors=errors,
        warnings=warnings,
        checks=list(result.checks),
    )
