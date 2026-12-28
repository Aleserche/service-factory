from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from factory_harness.digests import canonical_sha256, sha256_bytes
from factory_harness.limits import LimitTracker, RunLimits
from factory_harness.redaction import REDACTED, Redactor, scan_sensitive_text
from factory_harness.state.artifacts import ArtifactStore
from factory_harness.state.store import RunStore
from factory_harness.trace import write_trace_jsonl
from factory_harness.version import FACTORY_VERSION
from pydantic import ValidationError
from service_factory.approvals import (
    ApprovalArtifact,
    ApprovalDigestMismatchError,
    ApprovalError,
    ApprovalReplayError,
    ApprovalStateError,
    active_wall_seconds,
    approve_run,
    compute_run_digests,
    import_recorded_approval,
    pause_duration_seconds,
    reject_run,
    verify_recorded_approval,
)
from service_factory.config import FactoryConfig
from service_factory.golden_path.manifest import load_template_manifest
from service_factory.pipeline.artifacts import (
    ARTIFACT_APPROVAL_RECORD,
    ARTIFACT_DOD_PREVIEW,
    ARTIFACT_NORMALIZED_SPEC,
    ARTIFACT_PLAN,
    ARTIFACT_TYPES,
)
from service_factory.release.scope import target_scope_digest
from service_factory.spec.deterministic import run_deterministic_validation

REPO_ROOT = Path(__file__).resolve().parents[3]
PINGPONG_DIR = REPO_ROOT / "specs" / "pingpong"
PLANNER_FIXTURE = REPO_ROOT / "fixtures" / "scripted" / "default" / "planner" / "1.json"
RUN_ID = "20261226T120000Z-pingpong-abc123"
LOCAL_SCOPE_DIGEST = target_scope_digest(FactoryConfig())
PINGPONG_SPEC_DIGEST = "sha256:a862ff68ebb3a0cf0237cfbe239b15505f19220ddb151ee266d8aa9c87d531e8"
PINGPONG_PLAN_DIGEST = "sha256:a92abef9ef573360aa6e62ff759c733ba9a5574b23f08482ced969173f84fd0a"
PINGPONG_DOD_DIGEST = "sha256:feffaaa402465c4ec657112c021a71a6860f3aa5747c4093650be995688b6c29"
MANIFEST_DIGEST = "sha256:11188390eba026eebc31ee6e70d2accd522f0cae484a293e4d5913469408dd78"


def _planner_payloads() -> tuple[dict[str, Any], dict[str, Any]]:
    structured = json.loads(PLANNER_FIXTURE.read_text(encoding="utf-8"))["structured"]
    return structured["plan"], structured["dod_preview"]


def _set_created_at(db_path: Path, run_id: str, created_at: str) -> None:
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("UPDATE runs SET created_at = ? WHERE run_id = ?", (created_at, run_id))
        conn.commit()
    finally:
        conn.close()


def _sql(db_path: Path, statement: str, params: tuple[Any, ...] = ()) -> None:
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute(statement, params)
        conn.commit()
    finally:
        conn.close()


def _build_run(
    tmp_path: Path,
    *,
    run_id: str = RUN_ID,
    mode: str = "scripted",
    status: str = "paused_for_approval",
    paused_at: str | None = "2026-12-26T12:01:00Z",
    created_at: str | None = "2026-12-26T12:00:00Z",
) -> tuple[RunStore, Path]:
    run_dir = tmp_path / "runs" / run_id
    store = RunStore(run_dir / "state.sqlite3")
    config: dict[str, Any] = {"paused_at": paused_at} if paused_at is not None else {}
    store.create_run(
        run_id,
        service_name="pingpong",
        mode=mode,
        factory_version=FACTORY_VERSION,
        status=status,
        next_stage="human_gate",
        config=config,
    )
    if created_at is not None:
        _set_created_at(run_dir / "state.sqlite3", run_id, created_at)

    spec_result = run_deterministic_validation(PINGPONG_DIR)
    assert spec_result.spec is not None
    spec_payload = spec_result.spec.model_dump(mode="json")
    plan_payload, dod_payload = _planner_payloads()
    artifacts = ArtifactStore(run_dir, run_id)
    spec_meta = artifacts.write("spec_gate", ARTIFACT_NORMALIZED_SPEC, spec_payload)
    store.commit_step(run_id, "spec_gate", "validation", {}, 0, [spec_meta])
    plan_meta = artifacts.write("planner", ARTIFACT_PLAN, plan_payload)
    dod_meta = artifacts.write("planner", ARTIFACT_DOD_PREVIEW, dod_payload)
    store.commit_step(run_id, "planner", "stage_result", {}, 1, [plan_meta, dod_meta])
    return store, run_dir


def _artifact_file(tmp_path: Path, **overrides: Any) -> Path:
    values: dict[str, Any] = {
        "schema_version": "2",
        "target_scope_digest": LOCAL_SCOPE_DIGEST,
        "spec_digest": PINGPONG_SPEC_DIGEST,
        "plan_digest": PINGPONG_PLAN_DIGEST,
        "dod_digest": PINGPONG_DOD_DIGEST,
        "template_manifest_digest": MANIFEST_DIGEST,
        "factory_version": FACTORY_VERSION,
        "approver": "replay-bot",
        "decided_at": "2026-12-26T12:03:00Z",
        "note": "pre-recorded approval",
    }
    values.update(overrides)
    artifact = ApprovalArtifact(**values)
    path = tmp_path / "approval.json"
    path.write_text(artifact.model_dump_json(indent=2) + "\n", encoding="utf-8")
    return path


def test_artifact_constants_include_approval_record() -> None:
    assert ARTIFACT_APPROVAL_RECORD == "approval_record"
    assert ARTIFACT_APPROVAL_RECORD in ARTIFACT_TYPES


def test_compute_run_digests_from_real_run_artifacts(tmp_path: Path) -> None:
    store, run_dir = _build_run(tmp_path)
    try:
        digests = compute_run_digests(store, run_dir, RUN_ID)
        assert digests.model_dump() == {
            "spec_digest": PINGPONG_SPEC_DIGEST,
            "plan_digest": PINGPONG_PLAN_DIGEST,
            "dod_digest": PINGPONG_DOD_DIGEST,
            "template_manifest_digest": MANIFEST_DIGEST,
            "factory_version": FACTORY_VERSION,
        }
        assert canonical_sha256(_planner_payloads()[0]) == PINGPONG_PLAN_DIGEST
    finally:
        store.close()


def test_compute_run_digests_rejects_missing_and_tampered_artifacts(tmp_path: Path) -> None:
    store, run_dir = _build_run(tmp_path)
    try:
        plan_row = next(
            row for row in store.list_artifacts(RUN_ID) if row["artifact_type"] == ARTIFACT_PLAN
        )
        plan_path = run_dir / plan_row["path"]
        plan_path.write_bytes(plan_path.read_bytes() + b" ")
        with pytest.raises(ApprovalDigestMismatchError) as exc:
            compute_run_digests(store, run_dir, RUN_ID)
        assert exc.value.error_code == "approval_digest_mismatch"
    finally:
        store.close()

    missing_root = tmp_path / "missing"
    store, run_dir = _build_run(missing_root)
    try:
        _sql(
            run_dir / "state.sqlite3",
            "DELETE FROM artifacts WHERE run_id = ? AND artifact_type = ?",
            (RUN_ID, ARTIFACT_DOD_PREVIEW),
        )
        with pytest.raises(ApprovalDigestMismatchError):
            compute_run_digests(store, run_dir, RUN_ID)
    finally:
        store.close()

    internal_root = tmp_path / "internal"
    store, run_dir = _build_run(internal_root)
    try:
        spec_row = next(
            row
            for row in store.list_artifacts(RUN_ID)
            if row["artifact_type"] == ARTIFACT_NORMALIZED_SPEC
        )
        spec_path = run_dir / spec_row["path"]
        document = json.loads(spec_path.read_text(encoding="utf-8"))
        document["payload"]["spec_digest"] = "sha256:" + "0" * 64
        new_bytes = json.dumps(document, sort_keys=True).encode("utf-8")
        spec_path.write_bytes(new_bytes)
        store.record_artifact(
            RUN_ID,
            "spec_gate",
            ARTIFACT_NORMALIZED_SPEC,
            spec_row["path"],
            sha256_bytes(new_bytes),
        )
        with pytest.raises(ApprovalDigestMismatchError):
            compute_run_digests(store, run_dir, RUN_ID)
    finally:
        store.close()


def test_approve_run_records_digest_bound_approval_and_advances(tmp_path: Path) -> None:
    store, run_dir = _build_run(tmp_path)
    try:
        outcome = approve_run(
            store,
            run_dir,
            RUN_ID,
            approver="alice",
            target_scope_digest=LOCAL_SCOPE_DIGEST,
            note="looks good",
            redactor=Redactor(),
            decided_at="2026-12-26T12:02:00Z",
        )
        assert outcome.run_id == RUN_ID
        assert outcome.status == "approved_pending_builder"
        assert outcome.decision == "yes"
        assert outcome.mode == "scripted"
        assert outcome.pause_duration_s == 60.0
        assert outcome.active_wall_s == 60.0
        record = outcome.record
        assert record["run_id"] == RUN_ID
        assert record["decision"] == "yes"
        assert record["spec_digest"] == PINGPONG_SPEC_DIGEST
        assert record["plan_digest"] == PINGPONG_PLAN_DIGEST
        assert record["dod_digest"] == PINGPONG_DOD_DIGEST
        assert record["template_manifest_digest"] == MANIFEST_DIGEST
        assert record["factory_version"] == FACTORY_VERSION
        assert record["approver"] == "alice"
        assert record["decided_at"] == "2026-12-26T12:02:00Z"
        assert record["note"] == "looks good"
        assert record["source_artifact_digest"] is None

        approvals = store.list_approvals(RUN_ID)
        assert len(approvals) == 1
        assert approvals[0]["id"] == record["id"]
        assert store.latest_approval(RUN_ID) == record

        run_row = store.get_run(RUN_ID)
        assert run_row["status"] == "approved_pending_builder"
        assert run_row["next_stage"] == "builder"
        assert json.loads(run_row["config_json"])["paused_at"] == "2026-12-26T12:01:00Z"

        artifacts = store.list_artifacts(RUN_ID)
        approval_rows = [
            row for row in artifacts if row["artifact_type"] == ARTIFACT_APPROVAL_RECORD
        ]
        assert len(approval_rows) == 1
        approval_row = approval_rows[0]
        assert approval_row["stage"] == "human_gate"
        assert approval_row["path"] == "artifacts/human_gate/approval_record.json"
        approval_path = run_dir / approval_row["path"]
        raw = approval_path.read_bytes()
        assert approval_row["sha256"] == sha256_bytes(raw)
        envelope = json.loads(raw.decode("utf-8"))
        assert envelope["run_id"] == RUN_ID
        assert envelope["stage"] == "human_gate"
        assert envelope["artifact_type"] == ARTIFACT_APPROVAL_RECORD
        payload = envelope["payload"]
        assert payload["schema_version"] == "2"
        assert payload["target_scope_digest"] == LOCAL_SCOPE_DIGEST
        assert payload["run_id"] == RUN_ID
        assert payload["decision"] == "yes"
        assert payload["spec_digest"] == PINGPONG_SPEC_DIGEST
        assert payload["plan_digest"] == PINGPONG_PLAN_DIGEST
        assert payload["dod_digest"] == PINGPONG_DOD_DIGEST
        assert payload["template_manifest_digest"] == MANIFEST_DIGEST
        assert payload["factory_version"] == FACTORY_VERSION
        assert payload["approver"] == "alice"
        assert payload["decided_at"] == "2026-12-26T12:02:00Z"
        assert payload["note"] == "looks good"
        assert payload["source_artifact_digest"] is None

        checkpoint = store.latest_checkpoint(RUN_ID)
        assert checkpoint is not None
        assert checkpoint["stage"] == "human_gate"
        assert checkpoint["step"] == "approval_yes"
        assert checkpoint["artifact_type"] == ARTIFACT_APPROVAL_RECORD
        assert checkpoint["artifact_sha256"] == approval_row["sha256"]
        assert checkpoint["model_call_index"] == 0
        assert json.loads(checkpoint["counters_json"]) == {}

        events = store.list_trace_events(RUN_ID)
        approval_events = [event for event in events if event["event"] == "approval"]
        assert len(approval_events) == 1
        assert approval_events[0]["stage"] == "human_gate"
        assert approval_events[0]["status"] == "yes"
        assert approval_events[0]["payload_digest"] == approval_row["sha256"]
        assert store.list_model_calls(RUN_ID) == []
        assert {row["stage"] for row in artifacts} <= {
            "spec_gate",
            "planner",
            "human_gate",
        }
    finally:
        store.close()


def test_repeated_approve_keeps_approved_pending_builder(tmp_path: Path) -> None:
    store, run_dir = _build_run(tmp_path)
    try:
        first = approve_run(
            store,
            run_dir,
            RUN_ID,
            approver="alice",
            target_scope_digest=LOCAL_SCOPE_DIGEST,
            redactor=Redactor(),
            decided_at="2026-12-26T12:02:00Z",
        )
        second = approve_run(
            store,
            run_dir,
            RUN_ID,
            approver="bob",
            target_scope_digest=LOCAL_SCOPE_DIGEST,
            note="second approval",
            redactor=Redactor(),
            decided_at="2026-12-26T12:05:00Z",
        )
        assert first.status == "approved_pending_builder"
        assert second.status == "approved_pending_builder"
        assert second.pause_duration_s == 240.0
        assert second.active_wall_s == 60.0
        approvals = store.list_approvals(RUN_ID)
        assert [row["decision"] for row in approvals] == ["yes", "yes"]
        assert [row["approver"] for row in approvals] == ["alice", "bob"]
        assert approvals[1]["id"] == second.record["id"]
        latest = store.latest_approval(RUN_ID)
        assert latest is not None
        assert latest["approver"] == "bob"
        run_row = store.get_run(RUN_ID)
        assert run_row["status"] == "approved_pending_builder"
        assert run_row["next_stage"] == "builder"
        checkpoint = store.latest_checkpoint(RUN_ID)
        assert checkpoint is not None
        assert checkpoint["step"] == "approval_yes"
        approval_events = [
            event for event in store.list_trace_events(RUN_ID) if event["event"] == "approval"
        ]
        assert len(approval_events) == 2
    finally:
        store.close()


def test_reject_run_records_no_and_ends_rejected_by_human(tmp_path: Path) -> None:
    store, run_dir = _build_run(tmp_path)
    try:
        outcome = reject_run(
            store,
            run_dir,
            RUN_ID,
            approver="carol",
            note="no go",
            redactor=Redactor(),
            decided_at="2026-12-26T12:04:00Z",
        )
        assert outcome.status == "rejected_by_human"
        assert outcome.decision == "no"
        assert outcome.record["decision"] == "no"
        assert outcome.record["approver"] == "carol"
        assert outcome.record["note"] == "no go"
        assert outcome.record["source_artifact_digest"] is None
        assert outcome.pause_duration_s == 180.0
        assert outcome.active_wall_s == 60.0
        run_row = store.get_run(RUN_ID)
        assert run_row["status"] == "rejected_by_human"
        assert run_row["next_stage"] is None
        checkpoint = store.latest_checkpoint(RUN_ID)
        assert checkpoint is not None
        assert checkpoint["step"] == "rejection"
        events = [
            event for event in store.list_trace_events(RUN_ID) if event["event"] == "approval"
        ]
        assert len(events) == 1
        assert events[0]["status"] == "no"
        approval_path = run_dir / "artifacts" / "human_gate" / "approval_record.json"
        payload = json.loads(approval_path.read_text(encoding="utf-8"))["payload"]
        assert payload["schema_version"] == "2"
        assert payload["target_scope_digest"] is None
        assert payload["decision"] == "no"
        assert payload["note"] == "no go"
        with pytest.raises(ApprovalStateError):
            approve_run(
                store,
                run_dir,
                RUN_ID,
                approver="alice",
                target_scope_digest=LOCAL_SCOPE_DIGEST,
                redactor=Redactor(),
            )
        with pytest.raises(ApprovalStateError):
            reject_run(
                store,
                run_dir,
                RUN_ID,
                approver="carol",
                redactor=Redactor(),
            )
        assert store.get_run(RUN_ID)["status"] == "rejected_by_human"
        assert len(store.list_approvals(RUN_ID)) == 1
    finally:
        store.close()


def test_approve_then_reject_ends_rejected_and_blocks_later_approval(tmp_path: Path) -> None:
    store, run_dir = _build_run(tmp_path)
    try:
        approve_run(
            store,
            run_dir,
            RUN_ID,
            approver="alice",
            target_scope_digest=LOCAL_SCOPE_DIGEST,
            redactor=Redactor(),
            decided_at="2026-12-26T12:02:00Z",
        )
        rejected = reject_run(
            store,
            run_dir,
            RUN_ID,
            approver="bob",
            redactor=Redactor(),
            decided_at="2026-12-26T12:03:00Z",
        )
        assert rejected.status == "rejected_by_human"
        assert rejected.record["decision"] == "no"
        approvals = store.list_approvals(RUN_ID)
        assert [row["decision"] for row in approvals] == ["yes", "no"]
        with pytest.raises(ApprovalStateError):
            approve_run(
                store,
                run_dir,
                RUN_ID,
                approver="alice",
                target_scope_digest=LOCAL_SCOPE_DIGEST,
                redactor=Redactor(),
            )
        assert store.get_run(RUN_ID)["status"] == "rejected_by_human"
        assert len(store.list_approvals(RUN_ID)) == 2
        with pytest.raises(ApprovalDigestMismatchError):
            verify_recorded_approval(
                store,
                run_dir,
                RUN_ID,
                target_scope_digest=LOCAL_SCOPE_DIGEST,
            )
    finally:
        store.close()


@pytest.mark.parametrize(
    "status",
    ["running", "rejected_spec", "plan_failed", "limit_exceeded", "rejected_by_human"],
)
def test_approve_and_reject_refuse_invalid_states(tmp_path: Path, status: str) -> None:
    store, run_dir = _build_run(tmp_path / status, status=status)
    try:
        with pytest.raises(ApprovalStateError) as approve_exc:
            approve_run(
                store,
                run_dir,
                RUN_ID,
                approver="alice",
                target_scope_digest=LOCAL_SCOPE_DIGEST,
                redactor=Redactor(),
            )
        assert approve_exc.value.error_code == "approval_state_error"
        with pytest.raises(ApprovalStateError):
            reject_run(
                store,
                run_dir,
                RUN_ID,
                approver="alice",
                redactor=Redactor(),
            )
        assert store.list_approvals(RUN_ID) == []
        assert store.get_run(RUN_ID)["status"] == status
    finally:
        store.close()


def test_pause_and_active_wall_helpers_exclude_human_wait() -> None:
    run_row = {
        "created_at": "2026-01-01T00:00:00Z",
        "config_json": json.dumps({"paused_at": "2026-01-01T00:00:10Z"}),
    }
    decided_at = "2026-01-01T01:00:10Z"
    assert pause_duration_seconds(run_row, decided_at) == 3600.0
    assert active_wall_seconds(run_row, decided_at) == 10.0
    assert pause_duration_seconds({"config_json": "{}"}, decided_at) == 0.0
    assert pause_duration_seconds(run_row, "2026-01-01T00:00:05Z") == 0.0
    assert active_wall_seconds(run_row, "2026-01-01T00:00:05Z") == 5.0


def test_clock_controlled_pause_does_not_hit_wall_clock_limit() -> None:
    now = [0.0]

    def clock() -> float:
        return now[0]

    tracker = LimitTracker(RunLimits(max_wall_clock_s=100), clock=clock)
    now[0] = 10.0
    tracker.begin_stage("human_gate")
    tracker.pause()
    now[0] = 1010.0
    assert tracker.active_wall_clock() == 10.0
    tracker.check_wall_clock("human_gate")
    tracker.resume()
    now[0] = 1020.0
    assert tracker.active_wall_clock() == 20.0
    tracker.check_wall_clock()
    tracker.end_stage()
    counters = tracker.counters("human_gate")
    assert counters["wall_clock_s"] == 20.0
    assert counters["stage_wall_clock_s"] == 10.0


def test_verify_recorded_approval_success_returns_row_without_mutation(tmp_path: Path) -> None:
    store, run_dir = _build_run(tmp_path)
    try:
        outcome = approve_run(
            store,
            run_dir,
            RUN_ID,
            approver="alice",
            target_scope_digest=LOCAL_SCOPE_DIGEST,
            note="verified",
            redactor=Redactor(),
            decided_at="2026-12-26T12:02:00Z",
        )
        before_run = store.get_run(RUN_ID)
        before_approvals = store.list_approvals(RUN_ID)
        before_artifacts = store.list_artifacts(RUN_ID)
        before_trace = store.list_trace_events(RUN_ID)
        before_checkpoint = store.latest_checkpoint(RUN_ID)

        verified = verify_recorded_approval(
            store,
            run_dir,
            RUN_ID,
            target_scope_digest=LOCAL_SCOPE_DIGEST,
        )
        assert verified == outcome.record
        assert store.get_run(RUN_ID) == before_run
        assert store.list_approvals(RUN_ID) == before_approvals
        assert store.list_artifacts(RUN_ID) == before_artifacts
        assert store.list_trace_events(RUN_ID) == before_trace
        assert store.latest_checkpoint(RUN_ID) == before_checkpoint

        original_manifest = load_template_manifest()
        changed_manifest = original_manifest.model_copy(update={"template_version": "9.9.9"})
        with pytest.raises(ApprovalDigestMismatchError):
            verify_recorded_approval(
                store,
                run_dir,
                RUN_ID,
                target_scope_digest=LOCAL_SCOPE_DIGEST,
                manifest=changed_manifest,
            )
    finally:
        store.close()


def test_verify_recorded_approval_rejects_missing_approval(tmp_path: Path) -> None:
    store, run_dir = _build_run(tmp_path)
    try:
        with pytest.raises(ApprovalDigestMismatchError) as exc:
            verify_recorded_approval(
                store,
                run_dir,
                RUN_ID,
                target_scope_digest=LOCAL_SCOPE_DIGEST,
            )
        assert exc.value.error_code == "approval_digest_mismatch"
        assert store.list_approvals(RUN_ID) == []
    finally:
        store.close()


@pytest.mark.parametrize(
    "artifact_type",
    [ARTIFACT_PLAN, ARTIFACT_DOD_PREVIEW, ARTIFACT_NORMALIZED_SPEC],
)
def test_verify_recorded_approval_rejects_tampered_artifact(
    tmp_path: Path, artifact_type: str
) -> None:
    store, run_dir = _build_run(tmp_path / artifact_type)
    try:
        approve_run(
            store,
            run_dir,
            RUN_ID,
            approver="alice",
            target_scope_digest=LOCAL_SCOPE_DIGEST,
            redactor=Redactor(),
            decided_at="2026-12-26T12:02:00Z",
        )
        row = next(
            artifact
            for artifact in store.list_artifacts(RUN_ID)
            if artifact["artifact_type"] == artifact_type
        )
        path = run_dir / row["path"]
        path.write_bytes(path.read_bytes() + b"\n")
        with pytest.raises(ApprovalDigestMismatchError):
            verify_recorded_approval(
                store,
                run_dir,
                RUN_ID,
                target_scope_digest=LOCAL_SCOPE_DIGEST,
            )
    finally:
        store.close()


def test_verify_recorded_approval_rejects_tampered_approval_row(tmp_path: Path) -> None:
    store, run_dir = _build_run(tmp_path)
    try:
        approve_run(
            store,
            run_dir,
            RUN_ID,
            approver="alice",
            target_scope_digest=LOCAL_SCOPE_DIGEST,
            redactor=Redactor(),
            decided_at="2026-12-26T12:02:00Z",
        )
        db_path = run_dir / "state.sqlite3"
        _sql(
            db_path,
            "UPDATE approvals SET plan_digest = ? WHERE run_id = ?",
            ("sha256:" + "0" * 64, RUN_ID),
        )
        with pytest.raises(ApprovalDigestMismatchError):
            verify_recorded_approval(
                store,
                run_dir,
                RUN_ID,
                target_scope_digest=LOCAL_SCOPE_DIGEST,
            )
        _sql(
            db_path,
            "UPDATE approvals SET plan_digest = ?, factory_version = ? WHERE run_id = ?",
            (PINGPONG_PLAN_DIGEST, "9.9.9", RUN_ID),
        )
        with pytest.raises(ApprovalDigestMismatchError):
            verify_recorded_approval(
                store,
                run_dir,
                RUN_ID,
                target_scope_digest=LOCAL_SCOPE_DIGEST,
            )
    finally:
        store.close()


def test_import_recorded_approval_accepts_matching_and_rebinds_run_id(tmp_path: Path) -> None:
    artifact_path = _artifact_file(tmp_path)
    raw = artifact_path.read_bytes()
    store, run_dir = _build_run(tmp_path)
    try:
        outcome = import_recorded_approval(
            store,
            run_dir,
            RUN_ID,
            artifact_path,
            target_scope_digest=LOCAL_SCOPE_DIGEST,
            redactor=Redactor(),
        )
        assert outcome.run_id == RUN_ID
        assert outcome.status == "approved_pending_builder"
        assert outcome.decision == "yes"
        assert outcome.mode == "scripted"
        assert outcome.pause_duration_s == 120.0
        assert outcome.active_wall_s == 60.0
        record = outcome.record
        assert record["run_id"] == RUN_ID
        assert record["decision"] == "yes"
        assert record["spec_digest"] == PINGPONG_SPEC_DIGEST
        assert record["plan_digest"] == PINGPONG_PLAN_DIGEST
        assert record["dod_digest"] == PINGPONG_DOD_DIGEST
        assert record["template_manifest_digest"] == MANIFEST_DIGEST
        assert record["factory_version"] == FACTORY_VERSION
        assert record["approver"] == "replay-bot"
        assert record["decided_at"] == "2026-12-26T12:03:00Z"
        assert record["note"] == "pre-recorded approval"
        assert record["source_artifact_digest"] == sha256_bytes(raw)
        run_row = store.get_run(RUN_ID)
        assert run_row["status"] == "approved_pending_builder"
        assert run_row["next_stage"] == "builder"
        approval_rows = [
            row
            for row in store.list_artifacts(RUN_ID)
            if row["artifact_type"] == ARTIFACT_APPROVAL_RECORD
        ]
        assert len(approval_rows) == 1
        approval_path = run_dir / approval_rows[0]["path"]
        payload = json.loads(approval_path.read_text(encoding="utf-8"))["payload"]
        assert payload["schema_version"] == "2"
        assert payload["target_scope_digest"] == LOCAL_SCOPE_DIGEST
        assert payload["run_id"] == RUN_ID
        assert payload["decision"] == "yes"
        assert payload["source_artifact_digest"] == sha256_bytes(raw)
        assert payload["approver"] == "replay-bot"
        assert payload["note"] == "pre-recorded approval"
        checkpoint = store.latest_checkpoint(RUN_ID)
        assert checkpoint is not None
        assert checkpoint["step"] == "approval_replay"
        approval_events = [
            event for event in store.list_trace_events(RUN_ID) if event["event"] == "approval"
        ]
        assert len(approval_events) == 1
        assert approval_events[0]["status"] == "yes"
        assert store.list_model_calls(RUN_ID) == []
    finally:
        store.close()

    second_run_id = "20261226T130000Z-pingpong-def456"
    store2, run_dir2 = _build_run(tmp_path / "second", run_id=second_run_id)
    try:
        outcome2 = import_recorded_approval(
            store2,
            run_dir2,
            second_run_id,
            artifact_path,
            target_scope_digest=LOCAL_SCOPE_DIGEST,
            redactor=Redactor(),
        )
        assert outcome2.run_id == second_run_id
        assert outcome2.record["run_id"] == second_run_id
        assert outcome2.record["source_artifact_digest"] == sha256_bytes(raw)
        payload2 = json.loads(
            (run_dir2 / "artifacts" / "human_gate" / "approval_record.json").read_text(
                encoding="utf-8"
            )
        )["payload"]
        assert payload2["run_id"] == second_run_id
        assert store2.list_approvals(second_run_id)[0]["run_id"] == second_run_id
    finally:
        store2.close()


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("spec_digest", "sha256:" + "0" * 64),
        ("plan_digest", "sha256:" + "1" * 64),
        ("dod_digest", "sha256:" + "2" * 64),
        ("template_manifest_digest", "sha256:" + "3" * 64),
        ("factory_version", "9.9.9"),
    ],
)
def test_import_recorded_approval_rejects_mismatch_and_version(
    tmp_path: Path, field: str, value: str
) -> None:
    artifact_path = _artifact_file(tmp_path, **{field: value})
    store, run_dir = _build_run(tmp_path)
    try:
        with pytest.raises(ApprovalDigestMismatchError) as exc:
            import_recorded_approval(
                store,
                run_dir,
                RUN_ID,
                artifact_path,
                target_scope_digest=LOCAL_SCOPE_DIGEST,
                redactor=Redactor(),
            )
        assert exc.value.error_code == "approval_digest_mismatch"
        assert store.list_approvals(RUN_ID) == []
        assert store.get_run(RUN_ID)["status"] == "paused_for_approval"
    finally:
        store.close()


def test_import_recorded_approval_rejects_live_runs(tmp_path: Path) -> None:
    artifact_path = _artifact_file(tmp_path)
    store, run_dir = _build_run(tmp_path, mode="live")
    try:
        with pytest.raises(ApprovalReplayError) as exc:
            import_recorded_approval(
                store,
                run_dir,
                RUN_ID,
                artifact_path,
                target_scope_digest=LOCAL_SCOPE_DIGEST,
                redactor=Redactor(),
            )
        assert exc.value.error_code == "approval_replay_rejected"
        assert store.list_approvals(RUN_ID) == []
        assert store.get_run(RUN_ID)["status"] == "paused_for_approval"
    finally:
        store.close()


@pytest.mark.parametrize(
    "status",
    ["running", "approved_pending_builder", "rejected_by_human", "plan_failed"],
)
def test_import_recorded_approval_requires_paused_status(tmp_path: Path, status: str) -> None:
    artifact_path = _artifact_file(tmp_path)
    store, run_dir = _build_run(tmp_path / status, status=status)
    try:
        with pytest.raises(ApprovalStateError):
            import_recorded_approval(
                store,
                run_dir,
                RUN_ID,
                artifact_path,
                target_scope_digest=LOCAL_SCOPE_DIGEST,
                redactor=Redactor(),
            )
        assert store.list_approvals(RUN_ID) == []
        assert store.get_run(RUN_ID)["status"] == status
    finally:
        store.close()


def test_import_recorded_approval_rejects_invalid_artifact(tmp_path: Path) -> None:
    store, run_dir = _build_run(tmp_path)
    try:
        bad_json = tmp_path / "bad.json"
        bad_json.write_text("not-json", encoding="utf-8")
        with pytest.raises(ApprovalReplayError):
            import_recorded_approval(
                store,
                run_dir,
                RUN_ID,
                bad_json,
                target_scope_digest=LOCAL_SCOPE_DIGEST,
                redactor=Redactor(),
            )
        missing_field = tmp_path / "missing-field.json"
        missing_field.write_text(json.dumps({"decision": "yes"}), encoding="utf-8")
        with pytest.raises(ApprovalReplayError):
            import_recorded_approval(
                store,
                run_dir,
                RUN_ID,
                missing_field,
                target_scope_digest=LOCAL_SCOPE_DIGEST,
                redactor=Redactor(),
            )
        with pytest.raises(ApprovalReplayError):
            import_recorded_approval(
                store,
                run_dir,
                RUN_ID,
                tmp_path / "does-not-exist.json",
                target_scope_digest=LOCAL_SCOPE_DIGEST,
                redactor=Redactor(),
            )
        assert store.list_approvals(RUN_ID) == []
        assert store.get_run(RUN_ID)["status"] == "paused_for_approval"
    finally:
        store.close()


def test_approval_artifact_rejects_invalid_timestamp_and_blank_approver(tmp_path: Path) -> None:
    valid_values: dict[str, Any] = {
        "schema_version": "2",
        "target_scope_digest": LOCAL_SCOPE_DIGEST,
        "spec_digest": PINGPONG_SPEC_DIGEST,
        "plan_digest": PINGPONG_PLAN_DIGEST,
        "dod_digest": PINGPONG_DOD_DIGEST,
        "template_manifest_digest": MANIFEST_DIGEST,
        "factory_version": FACTORY_VERSION,
        "approver": "replay-bot",
        "decided_at": "2026-12-26T12:03:00Z",
        "note": "pre-recorded approval",
    }
    with pytest.raises(ValidationError):
        ApprovalArtifact.model_validate({**valid_values, "decided_at": "2026-99-99T99:99:99Z"})
    with pytest.raises(ValidationError):
        ApprovalArtifact.model_validate({**valid_values, "approver": "   "})

    valid_path = _artifact_file(tmp_path)
    base = json.loads(valid_path.read_text(encoding="utf-8"))
    store, run_dir = _build_run(tmp_path)
    try:
        for name, override in (
            ("invalid-timestamp", {"decided_at": "2026-99-99T99:99:99Z"}),
            ("blank-approver", {"approver": "   "}),
        ):
            bad_path = tmp_path / f"{name}.json"
            bad_path.write_text(json.dumps({**base, **override}), encoding="utf-8")
            with pytest.raises(ApprovalReplayError) as exc:
                import_recorded_approval(
                    store,
                    run_dir,
                    RUN_ID,
                    bad_path,
                    target_scope_digest=LOCAL_SCOPE_DIGEST,
                    redactor=Redactor(),
                )
            assert exc.value.error_code == "approval_replay_rejected"
        assert store.list_approvals(RUN_ID) == []
        assert store.get_run(RUN_ID)["status"] == "paused_for_approval"
    finally:
        store.close()


@pytest.mark.parametrize("action", [approve_run, reject_run])
@pytest.mark.parametrize("approver", ["", "   ", "\t\n"])
def test_approve_and_reject_require_non_blank_approver(
    tmp_path: Path, action: Any, approver: str
) -> None:
    store, run_dir = _build_run(tmp_path)
    try:
        kwargs = {"target_scope_digest": LOCAL_SCOPE_DIGEST} if action is approve_run else {}
        with pytest.raises(ApprovalError) as exc:
            action(
                store,
                run_dir,
                RUN_ID,
                approver=approver,
                redactor=Redactor(),
                **kwargs,
            )
        assert exc.value.error_code == "approval_error"
        assert store.get_run(RUN_ID)["status"] == "paused_for_approval"
        assert store.list_approvals(RUN_ID) == []
        assert not any(
            row["artifact_type"] == ARTIFACT_APPROVAL_RECORD for row in store.list_artifacts(RUN_ID)
        )
        assert not any(event["event"] == "approval" for event in store.list_trace_events(RUN_ID))
    finally:
        store.close()


def test_approval_outputs_apply_redaction_boundary(tmp_path: Path) -> None:
    secret = "approval-secret-T0KEN-123456"
    private_ip = "10.9.8.7"
    private_host = "db.lab.internal"
    redactor = Redactor(secret_values=[secret])
    store, run_dir = _build_run(tmp_path)
    try:
        outcome = approve_run(
            store,
            run_dir,
            RUN_ID,
            approver=f"alice {private_ip}",
            target_scope_digest=LOCAL_SCOPE_DIGEST,
            note=f"ok with {secret} at {private_host}",
            redactor=redactor,
            decided_at="2026-12-26T12:02:00Z",
        )
        forbidden = (secret, private_ip, private_host)
        record = outcome.record
        assert REDACTED in record["approver"]
        assert REDACTED in record["note"]
        for value in forbidden:
            assert value not in str(record)
        artifact_path = run_dir / "artifacts" / "human_gate" / "approval_record.json"
        artifact_text = artifact_path.read_text(encoding="utf-8")
        assert scan_sensitive_text(artifact_text) == []
        assert REDACTED in artifact_text
        for value in forbidden:
            assert value not in artifact_text
        payload = json.loads(artifact_text)["payload"]
        assert REDACTED in payload["approver"]
        assert REDACTED in payload["note"]
        trace_path = write_trace_jsonl(run_dir, store, RUN_ID, redactor=redactor)
        trace_text = trace_path.read_text(encoding="utf-8")
        assert scan_sensitive_text(trace_text) == []
    finally:
        store.close()

    import_root = tmp_path / "import"
    store2, run_dir2 = _build_run(import_root)
    artifact_path = _artifact_file(
        import_root,
        approver=f"bob {private_ip}",
        note=f"replay {secret} from {private_host}",
    )
    try:
        outcome2 = import_recorded_approval(
            store2,
            run_dir2,
            RUN_ID,
            artifact_path,
            target_scope_digest=LOCAL_SCOPE_DIGEST,
            redactor=redactor,
        )
        assert REDACTED in outcome2.record["approver"]
        assert REDACTED in outcome2.record["note"]
        for value in (secret, private_ip, private_host):
            assert value not in str(outcome2.record)
        artifact_text = (run_dir2 / "artifacts" / "human_gate" / "approval_record.json").read_text(
            encoding="utf-8"
        )
        assert scan_sensitive_text(artifact_text) == []
        assert REDACTED in artifact_text
        for value in (secret, private_ip, private_host):
            assert value not in artifact_text
        trace_path = write_trace_jsonl(run_dir2, store2, RUN_ID, redactor=redactor)
        assert scan_sensitive_text(trace_path.read_text(encoding="utf-8")) == []
    finally:
        store2.close()
