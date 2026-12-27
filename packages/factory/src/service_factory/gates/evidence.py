"""Gate evidence model shared by verifier gates and the later DoD report."""

from __future__ import annotations

import json
from pathlib import Path
from tempfile import NamedTemporaryFile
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


def write_gate_evidence_file(
    run_dir: str | Path,
    gate: GateEvidence,
    redactor: Any,
    *,
    attempt: int = 0,
) -> str:
    """Atomically writes redacted gate evidence JSON and returns its relative path."""

    evidence_dir = Path(run_dir) / "evidence" / f"attempt-{attempt}"
    evidence_dir.mkdir(parents=True, exist_ok=True)
    payload = redactor.redact_value(gate.model_dump(mode="json"))
    target = evidence_dir / f"{gate.gate_id}.json"
    temporary = NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=evidence_dir, suffix=".tmp", delete=False
    )
    temporary_path = Path(temporary.name)
    try:
        with temporary:
            temporary.write(json.dumps(payload, indent=2, sort_keys=True) + "\n")
        temporary_path.replace(target)
    finally:
        temporary_path.unlink(missing_ok=True)
    return target.relative_to(run_dir).as_posix()
