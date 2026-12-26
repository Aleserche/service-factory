"""Typed ReleaseEvidence artifact payload for releases verified by any target."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from service_factory.release.target import (
    BuildImageResult,
    DeployResult,
    ObservabilityResult,
    ReadyResult,
    SmokeResult,
)


class ReleaseEvidence(BaseModel):
    """Complete deterministic release attempt evidence across G6-G9 inputs."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["1"] = "1"
    service_name: str = Field(min_length=1)
    spec_digest: str = Field(min_length=1)
    target_kind: Literal["local", "kubernetes"] = "local"
    status: Literal["pass", "fail"]
    build: BuildImageResult
    deploy: DeployResult | None = None
    ready: ReadyResult | None = None
    smoke: SmokeResult | None = None
    observability: ObservabilityResult | None = None


__all__ = ["ReleaseEvidence"]
