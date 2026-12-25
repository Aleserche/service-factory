"""Generic artifact envelope shared by all factory stages."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


def utc_now() -> str:
    """RFC 3339 UTC timestamp ending in Z."""
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class ArtifactEnvelope(BaseModel):
    """File-level envelope wrapping a stage artifact payload."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["1"] = "1"
    run_id: str = Field(min_length=1)
    stage: str = Field(min_length=1)
    artifact_type: str = Field(min_length=1)
    created_at: str = Field(default_factory=utc_now)
    payload: Any
