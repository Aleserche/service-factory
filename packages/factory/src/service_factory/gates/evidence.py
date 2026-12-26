"""Gate evidence model shared by verifier gates and the later DoD report."""

from __future__ import annotations

from typing import Any, Literal

from factory_harness.tools.policy import FileDigest
from pydantic import BaseModel, ConfigDict, Field


class GateEvidence(BaseModel):
    """Machine-verifiable evidence record for one DoD gate."""

    model_config = ConfigDict(extra="forbid")

    gate_id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    status: Literal["pass", "fail", "not_run"]
    required: bool = True
    started_at: str = Field(min_length=1)
    finished_at: str = Field(min_length=1)
    command: str = ""
    exit_code: int | None = None
    facts: dict[str, Any] = Field(default_factory=dict)
    artifacts: list[FileDigest] = Field(default_factory=list)


__all__ = ["GateEvidence"]
