from __future__ import annotations

import copy
import json
import re
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from build_helpers import (
    PINGPONG_DIR,
    StaticReleaseTarget,
    approve,
    clean_factory_env,
    configure_scripted,
    resume,
    start_paused_run,
    state_snapshot,
)
from factory_harness.digests import canonical_json, canonical_sha256, sha256_bytes
from factory_harness.redaction import Redactor
from factory_harness.state.artifacts import ArtifactStore
from factory_harness.state.store import RunStore
from factory_harness.version import FACTORY_VERSION
from service_factory.approvals import (
    ApprovalDigestMismatchError,
    approve_run,
    compute_run_digests,
    verify_recorded_approval,
)
from service_factory.cli import main
from service_factory.config import FactoryConfig, load_config
from service_factory.gates.reporter import build_g2_evidence, gate_evidence_is_valid
from service_factory.golden_path.manifest import load_template_manifest
from service_factory.pipeline import resume as resume_module
from service_factory.pipeline.artifacts import (
    ARTIFACT_APPROVAL_RECORD,
    ARTIFACT_DOD_PREVIEW,
    ARTIFACT_NORMALIZED_SPEC,
    ARTIFACT_PLAN,
)
from service_factory.release.scope import (
    resolve_target_scope_config,
    resolved_target_scope_digest,
    target_scope_digest,
    target_scope_document,
)
from service_factory.spec.deterministic import run_deterministic_validation

REPO_ROOT = Path(__file__).resolve().parents[3]
PLANNER_FIXTURE = REPO_ROOT / "fixtures" / "scripted" / "default" / "planner" / "1.json"
RUN_ID = "20261226T120000Z-pingpong-scope1"
_SHA256_RE = re.compile(r"^sha256:[0-9a-f]{64}$")

LOCAL_ACTIONS = [
    "build_image",
    "deploy_local_compose",
    "wait_ready",
    "smoke",
    "observability_check",
]
KUBERNETES_ACTIONS = [
    "build_and_push_image",
    "commit_gitops",
    "push_gitops_branch",
    "read_argocd_status",
    "wait_ready",
    "smoke",
    "observability_check",
]


@pytest.fixture(autouse=True)
def _environment(monkeypatch: pytest.MonkeyPatch) -> None:
    clean_factory_env(monkeypatch)


def _planner_payloads() -> tuple[dict[str, Any], dict[str, Any]]:
    structured = json.loads(PLANNER_FIXTURE.read_text(encoding="utf-8"))["structured"]
    return structured["plan"], structured["dod_preview"]


def _build_paused_run(tmp_path: Path) -> tuple[RunStore, Path]:
    run_dir = tmp_path / "runs" / RUN_ID
    store = RunStore(run_dir / "state.sqlite3")
    store.create_run(
        RUN_ID,
        service_name="pingpong",
        mode="scripted",
        factory_version=FACTORY_VERSION,
        status="paused_for_approval",
        next_stage="human_gate",
        config={"paused_at": "2026-12-26T12:01:00Z"},
    )
    spec_result = run_deterministic_validation(PINGPONG_DIR)
    assert spec_result.spec is not None
    artifacts = ArtifactStore(run_dir, RUN_ID)
    spec_meta = artifacts.write(
        "spec_gate",
        ARTIFACT_NORMALIZED_SPEC,
        spec_result.spec.model_dump(mode="json"),
    )
    store.commit_step(RUN_ID, "spec_gate", "validation", {}, 0, [spec_meta])
    plan_payload, dod_payload = _planner_payloads()
    plan_meta = artifacts.write("planner", ARTIFACT_PLAN, plan_payload)
    dod_meta = artifacts.write("planner", ARTIFACT_DOD_PREVIEW, dod_payload)
    store.commit_step(RUN_ID, "planner", "stage_result", {}, 1, [plan_meta, dod_meta])
    return store, run_dir


def _kube_config(**overrides: Any) -> FactoryConfig:
    values: dict[str, Any] = {
        "target_kind": "kubernetes",
        "registry": "registry.example:5000/team/",
        "buildkit_addr": "tcp://buildkit.lab:1234",
        "gitops_repo": Path("/var/lib/factory/gitops"),
        "gitops_branch": "main",
        "gitops_remote": "origin",
        "argocd_url": "https://argo.lab.example",
        "argocd_app": "pingpong-test",
        "kubeconfig": Path("/var/lib/factory/kubeconfig"),
    }
    values.update(overrides)
    return FactoryConfig(**values)


def _set_kube_env(
    monkeypatch: pytest.MonkeyPatch,
    root: Path,
    *,
    registry: str = "registry.lab.example:5000/team/",
    gitops_branch: str = "main",
) -> dict[str, str]:
    values = {
        "FACTORY_TARGET": "kubernetes",
        "FACTORY_REGISTRY": registry,
        "FACTORY_BUILDKIT_ADDR": "tcp://buildkit.lab.example:1234",
        "FACTORY_GITOPS_REPO": str(root / "private-gitops-repo"),
        "FACTORY_GITOPS_BRANCH": gitops_branch,
        "FACTORY_GITOPS_REMOTE": "lab-upstream",
        "FACTORY_GITOPS_TOKEN": "gitops-secret-token-123456",
        "FACTORY_ARGOCD_URL": "https://argo.private.example",
        "FACTORY_ARGOCD_APP": "private-argo-app",
        "FACTORY_ARGOCD_TOKEN": "argocd-secret-token-654321",
        "FACTORY_KUBECONFIG": str(root / "private-kubeconfig"),
    }
    for key, value in values.items():
        monkeypatch.setenv(key, value)
    return values


def _forbid_adapter(monkeypatch: pytest.MonkeyPatch, calls: list[str]) -> None:
    def forbidden_adapter(config: FactoryConfig) -> Any:
        calls.append(config.model_mode)
        raise AssertionError("model adapter must not be constructed before approval verification")

    monkeypatch.setattr(resume_module, "make_model_adapter", forbidden_adapter)


def test_target_scope_digest_binds_target_kind_and_release_parameters_only() -> None:
    local = FactoryConfig()
    local_digest = target_scope_digest(local)
    assert _SHA256_RE.fullmatch(local_digest)
    local_doc = target_scope_document(local)
    assert local_doc == {
        "schema_version": "1",
        "target_kind": "local",
        "actions": LOCAL_ACTIONS,
        "parameters": {},
    }

    kube = _kube_config()
    kube_digest = target_scope_digest(kube)
    assert _SHA256_RE.fullmatch(kube_digest)
    assert local_digest != kube_digest
    kube_doc = target_scope_document(kube)
    assert kube_doc["schema_version"] == "1"
    assert kube_doc["target_kind"] == "kubernetes"
    assert kube_doc["actions"] == KUBERNETES_ACTIONS
    assert kube_doc["parameters"] == {
        "registry": "registry.example:5000/team",
        "buildkit_addr": "tcp://buildkit.lab:1234",
        "gitops_repo": str(Path("/var/lib/factory/gitops").resolve()),
        "gitops_branch": "main",
        "gitops_remote": "origin",
        "argocd_url": "https://argo.lab.example",
        "argocd_app": "pingpong-test",
        "kubeconfig": str(Path("/var/lib/factory/kubeconfig").resolve()),
        "kafka_endpoint_digest": None,
    }
    bootstrap = "private-kafka.lab.example:9092"
    kube_with_broker = _kube_config(kafka_bootstrap_servers=bootstrap)
    broker_doc = target_scope_document(kube_with_broker)
    assert broker_doc["parameters"]["kafka_endpoint_digest"] == canonical_sha256(bootstrap)
    assert bootstrap not in canonical_json(broker_doc)
    assert target_scope_digest(kube_with_broker) != target_scope_digest(
        _kube_config(kafka_bootstrap_servers="other-kafka.lab.example:9092")
    )
    assert target_scope_digest(_kube_config(registry="registry.example:5000/team")) == kube_digest

    parameter_changes: dict[str, Any] = {
        "registry": "other.example:5000/team/",
        "buildkit_addr": "tcp://other-buildkit.lab:1234",
        "gitops_repo": Path("/var/lib/factory/other-gitops"),
        "gitops_branch": "release",
        "gitops_remote": "upstream",
        "argocd_url": "https://argo2.lab.example",
        "argocd_app": "other-app",
        "kubeconfig": Path("/var/lib/factory/other-kubeconfig"),
        "kafka_bootstrap_servers": bootstrap,
    }
    for name, value in parameter_changes.items():
        changed = target_scope_digest(_kube_config(**{name: value}))
        assert changed != kube_digest, name
        assert _SHA256_RE.fullmatch(changed)

    unchanged_changes: dict[str, Any] = {
        "limits": kube.limits.model_copy(update={"max_tokens": 42, "max_wall_clock_s": 99.0}),
        "model_mode": "live",
        "model_alias": "another-model",
        "model_provider": "opencode",
        "base_url": "https://llm.example/v1",
        "api_key": "model-api-key-secret",
        "scenario": "other",
        "wait_ready_timeout_s": 5.0,
        "argocd_verify_tls": False,
        "buildctl_bin": "/usr/local/bin/buildctl",
        "kubectl_bin": "/usr/local/bin/kubectl",
        "gitops_token": "gitops-token-secret",
        "argocd_token": "argocd-token-secret",
    }
    for name, value in unchanged_changes.items():
        assert target_scope_digest(_kube_config(**{name: value})) == kube_digest, name

    assert (
        target_scope_digest(
            FactoryConfig(
                target_kind="local",
                registry="ignored-registry",
                gitops_repo=Path("/ignored/gitops"),
                argocd_token="ignored-token",
                kafka_bootstrap_servers=bootstrap,
            )
        )
        == local_digest
    )


def test_verify_approval_rejects_scope_change_and_accepts_match(tmp_path: Path) -> None:
    local_digest = target_scope_digest(FactoryConfig())
    kube_digest = target_scope_digest(_kube_config())
    store, run_dir = _build_paused_run(tmp_path)
    try:
        approve_run(
            store,
            run_dir,
            RUN_ID,
            approver="alice",
            target_scope_digest=local_digest,
            redactor=Redactor(),
            decided_at="2026-12-26T12:02:00Z",
        )
        before_approvals = store.list_approvals(RUN_ID)
        before_artifacts = store.list_artifacts(RUN_ID)
        before_trace = store.list_trace_events(RUN_ID)

        verified = verify_recorded_approval(
            store,
            run_dir,
            RUN_ID,
            target_scope_digest=local_digest,
        )
        assert verified["decision"] == "yes"
        artifact_path = run_dir / "artifacts" / "human_gate" / "approval_record.json"
        artifact_doc = json.loads(artifact_path.read_text(encoding="utf-8"))
        payload = artifact_doc["payload"]
        assert payload["schema_version"] == "2"
        assert payload["target_scope_digest"] == local_digest

        with pytest.raises(ApprovalDigestMismatchError) as exc:
            verify_recorded_approval(
                store,
                run_dir,
                RUN_ID,
                target_scope_digest=kube_digest,
            )
        assert exc.value.error_code == "approval_digest_mismatch"
        assert local_digest in str(exc.value)
        assert kube_digest in str(exc.value)
        assert store.list_approvals(RUN_ID) == before_approvals
        assert store.list_artifacts(RUN_ID) == before_artifacts
        assert store.list_trace_events(RUN_ID) == before_trace

        original_bytes = artifact_path.read_bytes()
        original_doc = json.loads(original_bytes)
        original_row = next(
            row
            for row in store.list_artifacts(RUN_ID)
            if row["artifact_type"] == ARTIFACT_APPROVAL_RECORD
        )
        tampered_doc = copy.deepcopy(original_doc)
        tampered_doc["payload"]["plan_digest"] = "sha256:" + "0" * 64
        tampered_bytes = canonical_json(tampered_doc).encode("utf-8")
        artifact_path.write_bytes(tampered_bytes)
        with pytest.raises(ApprovalDigestMismatchError):
            verify_recorded_approval(
                store,
                run_dir,
                RUN_ID,
                target_scope_digest=local_digest,
            )
        store.record_artifact(
            RUN_ID,
            "human_gate",
            ARTIFACT_APPROVAL_RECORD,
            original_row["path"],
            sha256_bytes(tampered_bytes),
        )
        with pytest.raises(ApprovalDigestMismatchError):
            verify_recorded_approval(
                store,
                run_dir,
                RUN_ID,
                target_scope_digest=local_digest,
            )

        tampered_doc = copy.deepcopy(original_doc)
        tampered_doc["payload"]["target_scope_digest"] = kube_digest
        tampered_bytes = canonical_json(tampered_doc).encode("utf-8")
        artifact_path.write_bytes(tampered_bytes)
        store.record_artifact(
            RUN_ID,
            "human_gate",
            ARTIFACT_APPROVAL_RECORD,
            original_row["path"],
            sha256_bytes(tampered_bytes),
        )
        with pytest.raises(ApprovalDigestMismatchError, match="checkpoint"):
            verify_recorded_approval(store, run_dir, RUN_ID, target_scope_digest=kube_digest)
        spec = run_deterministic_validation(PINGPONG_DIR).spec
        assert spec is not None
        gate = build_g2_evidence(
            store=store,
            run_dir=run_dir,
            run_id=RUN_ID,
            spec=spec,
            manifest=load_template_manifest(),
            redactor=Redactor(),
        )
        assert gate.status == "fail"
        assert gate.facts["digests_match"] is False

        artifact_path.write_bytes(original_bytes)
        store.record_artifact(
            RUN_ID,
            "human_gate",
            ARTIFACT_APPROVAL_RECORD,
            original_row["path"],
            sha256_bytes(original_bytes),
        )
        conn = sqlite3.connect(str(run_dir / "state.sqlite3"))
        try:
            conn.execute(
                "UPDATE approvals SET plan_digest = ? WHERE run_id = ?",
                ("sha256:" + "1" * 64, RUN_ID),
            )
            conn.commit()
        finally:
            conn.close()
        with pytest.raises(ApprovalDigestMismatchError):
            verify_recorded_approval(
                store,
                run_dir,
                RUN_ID,
                target_scope_digest=local_digest,
            )
    finally:
        store.close()


def test_cli_replay_rejects_target_scope_mismatch_and_legacy_artifact(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    run_dir, run_id = start_paused_run(monkeypatch, tmp_path, capsys, PINGPONG_DIR)
    with RunStore(run_dir / "state.sqlite3") as store:
        digests = compute_run_digests(store, run_dir, run_id)
    local_digest = target_scope_digest(FactoryConfig())
    kube_digest = target_scope_digest(_kube_config())
    base: dict[str, Any] = {
        "schema_version": "2",
        "target_scope_digest": local_digest,
        "decision": "yes",
        **digests.model_dump(mode="json"),
        "approver": "replay-bot",
        "decided_at": "2026-12-26T12:00:00Z",
        "note": "recorded replay approval",
    }
    before = state_snapshot(run_dir)

    cases: list[tuple[str, dict[str, Any], str]] = []
    mismatch = dict(base)
    mismatch["target_scope_digest"] = kube_digest
    cases.append(("scope-mismatch.json", mismatch, "approval_digest_mismatch"))
    missing_scope = {key: value for key, value in base.items() if key != "target_scope_digest"}
    cases.append(("missing-scope.json", missing_scope, "approval_replay_rejected"))
    legacy_schema = {**base, "schema_version": "1"}
    cases.append(("legacy-schema.json", legacy_schema, "approval_replay_rejected"))

    for filename, payload, expected_error in cases:
        artifact_path = tmp_path / filename
        artifact_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        code = main(["approve", run_id, "--from-artifact", str(artifact_path)])
        captured = capsys.readouterr()
        assert code == 1, (filename, captured)
        assert expected_error in captured.err, (filename, captured.err)
        assert "Traceback" not in captured.err
        assert state_snapshot(run_dir) == before, filename
        with RunStore(run_dir / "state.sqlite3") as store:
            assert store.list_approvals(run_id) == []
            assert store.get_run(run_id)["status"] == "paused_for_approval"


def test_resume_rejects_release_target_change_before_mutation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    with monkeypatch.context() as scoped:
        runs_root = tmp_path / "local-to-kubernetes"
        run_dir, run_id = start_paused_run(scoped, runs_root, capsys, PINGPONG_DIR)
        approve(run_id, capsys)
        snapshot = state_snapshot(run_dir)
        _set_kube_env(scoped, runs_root)
        adapter_calls: list[str] = []
        _forbid_adapter(scoped, adapter_calls)
        code, out, err = resume(run_id, capsys)
        assert code == 1, (out, err)
        assert "approval_digest_mismatch" in err
        assert adapter_calls == []
        assert not (run_dir / "workspace").exists()
        assert state_snapshot(run_dir) == snapshot

    for label, variable, changed_value in (
        ("changed-branch", "FACTORY_GITOPS_BRANCH", "release-secret"),
        ("changed-registry", "FACTORY_REGISTRY", "changed.example:5000/team/"),
    ):
        with monkeypatch.context() as scoped:
            case_root = tmp_path / label
            configure_scripted(scoped, case_root)
            env_values = _set_kube_env(scoped, case_root)
            run_dir, run_id = start_paused_run(scoped, case_root, capsys, PINGPONG_DIR)
            approve(run_id, capsys)
            snapshot = state_snapshot(run_dir)
            scoped.setenv(variable, changed_value)
            adapter_calls: list[str] = []
            _forbid_adapter(scoped, adapter_calls)
            code, out, err = resume(run_id, capsys)
            assert code == 1, (label, out, err)
            assert "approval_digest_mismatch" in err
            assert adapter_calls == []
            assert not (run_dir / "workspace").exists()
            assert state_snapshot(run_dir) == snapshot
            for raw_value in env_values.values():
                if raw_value != "kubernetes":
                    assert raw_value not in err, label


def test_resume_rejects_changed_kafka_broker_before_mutation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    original = "kafka-private.example:9092"
    changed = "different-kafka-private.example:9092"
    _set_kube_env(monkeypatch, tmp_path)
    monkeypatch.setenv("KAFKA_BOOTSTRAP_SERVERS", original)
    run_dir, run_id = start_paused_run(monkeypatch, tmp_path, capsys, PINGPONG_DIR)
    approve(run_id, capsys, note=f"approved broker {original}")
    snapshot = state_snapshot(run_dir)

    with monkeypatch.context() as scoped:
        adapter_calls: list[str] = []
        _forbid_adapter(scoped, adapter_calls)
        code, out, err = resume(run_id, capsys, kafka_bootstrap=changed, monkeypatch=scoped)
        assert "approval_digest_mismatch" in err, (code, out, err)
        assert code == 1
        assert adapter_calls == []
        assert not (run_dir / "workspace").exists()
        assert state_snapshot(run_dir) == snapshot
        assert original not in out + err
        assert changed not in out + err

    for relative in ("artifacts/human_gate/approval_record.json", "trace.jsonl"):
        text = (run_dir / relative).read_text(encoding="utf-8")
        assert original not in text, relative
        assert changed not in text, relative


def test_approval_scope_values_do_not_leak(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure_scripted(monkeypatch, tmp_path)
    kube_env = _set_kube_env(monkeypatch, tmp_path)
    run_dir, run_id = start_paused_run(monkeypatch, tmp_path, capsys, PINGPONG_DIR)
    scope_digest = target_scope_digest(
        FactoryConfig(
            target_kind="kubernetes",
            registry=kube_env["FACTORY_REGISTRY"],
            buildkit_addr=kube_env["FACTORY_BUILDKIT_ADDR"],
            gitops_repo=Path(kube_env["FACTORY_GITOPS_REPO"]),
            gitops_branch=kube_env["FACTORY_GITOPS_BRANCH"],
            gitops_remote=kube_env["FACTORY_GITOPS_REMOTE"],
            argocd_url=kube_env["FACTORY_ARGOCD_URL"],
            argocd_app=kube_env["FACTORY_ARGOCD_APP"],
            kubeconfig=Path(kube_env["FACTORY_KUBECONFIG"]),
        )
    )
    assert _SHA256_RE.fullmatch(scope_digest)

    code = main(["approve", run_id, "--by", "Alice", "--note", "approved for lab"])
    captured = capsys.readouterr()
    assert code == 0, captured
    artifact_path = run_dir / "artifacts" / "human_gate" / "approval_record.json"
    artifact_text = artifact_path.read_text(encoding="utf-8")
    payload = json.loads(artifact_text)["payload"]
    assert payload["schema_version"] == "2"
    assert payload["target_scope_digest"] == scope_digest
    assert scope_digest in artifact_text
    trace_text = (run_dir / "trace.jsonl").read_text(encoding="utf-8")
    assert scope_digest in trace_text

    forbidden = [
        kube_env["FACTORY_REGISTRY"],
        kube_env["FACTORY_REGISTRY"].rstrip("/"),
        kube_env["FACTORY_BUILDKIT_ADDR"],
        kube_env["FACTORY_GITOPS_REPO"],
        kube_env["FACTORY_GITOPS_BRANCH"],
        kube_env["FACTORY_GITOPS_REMOTE"],
        kube_env["FACTORY_GITOPS_TOKEN"],
        kube_env["FACTORY_ARGOCD_URL"],
        kube_env["FACTORY_ARGOCD_APP"],
        kube_env["FACTORY_ARGOCD_TOKEN"],
        kube_env["FACTORY_KUBECONFIG"],
    ]
    for value in forbidden:
        assert value not in artifact_text, value
        assert value not in trace_text, value
        assert value not in captured.out + captured.err, value

    changed_registry = "new-registry.secret.example:5000/team/"
    monkeypatch.setenv("FACTORY_REGISTRY", changed_registry)
    changed_digest = target_scope_digest(
        FactoryConfig(
            target_kind="kubernetes",
            registry=changed_registry,
            buildkit_addr=kube_env["FACTORY_BUILDKIT_ADDR"],
            gitops_repo=Path(kube_env["FACTORY_GITOPS_REPO"]),
            gitops_branch=kube_env["FACTORY_GITOPS_BRANCH"],
            gitops_remote=kube_env["FACTORY_GITOPS_REMOTE"],
            argocd_url=kube_env["FACTORY_ARGOCD_URL"],
            argocd_app=kube_env["FACTORY_ARGOCD_APP"],
            kubeconfig=Path(kube_env["FACTORY_KUBECONFIG"]),
        )
    )
    assert changed_digest != scope_digest
    snapshot = state_snapshot(run_dir)
    code = main(["verify-approval", run_id])
    captured = capsys.readouterr()
    assert code == 1
    assert "approval_digest_mismatch" in captured.err
    assert scope_digest in captured.err
    assert changed_digest in captured.err
    assert changed_registry not in captured.err
    assert changed_registry.rstrip("/") not in captured.err
    assert state_snapshot(run_dir) == snapshot
    for value in forbidden:
        assert value not in captured.err, value

    for path in run_dir.rglob("*"):
        if not path.is_file():
            continue
        data = path.read_bytes()
        for value in forbidden:
            assert value.encode("utf-8") not in data, (path, value)


def test_g2_rejects_approval_artifact_without_v2_scope_binding(tmp_path: Path) -> None:
    local_digest = target_scope_digest(FactoryConfig())
    store, run_dir = _build_paused_run(tmp_path)
    try:
        approve_run(
            store,
            run_dir,
            RUN_ID,
            approver="alice",
            target_scope_digest=local_digest,
            redactor=Redactor(),
            decided_at="2026-12-26T12:02:00Z",
        )
        spec_result = run_deterministic_validation(PINGPONG_DIR)
        assert spec_result.spec is not None
        spec = spec_result.spec
        manifest = load_template_manifest()
        redactor = Redactor()
        gate = build_g2_evidence(
            store=store,
            run_dir=run_dir,
            run_id=RUN_ID,
            spec=spec,
            manifest=manifest,
            redactor=redactor,
        )
        assert gate.status == "pass"
        assert gate.facts["digests_match"] is True
        assert gate_evidence_is_valid(gate) is True

        artifact_path = run_dir / "artifacts" / "human_gate" / "approval_record.json"
        original_payload = json.loads(artifact_path.read_bytes())["payload"]
        artifacts = ArtifactStore(run_dir, RUN_ID)

        def legacy_schema(payload: dict[str, Any]) -> None:
            payload["schema_version"] = "1"

        def missing_scope(payload: dict[str, Any]) -> None:
            payload.pop("target_scope_digest", None)

        def malformed_scope(payload: dict[str, Any]) -> None:
            payload["target_scope_digest"] = "sha256:not-a-valid-digest"

        for name, mutate in (
            ("legacy-schema", legacy_schema),
            ("missing-scope", missing_scope),
            ("malformed-scope", malformed_scope),
        ):
            payload = copy.deepcopy(original_payload)
            mutate(payload)
            meta = artifacts.write("human_gate", ARTIFACT_APPROVAL_RECORD, payload)
            store.commit_step(RUN_ID, "human_gate", "approval_yes", {}, 0, [meta])
            bad_gate = build_g2_evidence(
                store=store,
                run_dir=run_dir,
                run_id=RUN_ID,
                spec=spec,
                manifest=manifest,
                redactor=redactor,
            )
            assert bad_gate.status == "fail", name
            assert bad_gate.facts["digests_match"] is False, name
            assert bad_gate.facts.get("errors"), name
            assert gate_evidence_is_valid(bad_gate) is False, name
    finally:
        store.close()


def test_approval_metadata_redacts_configured_scope_values_for_human_and_replay(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure_scripted(monkeypatch, tmp_path)
    gitops_real = tmp_path / "gitops-real"
    gitops_real.mkdir()
    kubeconfig_real = tmp_path / "kubeconfig-real"
    kubeconfig_real.write_text("apiVersion: v1\n", encoding="utf-8")
    gitops_link = tmp_path / "gitops-link"
    gitops_link.symlink_to(gitops_real, target_is_directory=True)
    kubeconfig_link = tmp_path / "kubeconfig-link"
    kubeconfig_link.symlink_to(kubeconfig_real)
    kube_env = _set_kube_env(
        monkeypatch,
        tmp_path,
        gitops_branch="scope-branch-secret",
    )
    monkeypatch.setenv("FACTORY_GITOPS_REPO", str(gitops_link))
    monkeypatch.setenv("FACTORY_KUBECONFIG", str(kubeconfig_link))
    kube_env["FACTORY_GITOPS_REPO"] = str(gitops_link)
    kube_env["FACTORY_KUBECONFIG"] = str(kubeconfig_link)

    raw_values = [value for key, value in kube_env.items() if key != "FACTORY_TARGET" and value]
    raw_values.extend([str(gitops_real.resolve()), str(kubeconfig_real.resolve())])
    raw_values = list(dict.fromkeys(raw_values))
    scope_note = "approved scope: " + ", ".join(raw_values)
    scope_approver = f"Alice {kube_env['FACTORY_ARGOCD_APP']} {kube_env['FACTORY_GITOPS_BRANCH']}"
    expected_scope_digest = target_scope_digest(load_config())

    def assert_clean(
        run_dir: Path,
        run_id: str,
        captured: Any,
        *,
        expect_redaction: bool,
    ) -> None:
        with RunStore(run_dir / "state.sqlite3") as store:
            approval = store.latest_approval(run_id)
        assert approval is not None
        artifact_path = run_dir / "artifacts" / "human_gate" / "approval_record.json"
        artifact_text = artifact_path.read_text(encoding="utf-8")
        payload = json.loads(artifact_text)["payload"]
        trace_text = (run_dir / "trace.jsonl").read_text(encoding="utf-8")
        output = captured.out + captured.err
        texts = [
            str(approval),
            artifact_text,
            json.dumps(payload),
            trace_text,
            output,
        ]
        if expect_redaction:
            assert "[REDACTED]" in approval["note"]
            assert "[REDACTED]" in approval["approver"]
            assert "[REDACTED]" in payload["note"]
            assert "[REDACTED]" in payload["approver"]
        for value in raw_values:
            assert value not in approval["note"], value
            assert value not in approval["approver"], value
            for text in texts:
                assert value not in text, (run_id, value)

    run_dir, run_id = start_paused_run(monkeypatch, tmp_path, capsys, PINGPONG_DIR)
    code = main(["approve", run_id, "--by", scope_approver, "--note", scope_note])
    captured = capsys.readouterr()
    assert code == 0, captured
    assert_clean(run_dir, run_id, captured, expect_redaction=True)
    with RunStore(run_dir / "state.sqlite3") as store:
        artifact_payload = json.loads(
            (run_dir / "artifacts" / "human_gate" / "approval_record.json").read_text(
                encoding="utf-8"
            )
        )["payload"]
    assert artifact_payload["schema_version"] == "2"
    assert artifact_payload["target_scope_digest"] == expected_scope_digest

    replay_root = tmp_path / "replay"
    replay_root.mkdir()
    replay_run_dir, replay_run_id = start_paused_run(monkeypatch, replay_root, capsys, PINGPONG_DIR)
    with RunStore(replay_run_dir / "state.sqlite3") as store:
        digests = compute_run_digests(store, replay_run_dir, replay_run_id)
    replay_artifact = tmp_path / "scope-replay.json"
    replay_artifact.write_text(
        json.dumps(
            {
                "schema_version": "2",
                "target_scope_digest": expected_scope_digest,
                "decision": "yes",
                **digests.model_dump(mode="json"),
                "approver": scope_approver,
                "decided_at": "2026-12-26T12:00:00Z",
                "note": scope_note,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    code = main(["approve", replay_run_id, "--from-artifact", str(replay_artifact)])
    captured = capsys.readouterr()
    assert code == 0, captured
    assert_clean(replay_run_dir, replay_run_id, captured, expect_redaction=True)


def test_resume_pins_resolved_scope_paths_against_symlink_retarget(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure_scripted(monkeypatch, tmp_path)
    gitops_a = tmp_path / "gitops-a"
    gitops_a.mkdir()
    kubeconfig_a = tmp_path / "kubeconfig-a"
    kubeconfig_a.write_text("apiVersion: v1\n", encoding="utf-8")
    gitops_b = tmp_path / "gitops-b"
    gitops_b.mkdir()
    kubeconfig_b = tmp_path / "kubeconfig-b"
    kubeconfig_b.write_text("apiVersion: v1\n", encoding="utf-8")
    gitops_link = tmp_path / "gitops-link"
    gitops_link.symlink_to(gitops_a, target_is_directory=True)
    kubeconfig_link = tmp_path / "kubeconfig-link"
    kubeconfig_link.symlink_to(kubeconfig_a)
    _set_kube_env(monkeypatch, tmp_path)
    monkeypatch.setenv("FACTORY_GITOPS_REPO", str(gitops_link))
    monkeypatch.setenv("FACTORY_KUBECONFIG", str(kubeconfig_link))

    run_dir, run_id = start_paused_run(monkeypatch, tmp_path, capsys, PINGPONG_DIR)
    approve(run_id, capsys)
    assert gitops_link.resolve() == gitops_a.resolve()
    assert kubeconfig_link.resolve() == kubeconfig_a.resolve()

    real_verifier = resume_module.run_verifier_repair_stage
    retargeted: list[str] = []

    def verifier_then_retarget(**kwargs: Any) -> Any:
        report = real_verifier(**kwargs)
        gitops_link.unlink()
        gitops_link.symlink_to(gitops_b, target_is_directory=True)
        kubeconfig_link.unlink()
        kubeconfig_link.symlink_to(kubeconfig_b)
        retargeted.append("retargeted")
        return report

    monkeypatch.setattr(
        resume_module,
        "run_verifier_repair_stage",
        verifier_then_retarget,
    )
    release_configs: list[FactoryConfig] = []

    def capture_target(**kwargs: Any) -> StaticReleaseTarget:
        release_configs.append(kwargs["config"])
        return StaticReleaseTarget(kwargs["spec"])

    monkeypatch.setattr(resume_module, "make_release_target", capture_target)
    code, out, err = resume(run_id, capsys)
    assert retargeted == ["retargeted"]
    assert gitops_link.resolve() == gitops_b.resolve()
    assert kubeconfig_link.resolve() == kubeconfig_b.resolve()
    assert code == 0, (out, err)
    assert len(release_configs) == 1
    release_config = release_configs[0]
    assert release_config.gitops_repo == gitops_a.resolve()
    assert release_config.kubeconfig == kubeconfig_a.resolve()
    assert release_config.gitops_repo != gitops_b.resolve()
    assert release_config.kubeconfig != kubeconfig_b.resolve()


def test_target_scope_digest_matches_for_symlink_and_resolved_configs(tmp_path: Path) -> None:
    gitops_real = tmp_path / "gitops-real"
    gitops_real.mkdir()
    kubeconfig_real = tmp_path / "kubeconfig-real"
    kubeconfig_real.write_text("apiVersion: v1\n", encoding="utf-8")
    gitops_link = tmp_path / "gitops-link"
    gitops_link.symlink_to(gitops_real, target_is_directory=True)
    kubeconfig_link = tmp_path / "kubeconfig-link"
    kubeconfig_link.symlink_to(kubeconfig_real)
    unresolved = _kube_config(gitops_repo=gitops_link, kubeconfig=kubeconfig_link)
    resolved = resolve_target_scope_config(unresolved)
    assert resolved.gitops_repo == gitops_real.resolve()
    assert resolved.kubeconfig == kubeconfig_real.resolve()
    assert resolve_target_scope_config(resolved) == resolved
    assert target_scope_document(unresolved) == target_scope_document(resolved)
    assert target_scope_digest(unresolved) == target_scope_digest(resolved)
    assert resolved_target_scope_digest(resolved) == target_scope_digest(resolved)
    assert resolved_target_scope_digest(resolved) != resolved_target_scope_digest(unresolved)


def test_scope_value_redaction_preserves_run_id_for_approval_verify_reject_and_replay(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure_scripted(monkeypatch, tmp_path)
    kube_env = _set_kube_env(monkeypatch, tmp_path, gitops_branch="scope-branch-secret")
    monkeypatch.setenv("FACTORY_ARGOCD_APP", "pingpong")
    kube_env["FACTORY_ARGOCD_APP"] = "pingpong"
    scope_digest = target_scope_digest(load_config())

    run_dir, run_id = start_paused_run(monkeypatch, tmp_path, capsys, PINGPONG_DIR)
    assert "pingpong" in run_id
    note = (
        f"approved pingpong {kube_env['FACTORY_GITOPS_BRANCH']} {kube_env['FACTORY_GITOPS_REPO']}"
    )
    code = main(["approve", run_id, "--by", "Alice pingpong", "--note", note])
    captured = capsys.readouterr()
    assert code == 0, captured
    code = main(["verify-approval", run_id])
    captured = capsys.readouterr()
    assert code == 0, captured
    assert "status: verified" in captured.out

    artifact_path = run_dir / "artifacts" / "human_gate" / "approval_record.json"
    document = json.loads(artifact_path.read_text(encoding="utf-8"))
    payload = document["payload"]
    assert document["run_id"] == run_id
    assert payload["run_id"] == run_id
    assert payload["target_scope_digest"] == scope_digest
    assert payload["approver"] == "Alice [REDACTED]"
    assert "pingpong" not in payload["approver"]
    assert "pingpong" not in payload["note"]
    assert kube_env["FACTORY_GITOPS_BRANCH"] not in payload["note"]
    assert kube_env["FACTORY_GITOPS_REPO"] not in payload["note"]
    with RunStore(run_dir / "state.sqlite3") as store:
        row = store.latest_approval(run_id)
    assert row is not None
    assert row["run_id"] == run_id
    assert row["approver"] == "Alice [REDACTED]"
    assert "pingpong" not in row["note"]

    replay_root = tmp_path / "replay"
    replay_root.mkdir()
    configure_scripted(monkeypatch, replay_root)
    replay_run_dir, replay_run_id = start_paused_run(monkeypatch, replay_root, capsys, PINGPONG_DIR)
    assert "pingpong" in replay_run_id
    with RunStore(replay_run_dir / "state.sqlite3") as store:
        digests = compute_run_digests(store, replay_run_dir, replay_run_id)
    replay_artifact = tmp_path / "replay-scope.json"
    replay_artifact.write_text(
        json.dumps(
            {
                "schema_version": "2",
                "target_scope_digest": scope_digest,
                "decision": "yes",
                **digests.model_dump(mode="json"),
                "approver": "Bob pingpong",
                "decided_at": "2026-12-26T12:00:00Z",
                "note": f"replay pingpong {kube_env['FACTORY_GITOPS_BRANCH']}",
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    code = main(["approve", replay_run_id, "--from-artifact", str(replay_artifact)])
    captured = capsys.readouterr()
    assert code == 0, captured
    code = main(["verify-approval", replay_run_id])
    captured = capsys.readouterr()
    assert code == 0, captured
    replay_doc = json.loads(
        (replay_run_dir / "artifacts" / "human_gate" / "approval_record.json").read_text(
            encoding="utf-8"
        )
    )
    replay_payload = replay_doc["payload"]
    assert replay_doc["run_id"] == replay_run_id
    assert replay_payload["run_id"] == replay_run_id
    assert replay_payload["approver"] == "Bob [REDACTED]"
    assert "pingpong" not in replay_payload["approver"]
    assert "pingpong" not in replay_payload["note"]
    assert kube_env["FACTORY_GITOPS_BRANCH"] not in replay_payload["note"]
    with RunStore(replay_run_dir / "state.sqlite3") as store:
        replay_row = store.latest_approval(replay_run_id)
    assert replay_row is not None
    assert replay_row["run_id"] == replay_run_id
    assert "pingpong" not in replay_row["note"]

    reject_root = tmp_path / "reject"
    reject_root.mkdir()
    configure_scripted(monkeypatch, reject_root)
    reject_run_dir, reject_run_id = start_paused_run(monkeypatch, reject_root, capsys, PINGPONG_DIR)
    code = main(
        [
            "reject",
            reject_run_id,
            "--by",
            "Carol pingpong",
            "--note",
            f"reject pingpong {kube_env['FACTORY_GITOPS_BRANCH']}",
        ]
    )
    captured = capsys.readouterr()
    assert code == 0, captured
    reject_doc = json.loads(
        (reject_run_dir / "artifacts" / "human_gate" / "approval_record.json").read_text(
            encoding="utf-8"
        )
    )
    reject_payload = reject_doc["payload"]
    assert reject_doc["run_id"] == reject_run_id
    assert reject_payload["run_id"] == reject_run_id
    assert reject_payload["target_scope_digest"] is None
    assert reject_payload["approver"] == "Carol [REDACTED]"
    assert "pingpong" not in reject_payload["note"]
    assert kube_env["FACTORY_GITOPS_BRANCH"] not in reject_payload["note"]
