"""Human go/no-go approval records, digest binding and replay import."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from factory_harness.digests import canonical_sha256, sha256_bytes
from factory_harness.redaction import Redactor
from factory_harness.state.artifacts import ArtifactStore
from factory_harness.state.envelope import utc_now
from factory_harness.state.store import RunStore
from factory_harness.trace import record_trace_event
from factory_harness.version import FACTORY_VERSION
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from service_factory.golden_path.manifest import (
    GoldenPathManifest,
    load_template_manifest,
    template_manifest_digest,
)
from service_factory.pipeline.artifacts import (
    ARTIFACT_APPROVAL_RECORD,
    ARTIFACT_DOD_PREVIEW,
    ARTIFACT_NORMALIZED_SPEC,
    ARTIFACT_PLAN,
)

_RFC3339_Z_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z$")
_TARGET_SCOPE_DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")


class ApprovalError(RuntimeError):
    """Base error for approval recording, verification and replay."""

    error_code = "approval_error"

    def __init__(self, message: str | None = None) -> None:
        super().__init__(message or self.error_code)


class ApprovalDigestMismatchError(ApprovalError):
    """Raised when artifacts, approval rows or versions do not match."""

    error_code = "approval_digest_mismatch"


class ApprovalStateError(ApprovalError):
    """Raised when an approval action is not allowed for the current run state."""

    error_code = "approval_state_error"


class ApprovalReplayError(ApprovalError):
    """Raised when a pre-recorded approval artifact cannot be replayed."""

    error_code = "approval_replay_rejected"


class ApprovalArtifact(BaseModel):
    """Replayable, run-independent approval artifact payload."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["2"] = "2"
    target_scope_digest: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    decision: Literal["yes"] = "yes"
    spec_digest: str = Field(min_length=1)
    plan_digest: str = Field(min_length=1)
    dod_digest: str = Field(min_length=1)
    template_manifest_digest: str = Field(min_length=1)
    factory_version: str = Field(min_length=1)
    approver: str = Field(min_length=1)
    decided_at: str
    note: str = ""

    @field_validator("approver")
    @classmethod
    def _validate_approver(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("approver must be non-blank")
        return value

    @field_validator("decided_at")
    @classmethod
    def _validate_decided_at(cls, value: str) -> str:
        if not _RFC3339_Z_RE.fullmatch(value):
            raise ValueError("decided_at must be an RFC 3339 UTC timestamp ending in Z")
        try:
            _parse_timestamp(value)
        except ValueError as exc:
            raise ValueError(
                "decided_at must be a valid RFC 3339 UTC timestamp ending in Z"
            ) from exc
        return value


class RunDigests(BaseModel):
    """Digests and factory version bound to an approval record."""

    model_config = ConfigDict(extra="forbid")

    spec_digest: str
    plan_digest: str
    dod_digest: str
    template_manifest_digest: str
    factory_version: str


@dataclass
class ApprovalOutcome:
    """Result of recording an approval, rejection or imported approval."""

    run_id: str
    status: str
    decision: str
    record: dict[str, Any]
    pause_duration_s: float
    active_wall_s: float
    mode: str


def _is_scope_digest(value: Any) -> bool:
    return isinstance(value, str) and bool(_TARGET_SCOPE_DIGEST_RE.fullmatch(value))


def _parse_timestamp(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def pause_duration_seconds(run_row: dict[str, Any], decided_at: str) -> float:
    """Returns the human-gate pause duration in seconds, or 0 when not paused."""
    raw_config = run_row.get("config_json")
    try:
        config = raw_config if isinstance(raw_config, dict) else json.loads(raw_config or "{}")
    except TypeError, json.JSONDecodeError:
        return 0.0
    if not isinstance(config, dict):
        return 0.0
    paused_at = config.get("paused_at")
    if not isinstance(paused_at, str) or not paused_at:
        return 0.0
    try:
        paused = _parse_timestamp(paused_at)
        decided = _parse_timestamp(decided_at)
    except ValueError:
        return 0.0
    return max(0.0, (decided - paused).total_seconds())


def active_wall_seconds(run_row: dict[str, Any], decided_at: str) -> float:
    """Returns wall-clock seconds since run creation excluding human-gate pause."""
    try:
        created = _parse_timestamp(str(run_row["created_at"]))
        decided = _parse_timestamp(decided_at)
    except KeyError, TypeError, ValueError:
        return 0.0
    elapsed = max(0.0, (decided - created).total_seconds())
    return max(0.0, elapsed - pause_duration_seconds(run_row, decided_at))


def compute_run_digests(
    run_store: RunStore,
    run_dir: str | Path,
    run_id: str,
    *,
    manifest: GoldenPathManifest | None = None,
) -> RunDigests:
    """Computes the current digest binding from committed run artifacts."""
    run_path = Path(run_dir)
    artifacts = run_store.list_artifacts(run_id)
    by_key = {(row["stage"], row["artifact_type"]): row for row in artifacts}
    payloads: dict[tuple[str, str], dict[str, Any]] = {}
    required = (
        ("spec_gate", ARTIFACT_NORMALIZED_SPEC),
        ("planner", ARTIFACT_PLAN),
        ("planner", ARTIFACT_DOD_PREVIEW),
    )
    for key in required:
        row = by_key.get(key)
        if row is None:
            raise ApprovalDigestMismatchError(
                f"missing required artifact {key[0]}/{key[1]} for run {run_id}"
            )
        artifact_path = Path(str(row["path"]))
        if not artifact_path.is_absolute():
            artifact_path = run_path / artifact_path
        try:
            raw = artifact_path.read_bytes()
        except OSError as exc:
            raise ApprovalDigestMismatchError(
                f"artifact file missing for {key[0]}/{key[1]}: {row['path']}"
            ) from exc
        if sha256_bytes(raw) != row["sha256"]:
            raise ApprovalDigestMismatchError(f"artifact digest mismatch for {key[0]}/{key[1]}")
        try:
            document = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ApprovalDigestMismatchError(
                f"artifact {key[0]}/{key[1]} is not valid JSON"
            ) from exc
        if not isinstance(document, dict) or not isinstance(document.get("payload"), dict):
            raise ApprovalDigestMismatchError(f"artifact {key[0]}/{key[1]} has no object payload")
        payloads[key] = document["payload"]

    spec_payload = payloads[("spec_gate", ARTIFACT_NORMALIZED_SPEC)]
    spec_digest = spec_payload.get("spec_digest")
    if not isinstance(spec_digest, str) or not spec_digest:
        raise ApprovalDigestMismatchError("normalized spec artifact has no spec_digest")
    without_digest = {
        key: value
        for key, value in spec_payload.items()
        if key not in {"spec_digest", "openapi_info"}
    }
    if canonical_sha256(without_digest) != spec_digest:
        raise ApprovalDigestMismatchError("normalized spec payload does not match spec_digest")

    plan_payload = payloads[("planner", ARTIFACT_PLAN)]
    dod_payload = payloads[("planner", ARTIFACT_DOD_PREVIEW)]
    resolved_manifest = manifest if manifest is not None else load_template_manifest()
    return RunDigests(
        spec_digest=spec_digest,
        plan_digest=canonical_sha256(plan_payload),
        dod_digest=canonical_sha256(dod_payload),
        template_manifest_digest=template_manifest_digest(resolved_manifest),
        factory_version=FACTORY_VERSION,
    )


def _approval_payload(
    *,
    run_id: str,
    decision: str,
    digests: RunDigests,
    target_scope_digest: str | None,
    approver: str,
    decided_at: str,
    note: str,
    source_artifact_digest: str | None,
) -> dict[str, Any]:
    return {
        "schema_version": "2",
        "run_id": run_id,
        "decision": decision,
        "spec_digest": digests.spec_digest,
        "plan_digest": digests.plan_digest,
        "dod_digest": digests.dod_digest,
        "template_manifest_digest": digests.template_manifest_digest,
        "factory_version": digests.factory_version,
        "target_scope_digest": target_scope_digest,
        "approver": approver,
        "decided_at": decided_at,
        "note": note,
        "source_artifact_digest": source_artifact_digest,
    }


def _persist_approval_artifact(
    run_store: RunStore,
    run_dir: Path,
    run_id: str,
    payload: dict[str, Any],
    *,
    step: str,
    redactor: Redactor,
) -> Any:
    artifacts = ArtifactStore(run_dir, run_id, redactor)
    meta = artifacts.write("human_gate", ARTIFACT_APPROVAL_RECORD, payload)
    run_store.commit_step(run_id, "human_gate", step, {}, 0, [meta])
    return meta


def _decide_run(
    run_store: RunStore,
    run_dir: str | Path,
    run_id: str,
    *,
    decision: Literal["yes", "no"],
    approver: str,
    note: str,
    redactor: Redactor,
    decided_at: str | None,
    target_scope_digest: str | None = None,
    metadata_redactor: Redactor | None = None,
) -> ApprovalOutcome:
    if not approver.strip():
        raise ApprovalError("approver must be a non-empty name")
    if decision == "yes" and not _is_scope_digest(target_scope_digest):
        raise ApprovalError("target_scope_digest must match sha256:<64 hex>")
    run_row = run_store.get_run(run_id)
    allowed_statuses = {"paused_for_approval", "approved_pending_builder"}
    if run_row["status"] not in allowed_statuses:
        raise ApprovalStateError(
            f"cannot record approval decision for run status {run_row['status']!r}"
        )
    digests = compute_run_digests(run_store, run_dir, run_id)
    decided = decided_at or utc_now()
    _parse_timestamp(decided)
    pause_s = pause_duration_seconds(run_row, decided)
    active_s = active_wall_seconds(run_row, decided)
    metadata = metadata_redactor or redactor
    safe_approver = metadata.redact_text(approver)
    safe_note = metadata.redact_text(note)
    scope_digest = target_scope_digest if decision == "yes" else None
    run_store.record_approval(
        run_id,
        decision=decision,
        spec_digest=digests.spec_digest,
        plan_digest=digests.plan_digest,
        dod_digest=digests.dod_digest,
        template_manifest_digest=digests.template_manifest_digest,
        factory_version=digests.factory_version,
        approver=safe_approver,
        decided_at=decided,
        note=safe_note,
        source_artifact_digest=None,
    )
    payload = _approval_payload(
        run_id=run_id,
        decision=decision,
        digests=digests,
        target_scope_digest=scope_digest,
        approver=safe_approver,
        decided_at=decided,
        note=safe_note,
        source_artifact_digest=None,
    )
    step = "approval_yes" if decision == "yes" else "rejection"
    meta = _persist_approval_artifact(
        run_store,
        Path(run_dir),
        run_id,
        payload,
        step=step,
        redactor=redactor,
    )
    if decision == "yes":
        status = "approved_pending_builder"
        next_stage: str | None = "builder"
    else:
        status = "rejected_by_human"
        next_stage = None
    run_store.update_run(run_id, status=status, next_stage=next_stage)
    record_trace_event(
        run_store,
        run_id,
        {
            "ts": decided,
            "stage": "human_gate",
            "attempt": 1,
            "event": "approval",
            "status": decision,
            "duration_ms": int(round(pause_s * 1000)),
            "payload_digest": meta.sha256,
        },
        redactor=redactor,
    )
    if scope_digest is not None:
        record_trace_event(
            run_store,
            run_id,
            {
                "ts": decided,
                "stage": "human_gate",
                "attempt": 1,
                "event": "approval_scope",
                "status": decision,
                "payload_digest": scope_digest,
            },
            redactor=redactor,
        )
    record = run_store.latest_approval(run_id)
    assert record is not None
    return ApprovalOutcome(
        run_id=run_id,
        status=status,
        decision=decision,
        record=record,
        pause_duration_s=pause_s,
        active_wall_s=active_s,
        mode=str(run_row["mode"]),
    )


def approve_run(
    run_store: RunStore,
    run_dir: str | Path,
    run_id: str,
    *,
    approver: str,
    target_scope_digest: str,
    note: str = "",
    redactor: Redactor | None = None,
    metadata_redactor: Redactor | None = None,
    decided_at: str | None = None,
) -> ApprovalOutcome:
    """Records a digests-bound human approval and advances to approved_pending_builder."""
    return _decide_run(
        run_store,
        run_dir,
        run_id,
        decision="yes",
        approver=approver,
        note=note,
        redactor=redactor or Redactor(),
        decided_at=decided_at,
        target_scope_digest=target_scope_digest,
        metadata_redactor=metadata_redactor,
    )


def reject_run(
    run_store: RunStore,
    run_dir: str | Path,
    run_id: str,
    *,
    approver: str,
    note: str = "",
    redactor: Redactor | None = None,
    metadata_redactor: Redactor | None = None,
    decided_at: str | None = None,
) -> ApprovalOutcome:
    """Records a digests-bound human rejection and ends the run."""
    return _decide_run(
        run_store,
        run_dir,
        run_id,
        decision="no",
        approver=approver,
        note=note,
        redactor=redactor or Redactor(),
        decided_at=decided_at,
        metadata_redactor=metadata_redactor,
    )


def load_committed_approval_payload(
    run_store: RunStore,
    run_dir: str | Path,
    run_id: str,
    approval: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Returns the approved payload and artifact metadata bound to its checkpoint and row."""

    if approval.get("decision") != "yes":
        raise ApprovalDigestMismatchError("no approved approval record for run")
    expected_step = (
        "approval_yes" if approval.get("source_artifact_digest") is None else "approval_replay"
    )
    checkpoint = run_store.latest_checkpoint(
        run_id, stage="human_gate", artifact_type=ARTIFACT_APPROVAL_RECORD
    )
    if checkpoint is None or checkpoint.get("step") != expected_step:
        raise ApprovalDigestMismatchError("missing checkpoint for recorded approval decision")
    artifact_row = next(
        (
            row
            for row in run_store.list_artifacts(run_id)
            if row.get("stage") == "human_gate"
            and row.get("artifact_type") == ARTIFACT_APPROVAL_RECORD
        ),
        None,
    )
    if artifact_row is None:
        raise ApprovalDigestMismatchError("missing committed human_gate/approval_record artifact")
    if artifact_row.get("path") != checkpoint.get("artifact_path") or artifact_row.get(
        "sha256"
    ) != checkpoint.get("artifact_sha256"):
        raise ApprovalDigestMismatchError("approval artifact index does not match checkpoint")
    artifact_path = Path(str(artifact_row["path"]))
    if not artifact_path.is_absolute():
        artifact_path = Path(run_dir) / artifact_path
    try:
        raw = artifact_path.read_bytes()
    except OSError as exc:
        raise ApprovalDigestMismatchError(
            "missing committed human_gate/approval_record artifact file"
        ) from exc
    if sha256_bytes(raw) != artifact_row.get("sha256"):
        raise ApprovalDigestMismatchError("artifact digest mismatch for human_gate/approval_record")
    try:
        document = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ApprovalDigestMismatchError(
            "artifact human_gate/approval_record is not valid JSON"
        ) from exc
    if not isinstance(document, dict) or not isinstance(document.get("payload"), dict):
        raise ApprovalDigestMismatchError(
            "artifact human_gate/approval_record has no object payload"
        )
    if (
        document.get("run_id") != run_id
        or document.get("stage") != "human_gate"
        or document.get("artifact_type") != ARTIFACT_APPROVAL_RECORD
    ):
        raise ApprovalDigestMismatchError("approval artifact envelope does not match run binding")
    payload = document["payload"]
    binding_fields = (
        "run_id",
        "decision",
        "spec_digest",
        "plan_digest",
        "dod_digest",
        "template_manifest_digest",
        "factory_version",
        "approver",
        "decided_at",
        "note",
        "source_artifact_digest",
    )
    mismatched = [field for field in binding_fields if payload.get(field) != approval.get(field)]
    if mismatched:
        raise ApprovalDigestMismatchError(
            "approval artifact mismatch for fields: " + ", ".join(mismatched)
        )
    if payload.get("schema_version") != "2":
        raise ApprovalDigestMismatchError("approval artifact schema_version must be '2'")
    if not _is_scope_digest(payload.get("target_scope_digest")):
        raise ApprovalDigestMismatchError(
            "approval artifact target_scope_digest is missing or invalid"
        )
    return payload, artifact_row


def verify_recorded_approval(
    run_store: RunStore,
    run_dir: str | Path,
    run_id: str,
    *,
    target_scope_digest: str,
    manifest: GoldenPathManifest | None = None,
) -> dict[str, Any]:
    """Verifies the latest approval record against current artifacts without mutation."""
    latest = run_store.latest_approval(run_id)
    if latest is None:
        raise ApprovalDigestMismatchError("no approved approval record for run")
    payload, _ = load_committed_approval_payload(run_store, run_dir, run_id, latest)
    recorded_scope = payload["target_scope_digest"]
    if recorded_scope != target_scope_digest:
        raise ApprovalDigestMismatchError(
            "approval target scope digest mismatch: "
            f"recorded {recorded_scope} expected {target_scope_digest}"
        )
    current = compute_run_digests(run_store, run_dir, run_id, manifest=manifest)
    checks = {
        "spec_digest": current.spec_digest,
        "plan_digest": current.plan_digest,
        "dod_digest": current.dod_digest,
        "template_manifest_digest": current.template_manifest_digest,
        "factory_version": current.factory_version,
    }
    mismatched = [field for field, expected in checks.items() if latest.get(field) != expected]
    if mismatched:
        raise ApprovalDigestMismatchError(
            "approval record mismatch for fields: " + ", ".join(mismatched)
        )
    return latest


def import_recorded_approval(
    run_store: RunStore,
    run_dir: str | Path,
    run_id: str,
    artifact_path: str | Path,
    *,
    target_scope_digest: str,
    redactor: Redactor | None = None,
    metadata_redactor: Redactor | None = None,
) -> ApprovalOutcome:
    """Imports a pre-recorded replay approval artifact bound to the current run."""
    redact = redactor or Redactor()
    metadata = metadata_redactor or redact
    try:
        raw = Path(artifact_path).read_bytes()
    except OSError as exc:
        raise ApprovalReplayError("invalid replay approval artifact") from exc
    try:
        data = json.loads(raw.decode("utf-8"))
        artifact = ApprovalArtifact.model_validate(data)
    except (UnicodeDecodeError, json.JSONDecodeError, ValidationError) as exc:
        raise ApprovalReplayError("invalid replay approval artifact") from exc

    run_row = run_store.get_run(run_id)
    if run_row["mode"] == "live":
        raise ApprovalReplayError("live runs require fresh recorded human approval")
    if run_row["status"] != "paused_for_approval":
        raise ApprovalStateError(f"cannot import approval for run status {run_row['status']!r}")

    current = compute_run_digests(run_store, run_dir, run_id)
    checks = {
        "spec_digest": current.spec_digest,
        "plan_digest": current.plan_digest,
        "dod_digest": current.dod_digest,
        "template_manifest_digest": current.template_manifest_digest,
        "factory_version": current.factory_version,
    }
    mismatched = [
        field for field, expected in checks.items() if getattr(artifact, field) != expected
    ]
    if mismatched:
        raise ApprovalDigestMismatchError(
            "replay approval mismatch for fields: " + ", ".join(mismatched)
        )
    if artifact.target_scope_digest != target_scope_digest:
        raise ApprovalDigestMismatchError(
            "replay approval target scope digest mismatch: "
            f"recorded {artifact.target_scope_digest} expected {target_scope_digest}"
        )

    source_digest = sha256_bytes(raw)
    safe_approver = metadata.redact_text(artifact.approver)
    safe_note = metadata.redact_text(artifact.note)
    run_store.record_approval(
        run_id,
        decision="yes",
        spec_digest=current.spec_digest,
        plan_digest=current.plan_digest,
        dod_digest=current.dod_digest,
        template_manifest_digest=current.template_manifest_digest,
        factory_version=current.factory_version,
        approver=safe_approver,
        decided_at=artifact.decided_at,
        note=safe_note,
        source_artifact_digest=source_digest,
    )
    payload = _approval_payload(
        run_id=run_id,
        decision="yes",
        digests=current,
        target_scope_digest=artifact.target_scope_digest,
        approver=safe_approver,
        decided_at=artifact.decided_at,
        note=safe_note,
        source_artifact_digest=source_digest,
    )
    meta = _persist_approval_artifact(
        run_store,
        Path(run_dir),
        run_id,
        payload,
        step="approval_replay",
        redactor=redact,
    )
    run_store.update_run(run_id, status="approved_pending_builder", next_stage="builder")
    pause_s = pause_duration_seconds(run_row, artifact.decided_at)
    active_s = active_wall_seconds(run_row, artifact.decided_at)
    record_trace_event(
        run_store,
        run_id,
        {
            "ts": artifact.decided_at,
            "stage": "human_gate",
            "attempt": 1,
            "event": "approval",
            "status": "yes",
            "duration_ms": int(round(pause_s * 1000)),
            "payload_digest": meta.sha256,
        },
        redactor=redact,
    )
    record_trace_event(
        run_store,
        run_id,
        {
            "ts": artifact.decided_at,
            "stage": "human_gate",
            "attempt": 1,
            "event": "approval_scope",
            "status": "yes",
            "payload_digest": artifact.target_scope_digest,
        },
        redactor=redact,
    )
    record = run_store.latest_approval(run_id)
    assert record is not None
    return ApprovalOutcome(
        run_id=run_id,
        status="approved_pending_builder",
        decision="yes",
        record=record,
        pause_duration_s=pause_s,
        active_wall_s=active_s,
        mode=str(run_row["mode"]),
    )


__all__ = [
    "ApprovalArtifact",
    "ApprovalDigestMismatchError",
    "ApprovalError",
    "ApprovalOutcome",
    "ApprovalReplayError",
    "ApprovalStateError",
    "RunDigests",
    "active_wall_seconds",
    "approve_run",
    "compute_run_digests",
    "import_recorded_approval",
    "load_committed_approval_payload",
    "pause_duration_seconds",
    "reject_run",
    "verify_recorded_approval",
]
