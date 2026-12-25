"""Typed artifact file persistence with envelope, redaction and SHA-256 digest."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from factory_harness.digests import canonical_json, sha256_bytes
from factory_harness.redaction import Redactor
from factory_harness.state.envelope import ArtifactEnvelope, utc_now

_SAFE_SEGMENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")


class ArtifactMeta(BaseModel):
    """Metadata row for one persisted artifact; bytes live in a file."""

    model_config = ConfigDict(extra="forbid")

    run_id: str | None = None
    stage: str = Field(min_length=1)
    artifact_type: str = Field(min_length=1)
    path: str = Field(min_length=1)
    sha256: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    created_at: str = Field(default_factory=utc_now)


def _validate_segment(value: str, label: str) -> str:
    if not _SAFE_SEGMENT.fullmatch(value):
        raise ValueError(f"invalid {label}: {value!r}")
    return value


class ArtifactStore:
    """Writes redacted ArtifactEnvelope JSON files under a run directory."""

    def __init__(
        self,
        run_dir: str | Path,
        run_id: str,
        redactor: Redactor | None = None,
    ) -> None:
        self.run_dir = Path(run_dir)
        self.run_id = run_id
        self.redactor = redactor or Redactor()

    def relative_path(self, stage: str, artifact_type: str) -> str:
        _validate_segment(stage, "stage")
        _validate_segment(artifact_type, "artifact_type")
        return f"artifacts/{stage}/{artifact_type}.json"

    def path_for(self, stage: str, artifact_type: str) -> Path:
        return self.run_dir / self.relative_path(stage, artifact_type)

    def write(
        self,
        stage: str,
        artifact_type: str,
        payload: Any,
        *,
        created_at: str | None = None,
    ) -> ArtifactMeta:
        """Redacts, wraps, writes and hashes an artifact; returns its metadata."""
        envelope = ArtifactEnvelope(
            run_id=self.run_id,
            stage=stage,
            artifact_type=artifact_type,
            created_at=created_at or utc_now(),
            payload=payload,
        )
        redacted = self.redactor.redact_value(envelope.model_dump(mode="json"))
        data = canonical_json(redacted).encode("utf-8")
        path = self.path_for(stage, artifact_type)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = path.with_name(f"{path.name}.tmp")
        tmp_path.write_bytes(data)
        tmp_path.replace(path)
        return ArtifactMeta(
            run_id=self.run_id,
            stage=stage,
            artifact_type=artifact_type,
            path=self.relative_path(stage, artifact_type),
            sha256=sha256_bytes(data),
            created_at=envelope.created_at,
        )
