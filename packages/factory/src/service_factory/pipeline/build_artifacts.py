"""Typed build and verification artifacts committed by E02 stages."""

from __future__ import annotations

from typing import Literal

from factory_harness.tools.policy import FileDigest
from pydantic import BaseModel, ConfigDict, Field

from service_factory.gates.evidence import GateEvidence


class BuildManifest(BaseModel):
    """Builder stage output: model-written files and protected file confirmation."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["1"] = "1"
    service_name: str = Field(min_length=1)
    spec_digest: str = Field(min_length=1)
    model_written_files: list[FileDigest] = Field(default_factory=list)
    protected_files: list[FileDigest] = Field(default_factory=list)
    protected_hashes_unchanged: bool


class VerificationReport(BaseModel):
    """Verifier stage output: deterministic gate results and repair attempt count."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["1"] = "1"
    service_name: str = Field(min_length=1)
    spec_digest: str = Field(min_length=1)
    status: Literal["pass", "fail"]
    gates: list[GateEvidence] = Field(default_factory=list)
    repair_attempts: int = Field(ge=0)
    stop_reason: Literal["repeated_verifier_failure"] | None = None
    protected_hashes_unchanged: bool


__all__ = ["BuildManifest", "VerificationReport"]
