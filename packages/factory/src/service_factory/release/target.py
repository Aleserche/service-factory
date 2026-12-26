"""ReleaseTarget port and typed results shared by local and lab targets."""

from __future__ import annotations

from typing import Any, Literal, Protocol, runtime_checkable

from factory_harness.tools.policy import FileDigest
from pydantic import BaseModel, ConfigDict, Field


class ReleaseTargetUnavailable(RuntimeError):
    """Raised when the configured release target is unavailable or misconfigured."""

    error_code = "target_unavailable"


class BuildImageResult(BaseModel):
    """Outcome of building the service container image."""

    model_config = ConfigDict(extra="forbid")

    ok: bool
    image_digest: str | None = None
    image_tag: str | None = None
    command: str = ""
    exit_code: int | None = None
    facts: dict[str, Any] = Field(default_factory=dict)
    artifacts: list[FileDigest] = Field(default_factory=list)


class DeployResult(BaseModel):
    """Outcome of deploying the built image to a target."""

    model_config = ConfigDict(extra="forbid")

    ok: bool
    target_kind: Literal["local", "kubernetes"] = "local"
    command: str = ""
    exit_code: int | None = None
    facts: dict[str, Any] = Field(default_factory=dict)
    artifacts: list[FileDigest] = Field(default_factory=list)


class ReadyResult(BaseModel):
    """Outcome of waiting for the deployed target to become healthy/ready."""

    model_config = ConfigDict(extra="forbid")

    ok: bool
    command: str = ""
    exit_code: int | None = None
    facts: dict[str, Any] = Field(default_factory=dict)
    artifacts: list[FileDigest] = Field(default_factory=list)


class SmokeCheckResult(BaseModel):
    """One spec DoD HTTP or Kafka check executed by a release target."""

    model_config = ConfigDict(extra="forbid")

    check_id: str = Field(min_length=1)
    check_type: Literal["http_smoke", "kafka_event"]
    passed: bool
    facts: dict[str, Any] = Field(default_factory=dict)


class SmokeResult(BaseModel):
    """Outcome of executing every spec DoD smoke check with a unique run marker."""

    model_config = ConfigDict(extra="forbid")

    ok: bool
    run_marker: str = Field(min_length=1)
    checks: list[SmokeCheckResult] = Field(default_factory=list)
    command: str = ""
    exit_code: int | None = None
    facts: dict[str, Any] = Field(default_factory=dict)
    artifacts: list[FileDigest] = Field(default_factory=list)


class ObservabilityResult(BaseModel):
    """Outcome of checking /metrics series and the generated dashboard."""

    model_config = ConfigDict(extra="forbid")

    ok: bool
    command: str = ""
    exit_code: int | None = None
    facts: dict[str, Any] = Field(default_factory=dict)
    artifacts: list[FileDigest] = Field(default_factory=list)


@runtime_checkable
class ReleaseTarget(Protocol):
    """Deterministic release target called by the release_verify stage."""

    target_kind: Literal["local", "kubernetes"]

    def build_image(self) -> BuildImageResult:
        """Build (and optionally push) the service image."""
        ...

    def deploy(self, build: BuildImageResult) -> DeployResult:
        """Deploy the built image to the target environment."""
        ...

    def wait_ready(self, build: BuildImageResult, deploy: DeployResult) -> ReadyResult:
        """Wait until the deployed target reports readiness/health."""
        ...

    def smoke(self, build: BuildImageResult, ready: ReadyResult) -> SmokeResult:
        """Execute the spec DoD smoke checks against the deployed service."""
        ...

    def observability_check(
        self,
        build: BuildImageResult,
        ready: ReadyResult,
        smoke: SmokeResult,
    ) -> ObservabilityResult:
        """Check /metrics series and the dashboard after smoke."""
        ...


__all__ = [
    "BuildImageResult",
    "DeployResult",
    "ObservabilityResult",
    "ReadyResult",
    "ReleaseTarget",
    "ReleaseTargetUnavailable",
    "SmokeCheckResult",
    "SmokeResult",
]
