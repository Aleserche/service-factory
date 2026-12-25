from __future__ import annotations

import json
from pathlib import Path

import pytest
from factory_harness.digests import sha256_bytes
from factory_harness.redaction import REDACTED, Redactor, scan_sensitive_text
from factory_harness.state.artifacts import ArtifactStore
from factory_harness.state.envelope import ArtifactEnvelope

RUN_ID = "20261225T120000Z-example-a1b2c3"


def test_artifact_envelope_defaults() -> None:
    envelope = ArtifactEnvelope(
        run_id=RUN_ID,
        stage="spec_gate",
        artifact_type="validation_verdict",
        payload={"status": "pass"},
    )
    assert envelope.schema_version == "1"
    assert envelope.run_id == RUN_ID
    assert envelope.stage == "spec_gate"
    assert envelope.artifact_type == "validation_verdict"
    assert envelope.created_at.endswith("Z")
    assert envelope.payload == {"status": "pass"}


def test_artifact_store_writes_envelope_and_matches_hash(tmp_path: Path) -> None:
    run_dir = tmp_path / "runs" / RUN_ID
    store = ArtifactStore(run_dir, RUN_ID)
    payload = {"schema_version": "1", "status": "pass", "errors": []}
    meta = store.write("spec_gate", "validation_verdict", payload)

    assert meta.run_id == RUN_ID
    assert meta.stage == "spec_gate"
    assert meta.artifact_type == "validation_verdict"
    assert meta.path == "artifacts/spec_gate/validation_verdict.json"
    assert meta.sha256.startswith("sha256:")
    assert meta.created_at.endswith("Z")

    file_path = run_dir / meta.path
    assert file_path.is_file()
    raw = file_path.read_bytes()
    assert meta.sha256 == sha256_bytes(raw)
    document = json.loads(raw.decode("utf-8"))
    assert document["schema_version"] == "1"
    assert document["run_id"] == RUN_ID
    assert document["stage"] == "spec_gate"
    assert document["artifact_type"] == "validation_verdict"
    assert document["created_at"] == meta.created_at
    assert document["payload"] == payload


def test_artifact_store_applies_redaction_before_hash_and_write(tmp_path: Path) -> None:
    run_dir = tmp_path / "runs" / RUN_ID
    redactor = Redactor(secret_values=["configured-secret-value"])
    store = ArtifactStore(run_dir, RUN_ID, redactor=redactor)
    payload = {
        "status": "rejected",
        "message": (
            "failed for configured-secret-value at 10.4.5.6 and kafka.lab.svc; "
            "Authorization: Bearer abcdef1234567890"
        ),
        "password": "hunter2value",
    }
    meta = store.write("spec_gate", "validation_verdict", payload)
    file_path = run_dir / meta.path
    raw = file_path.read_bytes()
    text = raw.decode("utf-8")

    for forbidden in [
        "configured-secret-value",
        "10.4.5.6",
        "kafka.lab.svc",
        "abcdef1234567890",
        "hunter2value",
    ]:
        assert forbidden not in text
    assert scan_sensitive_text(text) == []
    assert meta.sha256 == sha256_bytes(raw)
    document = json.loads(text)
    assert REDACTED in document["payload"]["message"]
    assert document["payload"]["password"] == REDACTED


@pytest.mark.parametrize(
    ("stage", "artifact_type"),
    [
        ("../evil", "verdict"),
        ("spec_gate", "../../etc/passwd"),
        ("spec/gate", "verdict"),
        ("spec_gate", "verdict.json"),
        ("", "verdict"),
    ],
)
def test_artifact_store_rejects_unsafe_path_segments(
    tmp_path: Path, stage: str, artifact_type: str
) -> None:
    store = ArtifactStore(tmp_path / "run", RUN_ID)
    with pytest.raises(ValueError):
        store.write(stage, artifact_type, {"ok": True})
