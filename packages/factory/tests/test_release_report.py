from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from build_helpers import (
    PINGPONG_DIR,
    REPO_ROOT,
    StaticReleaseTarget,
    approve,
    artifact_payload,
    clean_factory_env,
    connect,
    execute_sql,
    metric_value,
    resume,
    rows,
    run_id_from_output,
    run_row,
    start_paused_run,
)
from factory_harness.limits import LimitExceeded, LimitTracker, RunLimits
from factory_harness.metrics import catalog
from factory_harness.metrics.registry import HarnessMetrics
from factory_harness.redaction import Redactor
from factory_harness.state.artifacts import ArtifactStore
from factory_harness.state.store import RunStore
from factory_harness.tools import (
    ToolExecutor,
    build_workspace_tool_registry,
    load_workspace_policy,
)
from jsonschema import Draft202012Validator
from service_factory.cli import main
from service_factory.config import FactoryConfig
from service_factory.gates.evidence import GateEvidence
from service_factory.gates.report_models import (
    REQUIRED_FACTS_BY_GATE,
    REQUIRED_FACTS_BY_TARGET,
    REQUIRED_GATE_IDS,
)
from service_factory.gates.reporter import (
    assemble_gates,
    build_g1_evidence,
    build_g2_evidence,
    build_g6_evidence,
    build_g7_evidence,
    build_g8_evidence,
    build_g9_evidence,
    compute_manual_edits,
    gate_evidence_is_valid,
    record_release_gate_evidence,
    report_overall,
)
from service_factory.golden_path.manifest import load_template_manifest
from service_factory.pipeline import resume as resume_module
from service_factory.pipeline.release import (
    ReleaseTargetUnavailable,
    make_release_target,
    run_release_stage,
)
from service_factory.planner.models import Plan
from service_factory.release import (
    BuildImageResult,
    DeployResult,
    ObservabilityResult,
    ReadyResult,
    ReleaseEvidence,
    ReleaseTarget,
    SmokeCheckResult,
    SmokeResult,
)
from service_factory.release.local import LocalTarget, _dashboard_selectors, _selector_matches
from service_factory.render import render_workspace
from service_factory.spec.deterministic import run_deterministic_validation
from service_factory.spec.models import ApiOperation, KafkaEventCheck, NormalizedSpec

SECRET = "supersecrettokenvalue123456"
PRIVATE_IP = "10.20.30.40"
GATE_KEYS = {
    "gate_id",
    "name",
    "status",
    "required",
    "started_at",
    "finished_at",
    "command",
    "exit_code",
    "facts",
    "artifacts",
}


@pytest.fixture(autouse=True)
def _environment(monkeypatch: pytest.MonkeyPatch) -> None:
    clean_factory_env(monkeypatch)


def _spec(folder: Path = PINGPONG_DIR) -> NormalizedSpec:
    manifest = load_template_manifest()
    validated = run_deterministic_validation(folder, manifest)
    assert validated.spec is not None
    return NormalizedSpec.model_validate(validated.spec.model_dump(mode="json"))


def _release_evidence(
    spec: NormalizedSpec,
    *,
    target_kind: str = "local",
    build_ok: bool = True,
    digest: str | None = "sha256:" + "a" * 64,
    deploy_ok: bool = True,
    ready_ok: bool = True,
    ready_facts: dict[str, Any] | None = None,
    smoke_ok: bool = True,
    obs_ok: bool = True,
    obs_facts: dict[str, Any] | None = None,
    smoke_checks: list[SmokeCheckResult] | None = None,
    smoke_facts: dict[str, Any] | None = None,
) -> ReleaseEvidence:
    build = BuildImageResult(
        ok=build_ok,
        image_digest=digest if build_ok else None,
        image_tag="svc:test",
        command="fake:build",
        exit_code=0 if build_ok else 1,
        facts={"build_ok": build_ok},
    )
    deploy = DeployResult(
        ok=deploy_ok,
        target_kind="kubernetes" if target_kind == "kubernetes" else "local",
        command="fake:deploy",
        exit_code=0 if deploy_ok else 1,
        facts={"deploy_ok": deploy_ok},
    )
    ready = ReadyResult(
        ok=ready_ok,
        command="fake:ready",
        exit_code=0 if ready_ok else 1,
        facts=ready_facts
        if ready_facts is not None
        else {"healthy": ready_ok, "containers": [{"service": "api", "health": "healthy"}]},
    )
    if smoke_checks is None:
        smoke_checks = [
            SmokeCheckResult(
                check_id=check.id,
                check_type=check.type,
                passed=smoke_ok,
                facts={"fake": True},
            )
            for check in spec.dod
        ]
    smoke = SmokeResult(
        ok=smoke_ok,
        run_marker="fake-marker",
        checks=smoke_checks,
        command="fake:smoke",
        exit_code=0 if smoke_ok else 1,
        facts=smoke_facts or {"all_passed": smoke_ok},
    )
    default_obs_facts: dict[str, Any]
    if target_kind == "kubernetes":
        default_obs_facts = {
            "target_kind": "kubernetes",
            "required_series_present": obs_ok,
            "missing_series": [],
            "dashboard_configmap_applied": obs_ok,
            "dashboard_configmap_name": f"{spec.service_name}-dashboard",
            "namespace": f"{spec.service_name}-test",
            "dashboard_queries": ["http_requests_total"],
        }
    else:
        default_obs_facts = {
            "target_kind": "local",
            "required_series_present": obs_ok,
            "missing_series": [],
            "dashboard_valid": obs_ok,
            "dashboard_queries": ["http_requests_total"],
            "dashboard_missing_series": [],
        }
    observability = ObservabilityResult(
        ok=obs_ok,
        command="fake:obs",
        exit_code=0 if obs_ok else 1,
        facts=obs_facts if obs_facts is not None else default_obs_facts,
    )
    return ReleaseEvidence(
        service_name=spec.service_name,
        spec_digest=spec.spec_digest,
        target_kind="kubernetes" if target_kind == "kubernetes" else "local",
        status="pass" if all([build_ok, deploy_ok, ready_ok, smoke_ok, obs_ok]) else "fail",
        build=build,
        deploy=deploy,
        ready=ready,
        smoke=smoke,
        observability=observability,
    )


def test_g1_passes_only_with_passing_zero_error_verdict_matching_spec_digest(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    run_dir, run_id = start_paused_run(monkeypatch, tmp_path, capsys, PINGPONG_DIR)
    spec = _spec()
    store = RunStore(run_dir / "state.sqlite3")
    try:
        redactor = Redactor()
        gate = build_g1_evidence(
            store=store,
            run_dir=run_dir,
            run_id=run_id,
            spec=spec,
            redactor=redactor,
        )
        assert gate.status == "pass"
        assert gate.facts["verdict_status"] == "pass"
        assert gate.facts["error_count"] == 0
        assert gate.facts["matches_spec_digest"] is True
        assert gate.facts["spec_digest"] == spec.spec_digest
        assert gate_evidence_is_valid(gate) is True
        assert {entry.path for entry in gate.artifacts} >= {
            "artifacts/spec_gate/validation_verdict.json",
            "artifacts/spec_gate/normalized_spec.json",
        }

        # A rejected verdict with an error and matching digest must fail G1.
        verdict = artifact_payload(run_dir, "spec_gate", "validation_verdict")
        rejected = {
            **verdict,
            "status": "rejected",
            "errors": [
                {
                    "code": "spec_schema_error",
                    "rule_id": "purpose",
                    "location": "spec.yaml",
                    "message": "missing purpose",
                }
            ],
        }
        meta = ArtifactStore(run_dir, run_id, redactor).write(
            "spec_gate", "validation_verdict", rejected
        )
        store.commit_step(run_id, "spec_gate", "test_rejected", {}, 0, [meta])
        rejected_gate = build_g1_evidence(
            store=store, run_dir=run_dir, run_id=run_id, spec=spec, redactor=redactor
        )
        assert rejected_gate.status == "fail"
        assert rejected_gate.facts["verdict_status"] == "rejected"
        assert rejected_gate.facts["error_count"] == 1
        assert gate_evidence_is_valid(rejected_gate) is False

        # Missing/tampered artifact fails closed without marking G1 pass.
        verdict_path = run_dir / "artifacts" / "spec_gate" / "validation_verdict.json"
        verdict_path.unlink()
        missing_gate = build_g1_evidence(
            store=store, run_dir=run_dir, run_id=run_id, spec=spec, redactor=redactor
        )
        assert missing_gate.status == "fail"
        assert gate_evidence_is_valid(missing_gate) is False
    finally:
        store.close()


def test_g2_requires_valid_coverage_and_matching_four_digests_and_approval(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    run_dir, run_id = start_paused_run(monkeypatch, tmp_path, capsys, PINGPONG_DIR)
    approve(run_id, capsys)
    spec = _spec()
    manifest = load_template_manifest()
    store = RunStore(run_dir / "state.sqlite3")
    try:
        redactor = Redactor()
        gate = build_g2_evidence(
            store=store,
            run_dir=run_dir,
            run_id=run_id,
            spec=spec,
            manifest=manifest,
            redactor=redactor,
        )
        assert gate.status == "pass"
        assert gate.facts["plan_valid"] is True
        assert gate.facts["dod_preview_valid"] is True
        assert gate.facts["coverage_valid"] is True
        assert gate.facts["approval_decision"] == "yes"
        assert gate.facts["digests_match"] is True
        assert gate.facts["factory_version_match"] is True
        assert gate_evidence_is_valid(gate) is True
        approval = store.latest_approval(run_id)
        assert approval is not None
        for key in (
            "spec_digest",
            "plan_digest",
            "dod_digest",
            "template_manifest_digest",
        ):
            assert gate.facts[key] == approval[key]
        assert {entry.path for entry in gate.artifacts} >= {
            "artifacts/planner/plan.json",
            "artifacts/planner/dod_preview.json",
            "artifacts/human_gate/approval_record.json",
        }

        plan_path = run_dir / "artifacts" / "planner" / "plan.json"
        original_plan = plan_path.read_bytes()
        plan_path.write_bytes(original_plan + b" ")
        tampered = build_g2_evidence(
            store=store,
            run_dir=run_dir,
            run_id=run_id,
            spec=spec,
            manifest=manifest,
            redactor=redactor,
        )
        assert tampered.status == "fail"
        assert tampered.facts["plan_valid"] is False
        assert tampered.facts["digests_match"] is False
        assert gate_evidence_is_valid(tampered) is False
        plan_path.write_bytes(original_plan)

        approval_path = run_dir / "artifacts" / "human_gate" / "approval_record.json"
        original_approval = approval_path.read_bytes()
        approval_path.unlink()
        missing_approval = build_g2_evidence(
            store=store,
            run_dir=run_dir,
            run_id=run_id,
            spec=spec,
            manifest=manifest,
            redactor=redactor,
        )
        assert missing_approval.status == "fail"
        assert gate_evidence_is_valid(missing_approval) is False
        approval_path.write_bytes(original_approval)

        execute_sql(
            run_dir,
            "UPDATE approvals SET plan_digest = ? WHERE run_id = ?",
            ("sha256:" + "0" * 64, run_id),
        )
        digest_mismatch = build_g2_evidence(
            store=store,
            run_dir=run_dir,
            run_id=run_id,
            spec=spec,
            manifest=manifest,
            redactor=redactor,
        )
        assert digest_mismatch.status == "fail"
        assert digest_mismatch.facts["plan_valid"] is True
        assert digest_mismatch.facts["digests_match"] is False
        assert gate_evidence_is_valid(digest_mismatch) is False
        execute_sql(
            run_dir,
            "UPDATE approvals SET plan_digest = ?, factory_version = ? WHERE run_id = ?",
            (gate.facts["plan_digest"], "0.0.1", run_id),
        )
        version_mismatch = build_g2_evidence(
            store=store,
            run_dir=run_dir,
            run_id=run_id,
            spec=spec,
            manifest=manifest,
            redactor=redactor,
        )
        assert version_mismatch.status == "fail"
        assert version_mismatch.facts["factory_version_match"] is False
        execute_sql(
            run_dir,
            "UPDATE approvals SET factory_version = ? WHERE run_id = ?",
            (gate.facts["factory_version"], run_id),
        )

        # A schema-valid plan missing an operation must fail coverage validation.
        original_plan_payload = artifact_payload(run_dir, "planner", "plan")
        incomplete_plan = {
            **original_plan_payload,
            "operations": original_plan_payload["operations"][:0],
        }
        meta = ArtifactStore(run_dir, run_id, redactor).write("planner", "plan", incomplete_plan)
        store.commit_step(run_id, "planner", "test_incomplete_plan", {}, 0, [meta])
        coverage_fail = build_g2_evidence(
            store=store,
            run_dir=run_dir,
            run_id=run_id,
            spec=spec,
            manifest=manifest,
            redactor=redactor,
        )
        assert coverage_fail.status == "fail"
        assert coverage_fail.facts["plan_valid"] is True
        assert coverage_fail.facts["coverage_valid"] is False
        assert gate_evidence_is_valid(coverage_fail) is False
    finally:
        store.close()


def test_g6_to_g9_evidence_rules_and_kubernetes_target_fact_fixtures() -> None:
    spec = _spec()
    redactor = Redactor()

    g6_pass = build_g6_evidence(_release_evidence(spec), redactor)
    assert g6_pass.status == "pass"
    assert gate_evidence_is_valid(g6_pass) is True
    g6_fail = build_g6_evidence(_release_evidence(spec, build_ok=False), redactor)
    assert g6_fail.status == "fail"
    assert gate_evidence_is_valid(g6_fail) is False
    g6_bad_digest = build_g6_evidence(_release_evidence(spec, digest="not-a-digest"), redactor)
    assert g6_bad_digest.status == "fail"

    local_g7 = build_g7_evidence(_release_evidence(spec), redactor)
    assert local_g7.status == "pass"
    assert local_g7.facts["target_kind"] == "local"
    assert gate_evidence_is_valid(local_g7) is True
    unhealthy_g7 = build_g7_evidence(
        _release_evidence(spec, ready_facts={"healthy": False}), redactor
    )
    assert unhealthy_g7.status == "fail"
    assert gate_evidence_is_valid(unhealthy_g7) is False

    digest = "sha256:" + "b" * 64
    k8s_ready = {
        "healthy": True,
        "sync_revision": "commit123",
        "release_commit": "commit123",
        "running_image_digest": digest,
        "ready_replicas": 1,
    }
    k8s_ok = build_g7_evidence(
        _release_evidence(
            spec,
            target_kind="kubernetes",
            digest=digest,
            ready_facts=k8s_ready,
        ),
        redactor,
    )
    assert k8s_ok.status == "pass"
    assert k8s_ok.facts["sync_revision_match"] is True
    assert k8s_ok.facts["image_digest_match"] is True
    assert gate_evidence_is_valid(k8s_ok) is True
    for mutation in (
        {"sync_revision": "other-commit"},
        {"release_commit": "other-commit"},
        {"running_image_digest": "sha256:" + "c" * 64},
        {"ready_replicas": 0},
    ):
        bad_ready = {**k8s_ready, **mutation}
        bad = build_g7_evidence(
            _release_evidence(
                spec,
                target_kind="kubernetes",
                digest=digest,
                ready_facts=bad_ready,
            ),
            redactor,
        )
        assert bad.status == "fail", mutation
        assert gate_evidence_is_valid(bad) is False, mutation

    g8_pass = build_g8_evidence(_release_evidence(spec), spec=spec, redactor=redactor)
    assert g8_pass.status == "pass"
    assert gate_evidence_is_valid(g8_pass) is True
    missing_checks = build_g8_evidence(
        _release_evidence(
            spec,
            smoke_checks=[
                SmokeCheckResult(
                    check_id=spec.dod[0].id,
                    check_type=spec.dod[0].type,
                    passed=True,
                    facts={},
                )
            ],
        ),
        spec=spec,
        redactor=redactor,
    )
    assert missing_checks.status == "fail"
    assert gate_evidence_is_valid(missing_checks) is False
    leaked = build_g8_evidence(
        _release_evidence(
            spec,
            smoke_facts={"all_passed": True},
            smoke_checks=[
                SmokeCheckResult(
                    check_id=check.id,
                    check_type=check.type,
                    passed=True,
                    facts={
                        "auth": f"Authorization: Bearer {SECRET}",
                        "host": PRIVATE_IP,
                    },
                )
                for check in spec.dod
            ],
        ),
        spec=spec,
        redactor=redactor,
    )
    leaked_text = json.dumps(leaked.model_dump(mode="json"))
    assert leaked.status == "pass"
    assert SECRET not in leaked_text
    assert PRIVATE_IP not in leaked_text

    g9_local = build_g9_evidence(_release_evidence(spec), spec=spec, redactor=redactor)
    assert g9_local.status == "pass"
    assert gate_evidence_is_valid(g9_local) is True
    bad_dashboard = _release_evidence(
        spec,
        obs_facts={
            "target_kind": "local",
            "required_series_present": True,
            "missing_series": [],
            "dashboard_valid": True,
            "dashboard_queries": ["http_requests_total"],
            "dashboard_missing_series": ["events_consumed_total"],
        },
    )
    g9_bad = build_g9_evidence(bad_dashboard, spec=spec, redactor=redactor)
    assert g9_bad.status == "fail"
    assert gate_evidence_is_valid(g9_bad) is False

    k8s_evidence = _release_evidence(
        spec,
        target_kind="kubernetes",
        digest=digest,
        ready_facts=k8s_ready,
    )
    g9_k8s = build_g9_evidence(k8s_evidence, spec=spec, redactor=redactor)
    assert g9_k8s.status == "pass"
    assert gate_evidence_is_valid(g9_k8s) is True
    configmap_missing = _release_evidence(
        spec,
        target_kind="kubernetes",
        digest=digest,
        ready_facts=k8s_ready,
        obs_facts={
            "target_kind": "kubernetes",
            "required_series_present": True,
            "missing_series": [],
            "dashboard_configmap_applied": False,
            "dashboard_configmap_name": f"{spec.service_name}-dashboard",
            "namespace": f"{spec.service_name}-test",
        },
    )
    assert build_g9_evidence(configmap_missing, spec=spec, redactor=redactor).status == "fail"
    wrong_namespace = _release_evidence(
        spec,
        target_kind="kubernetes",
        digest=digest,
        ready_facts=k8s_ready,
        obs_facts={
            "target_kind": "kubernetes",
            "required_series_present": True,
            "missing_series": [],
            "dashboard_configmap_applied": True,
            "dashboard_configmap_name": f"{spec.service_name}-dashboard",
            "namespace": "other-namespace",
        },
    )
    assert build_g9_evidence(wrong_namespace, spec=spec, redactor=redactor).status == "fail"


def test_gate_evidence_shape_and_unevidenced_pass_fail_closed() -> None:
    gate = GateEvidence(
        gate_id="G4",
        name="unit_tests",
        status="pass",
        required=True,
        started_at="2026-01-01T00:00:00Z",
        finished_at="2026-01-01T00:00:01Z",
        command="pytest",
        exit_code=0,
        facts={},
    )
    assert set(gate.model_dump(mode="json")) == GATE_KEYS
    assert gate_evidence_is_valid(gate) is False
    schema = json.loads(
        (REPO_ROOT / "contracts" / "gate-evidence.schema.json").read_text(encoding="utf-8")
    )
    assert schema["x-required-facts"] == {
        gate_id: list(facts) for gate_id, facts in sorted(REQUIRED_FACTS_BY_GATE.items())
    }
    assert schema["x-required-facts-by-target"] == {
        gate_id: {target: list(keys) for target, keys in sorted(targets.items())}
        for gate_id, targets in sorted(REQUIRED_FACTS_BY_TARGET.items())
    }
    assert not list(Draft202012Validator(schema).iter_errors(gate.model_dump(mode="json")))
    fabricated = [
        GateEvidence(
            gate_id=gate_id,
            name=gate_id,
            status="pass",
            required=True,
            started_at="2026-01-01T00:00:00Z",
            finished_at="2026-01-01T00:00:01Z",
            facts={},
        )
        for gate_id in REQUIRED_GATE_IDS
    ]
    assert report_overall(fabricated) == "fail"
    assert report_overall(fabricated[:-1]) == "fail"
    bad_digest = GateEvidence(
        gate_id="G6",
        name="container_build",
        status="pass",
        required=True,
        started_at="2026-01-01T00:00:00Z",
        finished_at="2026-01-01T00:00:01Z",
        facts={"build_ok": True, "image_digest": "sha256:"},
    )
    assert gate_evidence_is_valid(bad_digest) is False
    bad_checks = GateEvidence(
        gate_id="G8",
        name="smoke_e2e",
        status="pass",
        required=True,
        started_at="2026-01-01T00:00:00Z",
        finished_at="2026-01-01T00:00:01Z",
        facts={
            "target_kind": "local",
            "run_marker": "sf-run",
            "http_smoke_checks": 1,
            "kafka_event_checks": 1,
            "passed_checks": 2,
            "all_passed": True,
            "checks": [{"passed": True}, {"passed": True}],
        },
    )
    assert gate_evidence_is_valid(bad_checks) is False


def test_manual_edits_measure_attributed_unexplained_unaccounted_missing_and_volatile(
    tmp_path: Path,
) -> None:
    golden = load_template_manifest()
    spec = _spec()
    planner_payload = json.loads(
        (REPO_ROOT / "fixtures" / "scripted" / "default" / "planner" / "1.json").read_text(
            encoding="utf-8"
        )
    )["structured"]["plan"]
    plan = Plan.model_validate(planner_payload).model_copy(update={"spec_digest": spec.spec_digest})
    rendered = render_workspace(
        spec=spec,
        plan=plan,
        manifest=golden,
        run_dir=tmp_path / "run",
        redactor=Redactor(),
    )
    workspace = rendered.workspace_root
    store = RunStore(tmp_path / "state.sqlite3")
    store.create_run("run-1", "pingpong", "scripted", "0.1.0")
    try:
        policy = load_workspace_policy(workspace)
        executor = ToolExecutor(
            registry=build_workspace_tool_registry(),
            store=store,
            run_id="run-1",
            stage="builder",
            limits=LimitTracker(RunLimits()),
            metrics=HarnessMetrics(),
            redactor=Redactor(),
            workspace=workspace,
            policy=policy,
            allowlist=["list_files", "read_file", "write_file", "finish_stage"],
        )
        extra = "src/pingpong/domain/extra.py"
        result = executor.execute(
            "write_file",
            {"path": extra, "content": "VALUE = 1\n"},
            call_sequence=1,
        )
        assert result["path"] == extra
        assert compute_manual_edits(
            workspace=workspace, store=store, run_id="run-1"
        ).model_dump() == {"count": 0, "entries": []}

        (workspace / extra).write_text("VALUE = 2\n", encoding="utf-8")
        edits = compute_manual_edits(workspace=workspace, store=store, run_id="run-1")
        assert edits.count == 1
        assert edits.entries[0].path == extra
        assert edits.entries[0].reason == "unexplained_delta"
        assert edits.entries[0].expected_sha256 == result["sha256"]
        assert edits.entries[0].actual_sha256 is not None

        new_file = workspace / "src" / "pingpong" / "domain" / "manual.py"
        new_file.write_text("MANUAL = True\n", encoding="utf-8")
        edits = compute_manual_edits(workspace=workspace, store=store, run_id="run-1")
        assert edits.count == 2
        reasons = {entry.path: entry.reason for entry in edits.entries}
        assert reasons[extra] == "unexplained_delta"
        assert reasons["src/pingpong/domain/manual.py"] == "unaccounted_source_file"

        volatile = workspace / "__pycache__" / "manual.cpython-314.pyc"
        volatile.parent.mkdir(parents=True, exist_ok=True)
        volatile.write_bytes(b"cache")
        (workspace / ".coverage").write_text("coverage", encoding="utf-8")
        edits = compute_manual_edits(workspace=workspace, store=store, run_id="run-1")
        assert edits.count == 2

        new_file.unlink()
        (workspace / extra).unlink()
        edits = compute_manual_edits(workspace=workspace, store=store, run_id="run-1")
        reasons = {entry.path: entry.reason for entry in edits.entries}
        assert reasons[extra] == "missing_attributed_file"
    finally:
        store.close()


def test_manual_edits_do_not_report_missing_files_for_symlinked_workspace_root(
    tmp_path: Path,
) -> None:
    golden = load_template_manifest()
    spec = _spec()
    planner_payload = json.loads(
        (REPO_ROOT / "fixtures" / "scripted" / "default" / "planner" / "1.json").read_text(
            encoding="utf-8"
        )
    )["structured"]["plan"]
    plan = Plan.model_validate(planner_payload).model_copy(update={"spec_digest": spec.spec_digest})
    rendered = render_workspace(
        spec=spec,
        plan=plan,
        manifest=golden,
        run_dir=tmp_path / "run",
        redactor=Redactor(),
    )
    workspace = rendered.workspace_root
    store = RunStore(tmp_path / "state.sqlite3")
    store.create_run("run-1", "pingpong", "scripted", "0.1.0")
    try:
        policy = load_workspace_policy(workspace)
        executor = ToolExecutor(
            registry=build_workspace_tool_registry(),
            store=store,
            run_id="run-1",
            stage="builder",
            limits=LimitTracker(RunLimits()),
            metrics=HarnessMetrics(),
            redactor=Redactor(),
            workspace=workspace,
            policy=policy,
            allowlist=["list_files", "read_file", "write_file", "finish_stage"],
        )
        extra = "src/pingpong/domain/extra.py"
        result = executor.execute(
            "write_file",
            {"path": extra, "content": "VALUE = 1\n"},
            call_sequence=1,
        )
        assert result["path"] == extra

        link = tmp_path / "linked-workspace"
        link.symlink_to(workspace, target_is_directory=True)
        assert compute_manual_edits(workspace=link, store=store, run_id="run-1").model_dump() == {
            "count": 0,
            "entries": [],
        }

        (workspace / extra).write_text("VALUE = 2\n", encoding="utf-8")
        edits = compute_manual_edits(workspace=link, store=store, run_id="run-1")
        assert edits.count == 1
        assert edits.entries[0].path == extra
        assert edits.entries[0].reason == "unexplained_delta"
        assert edits.entries[0].expected_sha256 == result["sha256"]
        assert edits.entries[0].actual_sha256 is not None

        manual = "src/pingpong/domain/manual.py"
        (workspace / manual).write_text("MANUAL = True\n", encoding="utf-8")
        edits = compute_manual_edits(workspace=link, store=store, run_id="run-1")
        reasons = {entry.path: entry.reason for entry in edits.entries}
        assert reasons[extra] == "unexplained_delta"
        assert reasons[manual] == "unaccounted_source_file"

        broken = tmp_path / "broken"
        broken.symlink_to(tmp_path / "missing")
        broken_edits = compute_manual_edits(workspace=broken, store=store, run_id="run-1")
        assert broken_edits.count >= 0
        assert any(
            entry.path == extra
            and entry.reason == "missing_attributed_file"
            and entry.expected_sha256 == result["sha256"]
            for entry in broken_edits.entries
        )
    finally:
        store.close()


@pytest.mark.docker
def test_fake_local_target_passes_complete_pipeline_report_metrics_and_artifacts(
    kafka_bootstrap: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    run_dir, run_id = start_paused_run(monkeypatch, tmp_path, capsys, PINGPONG_DIR)
    approve(run_id, capsys)
    target_holder: list[StaticReleaseTarget] = []

    def factory(**kwargs: Any) -> StaticReleaseTarget:
        target = StaticReleaseTarget(kwargs["spec"])
        target_holder.append(target)
        return target

    monkeypatch.setattr(resume_module, "make_release_target", factory)
    code, out, err = resume(
        run_id, capsys, kafka_bootstrap=kafka_bootstrap, monkeypatch=monkeypatch
    )
    assert code == 0, (out, err)
    assert "status: completed" in out
    assert "report: report.json" in out
    assert "report_md: report.md" in out
    assert len(target_holder) == 1
    target = target_holder[0]
    assert isinstance(target, ReleaseTarget)
    assert target.call_order == [
        "build_image",
        "deploy",
        "wait_ready",
        "smoke",
        "observability_check",
    ]
    assert target.cleanup_calls == [True]
    row = run_row(run_dir, run_id)
    assert row["status"] == "completed"
    assert row["next_stage"] is None
    assert row["error_code"] is None

    conn = connect(run_dir)
    try:
        calls = rows(conn, "SELECT stage FROM model_calls ORDER BY id")
        assert {item["stage"] for item in calls} == {"spec_gate", "planner", "builder"}
        tools = rows(conn, "SELECT stage FROM tool_calls ORDER BY id")
        assert {item["stage"] for item in tools} == {"builder"}
        artifact_rows = rows(conn, "SELECT stage, artifact_type, path FROM artifacts ORDER BY id")
        assert ("release_verify", "release_evidence") in [
            (item["stage"], item["artifact_type"]) for item in artifact_rows
        ]
        assert ("dod_report", "run_report") in [
            (item["stage"], item["artifact_type"]) for item in artifact_rows
        ]
        assert ("dod_report", "run_report_markdown") in [
            (item["stage"], item["artifact_type"]) for item in artifact_rows
        ]
    finally:
        conn.close()

    report_doc = json.loads((run_dir / "report.json").read_text(encoding="utf-8"))
    report_schema = json.loads(
        (REPO_ROOT / "contracts" / "report.schema.json").read_text(encoding="utf-8")
    )
    from service_factory.gates.report_models import RunReport

    model_schema = RunReport.model_json_schema()
    assert set(report_schema["required"]) == set(model_schema["required"])
    assert set(report_schema["required"]) == {
        "schema_version",
        "run_id",
        "mode",
        "factory_version",
        "created_at",
        "spec",
        "validation",
        "approval",
        "target",
        "limits",
        "gates",
        "metrics",
        "manual_edits",
        "overall",
    }
    gate_schema = json.loads(
        (REPO_ROOT / "contracts" / "gate-evidence.schema.json").read_text(encoding="utf-8")
    )
    assert report_schema["$defs"]["GateEvidence"]["properties"] == gate_schema["properties"]
    assert not list(Draft202012Validator(report_schema).iter_errors(report_doc))
    assert set(report_doc) == {
        "schema_version",
        "run_id",
        "mode",
        "factory_version",
        "created_at",
        "spec",
        "validation",
        "approval",
        "target",
        "limits",
        "gates",
        "metrics",
        "manual_edits",
        "overall",
    }
    assert report_doc["overall"] == "pass"
    for timestamp in (
        report_doc["created_at"],
        report_doc["approval"]["decided_at"],
        *[gate["started_at"] for gate in report_doc["gates"]],
        *[gate["finished_at"] for gate in report_doc["gates"]],
    ):
        parsed = datetime.fromisoformat(str(timestamp).replace("Z", "+00:00"))
        assert parsed.tzinfo is not None
    assert report_doc["manual_edits"] == {"count": 0, "entries": []}
    assert [gate["gate_id"] for gate in report_doc["gates"]] == list(REQUIRED_GATE_IDS)
    assert all(gate["status"] == "pass" for gate in report_doc["gates"])
    assert report_doc["target"] == {"kind": "local", "namespace": None}
    assert report_doc["spec"]["name"] == "pingpong"
    assert report_doc["spec"]["digest"] == _spec().spec_digest
    assert report_doc["validation"]["status"] == "pass"
    assert report_doc["validation"]["digest"].startswith("sha256:")
    assert report_doc["approval"]["decision"] == "yes"
    assert report_doc["approval"]["approver"] == "Alice"
    assert report_doc["approval"]["factory_version"] == "0.1.0"
    for gate in report_doc["gates"]:
        assert not list(Draft202012Validator(gate_schema).iter_errors(gate))
        target_kind = gate["facts"].get("target_kind")
        if (
            gate["gate_id"] in REQUIRED_FACTS_BY_TARGET
            and target_kind in (REQUIRED_FACTS_BY_TARGET[gate["gate_id"]])
        ):
            assert set(REQUIRED_FACTS_BY_TARGET[gate["gate_id"]][target_kind]) <= set(gate["facts"])

    metrics_doc = json.loads((run_dir / "metrics.json").read_text(encoding="utf-8"))
    assert metrics_doc["status"] == "completed"
    assert metrics_doc["manual_edits"] == 0
    assert report_doc["metrics"]["summary"] == metrics_doc["harness_metrics"]
    assert report_doc["metrics"]["metrics_json"] == "metrics.json"
    assert report_doc["metrics"]["metrics_prom"] == "metrics.prom"
    report_md = (run_dir / "report.md").read_text(encoding="utf-8")
    assert "overall: **pass**" in report_md
    assert "[metrics.json](metrics.json)" in report_md
    assert "[metrics.prom](metrics.prom)" in report_md
    assert "0 manual edits" in report_md
    for stage_name in ("release_verify", "dod_report"):
        assert (
            metric_value(
                metrics_doc,
                "factory_harness_stage_runs_total",
                stage=stage_name,
                outcome="pass",
            )
            == 1.0
        )
        assert (
            metric_value(
                metrics_doc,
                "factory_harness_checkpoints_total",
                stage=stage_name,
            )
            >= 1.0
        )
        duration_samples = metrics_doc["harness_metrics"]["factory_harness_stage_duration_seconds"][
            "samples"
        ]
        assert any(
            sample["labels"].get("stage") == stage_name and sample["value"] == 1.0
            for sample in duration_samples
            if sample["name"].endswith("_count")
        )
        for family_name in catalog.applicable_families(stage_name):
            assert family_name in metrics_doc["harness_metrics"], family_name
            samples = metrics_doc["harness_metrics"][family_name]["samples"]
            assert samples, family_name
            if family_name in {
                "factory_harness_stage_runs_total",
                "factory_harness_stage_duration_seconds",
                "factory_harness_checkpoints_total",
            }:
                assert any(sample["labels"].get("stage") == stage_name for sample in samples), (
                    family_name
                )
    assert (
        metric_value(
            metrics_doc,
            "factory_harness_limit_hits_total",
            limit="wall_clock",
        )
        == 0.0
    )
    assert (
        metric_value(
            metrics_doc,
            "factory_harness_runs_total",
            mode="scripted",
            outcome="completed",
        )
        == 1.0
    )
    for forbidden_stage in ("release_verify", "dod_report"):
        assert not any(
            sample["labels"].get("stage") == forbidden_stage
            for sample in metrics_doc["harness_metrics"]["factory_harness_model_calls_total"][
                "samples"
            ]
        )
        assert not any(
            sample["labels"].get("stage") == forbidden_stage
            for sample in metrics_doc["harness_metrics"]["factory_harness_tool_calls_total"][
                "samples"
            ]
        )
        assert not any(
            sample["labels"].get("stage") == forbidden_stage
            for sample in metrics_doc["harness_metrics"]["factory_harness_context_tokens"][
                "samples"
            ]
        )


@pytest.mark.docker
def test_failed_release_still_writes_schema_valid_failed_report_and_metrics(
    kafka_bootstrap: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    run_dir, run_id = start_paused_run(monkeypatch, tmp_path, capsys, PINGPONG_DIR)
    approve(run_id, capsys)
    target_holder: list[StaticReleaseTarget] = []

    def factory(**kwargs: Any) -> StaticReleaseTarget:
        target = StaticReleaseTarget(kwargs["spec"], fail_at="build_image")
        target_holder.append(target)
        return target

    monkeypatch.setattr(resume_module, "make_release_target", factory)
    code, out, err = resume(
        run_id, capsys, kafka_bootstrap=kafka_bootstrap, monkeypatch=monkeypatch
    )
    assert code == 1
    assert "status: failed" in out
    assert "gate_failed" in err
    assert "report: report.json" in out
    row = run_row(run_dir, run_id)
    assert row["status"] == "failed"
    assert row["next_stage"] is None
    assert target_holder[0].call_order == ["build_image"]
    assert target_holder[0].cleanup_calls == [True]
    report_doc = json.loads((run_dir / "report.json").read_text(encoding="utf-8"))
    report_schema = json.loads(
        (REPO_ROOT / "contracts" / "report.schema.json").read_text(encoding="utf-8")
    )
    assert not list(Draft202012Validator(report_schema).iter_errors(report_doc))
    assert report_doc["overall"] == "fail"
    assert [gate["gate_id"] for gate in report_doc["gates"]] == list(REQUIRED_GATE_IDS)
    statuses = {gate["gate_id"]: gate["status"] for gate in report_doc["gates"]}
    assert statuses == {
        "G1": "pass",
        "G2": "pass",
        "G3": "pass",
        "G4": "pass",
        "G5": "pass",
        "G6": "fail",
        "G7": "not_run",
        "G8": "not_run",
        "G9": "not_run",
    }
    assert "overall: **fail**" in (run_dir / "report.md").read_text(encoding="utf-8")
    assert report_doc["metrics"]["summary"]
    metrics_doc = json.loads((run_dir / "metrics.json").read_text(encoding="utf-8"))
    assert metrics_doc["status"] == "failed"
    assert (
        metric_value(
            metrics_doc,
            "factory_harness_runs_total",
            mode="scripted",
            outcome="failed",
        )
        == 1.0
    )
    gate_rows = [
        gate for gate in report_doc["gates"] if gate["gate_id"] in {"G6", "G7", "G8", "G9"}
    ]
    for gate in gate_rows:
        path = run_dir / "evidence" / "attempt-0" / f"{gate['gate_id']}.json"
        assert path.is_file()
        stored = json.loads(path.read_text(encoding="utf-8"))
        assert stored["status"] == gate["status"]


@pytest.mark.docker
def test_redaction_boundary_applies_to_release_evidence_report_logs_traces_and_metrics(
    kafka_bootstrap: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    class _LeakyTarget(StaticReleaseTarget):
        def build_image(self) -> BuildImageResult:
            result = super().build_image()
            return result.model_copy(
                update={
                    "command": (
                        f"curl -H 'Authorization: Bearer {SECRET}' http://{PRIVATE_IP}/build"
                    )
                }
            )

        def observability_check(
            self, build: BuildImageResult, ready: ReadyResult, smoke: SmokeResult
        ) -> ObservabilityResult:
            result = super().observability_check(build, ready, smoke)
            facts = {
                **result.facts,
                "password": SECRET,
                "upstream": f"http://{PRIVATE_IP}:8080",
                "auth": f"Authorization: Bearer {SECRET}",
            }
            return result.model_copy(update={"facts": facts})

    run_dir, run_id = start_paused_run(monkeypatch, tmp_path, capsys, PINGPONG_DIR)
    approve(run_id, capsys)
    monkeypatch.setattr(
        resume_module,
        "make_release_target",
        lambda **kwargs: _LeakyTarget(kwargs["spec"]),
    )
    code, out, err = resume(
        run_id, capsys, kafka_bootstrap=kafka_bootstrap, monkeypatch=monkeypatch
    )
    assert code == 0, (out, err)
    assert SECRET not in out and SECRET not in err
    assert PRIVATE_IP not in out and PRIVATE_IP not in err
    assert SECRET not in (run_dir / "report.json").read_text(encoding="utf-8")
    assert PRIVATE_IP not in (run_dir / "report.json").read_text(encoding="utf-8")
    for path in sorted(run_dir.rglob("*")):
        if not path.is_file():
            continue
        data = path.read_bytes()
        assert SECRET.encode() not in data, path
        assert PRIVATE_IP.encode() not in data, path
    for relative in (
        "report.json",
        "report.md",
        "trace.jsonl",
        "metrics.json",
        "metrics.prom",
        "evidence/attempt-0/G6.json",
        "evidence/attempt-0/G9.json",
        "artifacts/release_verify/release_evidence.json",
    ):
        text = (run_dir / relative).read_text(encoding="utf-8")
        assert SECRET not in text, relative
        assert PRIVATE_IP not in text, relative
        assert "127.0.0.1" not in text, relative
        assert "localhost" not in text, relative


@pytest.mark.docker
def test_release_evidence_recorded_even_when_gates_fail_and_report_overall_fail_closed(
    kafka_bootstrap: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    run_dir, run_id = start_paused_run(monkeypatch, tmp_path, capsys, PINGPONG_DIR)
    approve(run_id, capsys)
    monkeypatch.setattr(
        resume_module,
        "make_release_target",
        lambda **kwargs: StaticReleaseTarget(kwargs["spec"], fail_at="deploy"),
    )
    code, out, err = resume(
        run_id, capsys, kafka_bootstrap=kafka_bootstrap, monkeypatch=monkeypatch
    )
    assert code == 1
    assert "status: failed" in out
    evidence = artifact_payload(run_dir, "release_verify", "release_evidence")
    assert evidence["status"] == "fail"
    assert evidence["build"]["ok"] is True
    assert evidence["deploy"]["ok"] is False
    assert evidence["ready"] is None
    assert evidence["smoke"] is None
    assert evidence["observability"] is None
    report_doc = json.loads((run_dir / "report.json").read_text(encoding="utf-8"))
    assert report_doc["overall"] == "fail"
    statuses = {gate["gate_id"]: gate["status"] for gate in report_doc["gates"]}
    assert statuses["G6"] == "pass"
    assert statuses["G7"] == "fail"
    assert statuses["G8"] == "not_run"
    assert statuses["G9"] == "not_run"
    conn = connect(run_dir)
    try:
        gate_rows = rows(conn, "SELECT gate_id, status FROM gate_evidence ORDER BY id")
    finally:
        conn.close()
    assert {item["gate_id"] for item in gate_rows} == set(REQUIRED_GATE_IDS)
    assert any(item["gate_id"] == "G7" and item["status"] == "fail" for item in gate_rows)
    for gate_id in ("G8", "G9"):
        assert any(item["gate_id"] == gate_id and item["status"] == "not_run" for item in gate_rows)


def test_assemble_gates_and_record_evidence_fill_missing_gates_fail_closed(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    run_dir, run_id = start_paused_run(monkeypatch, tmp_path, capsys, PINGPONG_DIR)
    spec = _spec()
    manifest = load_template_manifest()
    store = RunStore(run_dir / "state.sqlite3")
    try:
        gates = assemble_gates(
            store=store,
            run_dir=run_dir,
            run_id=run_id,
            spec=spec,
            manifest=manifest,
            release_evidence=None,
            redactor=Redactor(),
        )
        assert [gate.gate_id for gate in gates] == list(REQUIRED_GATE_IDS)
        assert report_overall(gates) == "fail"
        by_id = {gate.gate_id: gate for gate in gates}
        assert by_id["G1"].status == "pass"
        assert by_id["G2"].status == "fail"
        assert by_id["G3"].status == "not_run"
        assert by_id["G6"].status == "not_run"
        record_release_gate_evidence(
            store=store,
            run_dir=run_dir,
            run_id=run_id,
            gates=gates,
            redactor=Redactor(),
        )
        for gate_id in ("G1", "G2", "G6", "G7", "G8", "G9"):
            assert (run_dir / "evidence" / "attempt-0" / f"{gate_id}.json").is_file()
        stored = store.list_gate_evidence(run_id)
        assert {row["gate_id"] for row in stored} >= {"G1", "G2", "G6", "G7", "G8", "G9"}
    finally:
        store.close()


def test_config_target_defaults_local_and_rejects_unknown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from service_factory.config import load_config

    monkeypatch.setenv("FACTORY_CONFIG", str(REPO_ROOT / "config" / "factory.toml"))
    monkeypatch.delenv("FACTORY_TARGET", raising=False)
    assert load_config().target_kind == "local"
    monkeypatch.setenv("FACTORY_TARGET", "kubernetes")
    assert load_config().target_kind == "kubernetes"
    monkeypatch.setenv("FACTORY_TARGET", "misconfigured")
    with pytest.raises(ValueError, match="FACTORY_TARGET"):
        load_config()


@pytest.mark.docker
def test_resume_with_relative_runs_dir_normalizes_workspace_and_run_paths(
    kafka_bootstrap: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FACTORY_RUNS_DIR", "runs")
    monkeypatch.setenv("FACTORY_SCRIPTED_FIXTURES_DIR", str(REPO_ROOT / "fixtures" / "scripted"))
    monkeypatch.setenv("FACTORY_SCENARIO", "default")
    monkeypatch.setenv("FACTORY_MODEL_MODE", "scripted")
    assert main(["run", str(PINGPONG_DIR)]) == 0
    captured = capsys.readouterr()
    assert "status: paused_for_approval" in captured.out
    run_id = run_id_from_output(captured.out)
    assert main(["approve", run_id, "--by", "Alice", "--note", "ok"]) == 0
    capsys.readouterr()
    seen: dict[str, Any] = {}

    def factory(**kwargs: Any) -> StaticReleaseTarget:
        seen.update(kwargs)
        return StaticReleaseTarget(kwargs["spec"])

    monkeypatch.setattr(resume_module, "make_release_target", factory)
    monkeypatch.setenv("KAFKA_BOOTSTRAP_SERVERS", kafka_bootstrap)
    assert main(["run", "--resume", run_id]) == 0
    captured = capsys.readouterr()
    assert "status: completed" in captured.out
    assert seen["workspace"].is_absolute()
    assert seen["run_dir"].is_absolute()
    assert seen["run_dir"] == (tmp_path / "runs" / run_id).resolve()
    assert (seen["run_dir"] / "report.json").is_file()


@pytest.mark.parametrize("fault", ["write_report_files", "commit_step"])
@pytest.mark.docker
def test_report_finalization_failure_emits_single_failed_outcome_and_no_checkpoint(
    fault: str,
    kafka_bootstrap: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    run_dir, run_id = start_paused_run(monkeypatch, tmp_path, capsys, PINGPONG_DIR)
    approve(run_id, capsys)
    monkeypatch.setattr(
        resume_module,
        "make_release_target",
        lambda **kwargs: StaticReleaseTarget(kwargs["spec"]),
    )
    if fault == "write_report_files":

        def _fail_write(*_args: Any, **_kwargs: Any) -> Any:
            raise RuntimeError("disk full")

        monkeypatch.setattr(resume_module, "write_report_files", _fail_write)
    else:
        original_commit = RunStore.commit_step

        def _fail_commit(
            self: RunStore, run_id: str, stage: str, step: str, *args: Any, **kwargs: Any
        ) -> int:
            if stage == "dod_report" and step == "run_report":
                raise RuntimeError("sqlite failure")
            return original_commit(self, run_id, stage, step, *args, **kwargs)

        monkeypatch.setattr(RunStore, "commit_step", _fail_commit)

    code, out, err = resume(
        run_id, capsys, kafka_bootstrap=kafka_bootstrap, monkeypatch=monkeypatch
    )
    assert code == 1
    assert "status: failed" in out
    assert "error:" in err
    row = run_row(run_dir, run_id)
    assert row["status"] == "failed"
    assert row["next_stage"] is None
    assert row["error_code"] == "internal_error"
    metrics_doc = json.loads((run_dir / "metrics.json").read_text(encoding="utf-8"))
    assert metrics_doc["status"] == "failed"
    run_samples = metrics_doc["harness_metrics"]["factory_harness_runs_total"]["samples"]
    assert run_samples == [
        {
            "name": "factory_harness_runs_total",
            "labels": {"mode": "scripted", "outcome": "failed"},
            "value": 1.0,
        }
    ]
    duration_samples = metrics_doc["harness_metrics"]["factory_harness_run_duration_seconds"][
        "samples"
    ]
    assert [
        sample
        for sample in duration_samples
        if sample["name"] == "factory_harness_run_duration_seconds_count"
    ] == [
        {
            "name": "factory_harness_run_duration_seconds_count",
            "labels": {"mode": "scripted"},
            "value": 1.0,
        }
    ]
    stage_runs = metrics_doc["harness_metrics"]["factory_harness_stage_runs_total"]["samples"]
    dod_runs = [sample for sample in stage_runs if sample["labels"].get("stage") == "dod_report"]
    assert dod_runs == [
        {
            "name": "factory_harness_stage_runs_total",
            "labels": {"outcome": "error", "stage": "dod_report"},
            "value": 1.0,
        }
    ]
    assert (
        metric_value(
            metrics_doc,
            "factory_harness_checkpoints_total",
            stage="dod_report",
        )
        == 0.0
    )
    conn = connect(run_dir)
    try:
        artifact_types = rows(conn, "SELECT artifact_type FROM artifacts")
    finally:
        conn.close()
    assert "run_report" not in {item["artifact_type"] for item in artifact_types}


@pytest.mark.parametrize(
    ("fail_at", "expected_order", "expected_statuses"),
    [
        (
            "build_image",
            ["build_image"],
            {"G6": "fail", "G7": "not_run", "G8": "not_run", "G9": "not_run"},
        ),
        (
            "deploy",
            ["build_image", "deploy"],
            {"G6": "pass", "G7": "fail", "G8": "not_run", "G9": "not_run"},
        ),
        (
            "wait_ready",
            ["build_image", "deploy", "wait_ready"],
            {"G6": "pass", "G7": "fail", "G8": "not_run", "G9": "not_run"},
        ),
        (
            "smoke",
            ["build_image", "deploy", "wait_ready", "smoke"],
            {"G6": "pass", "G7": "pass", "G8": "fail", "G9": "not_run"},
        ),
        (
            "observability",
            ["build_image", "deploy", "wait_ready", "smoke", "observability_check"],
            {"G6": "pass", "G7": "pass", "G8": "pass", "G9": "fail"},
        ),
    ],
)
def test_release_stage_failure_matrix_skips_later_steps(
    fail_at: str,
    expected_order: list[str],
    expected_statuses: dict[str, str],
    tmp_path: Path,
) -> None:
    spec = _spec()
    target = StaticReleaseTarget(spec, fail_at=fail_at)
    result = run_release_stage(
        workspace=tmp_path,
        run_dir=tmp_path,
        run_id="run-1",
        spec=spec,
        target=target,
        redactor=Redactor(),
    )
    assert result.evidence.status == "fail"
    assert target.call_order == expected_order
    statuses = {gate.gate_id: gate.status for gate in result.gates}
    assert statuses == expected_statuses


def test_release_stage_wraps_target_exceptions_with_target_kind_and_error_facts(
    tmp_path: Path,
) -> None:
    spec = _spec()

    class _RaisingTarget(StaticReleaseTarget):
        def __init__(self, fail_at: str) -> None:
            super().__init__(spec)
            self._raise_at = fail_at

        def build_image(self) -> BuildImageResult:
            if self._raise_at == "build_image":
                raise RuntimeError("boom-build")
            return super().build_image()

        def deploy(self, build: BuildImageResult) -> DeployResult:
            if self._raise_at == "deploy":
                raise RuntimeError("boom-deploy")
            return super().deploy(build)

        def wait_ready(self, build: BuildImageResult, deploy: DeployResult) -> ReadyResult:
            if self._raise_at == "wait_ready":
                raise RuntimeError("boom-ready")
            return super().wait_ready(build, deploy)

        def smoke(self, build: BuildImageResult, ready: ReadyResult) -> SmokeResult:
            if self._raise_at == "smoke":
                raise RuntimeError("boom-smoke")
            return super().smoke(build, ready)

        def observability_check(
            self, build: BuildImageResult, ready: ReadyResult, smoke: SmokeResult
        ) -> ObservabilityResult:
            if self._raise_at == "observability_check":
                raise RuntimeError("boom-obs")
            return super().observability_check(build, ready, smoke)

    for fail_at in ("build_image", "deploy", "wait_ready", "smoke", "observability_check"):
        target = _RaisingTarget(fail_at)
        result = run_release_stage(
            workspace=tmp_path,
            run_dir=tmp_path,
            run_id="run-1",
            spec=spec,
            target=target,
            redactor=Redactor(),
        )
        assert result.evidence.status == "fail"
        assert result.evidence.target_kind == "local"
        assert result.evidence.build.ok is (fail_at != "build_image")
        facts_text = json.dumps([gate.facts for gate in result.gates])
        if fail_at == "build_image":
            assert "build_image failed: RuntimeError" in facts_text
        elif fail_at == "deploy":
            assert "deploy failed: RuntimeError" in facts_text
            assert any(gate.gate_id == "G7" and gate.status == "fail" for gate in result.gates)
        elif fail_at == "wait_ready":
            assert "wait_ready failed: RuntimeError" in facts_text
        elif fail_at == "smoke":
            assert "smoke failed: RuntimeError" in facts_text
        else:
            assert "observability_check failed: RuntimeError" in facts_text


def test_kubernetes_target_selection_raises_named_unavailable_error(tmp_path: Path) -> None:
    spec = _spec()
    with pytest.raises(ReleaseTargetUnavailable) as exc:
        make_release_target(
            config=FactoryConfig(target_kind="kubernetes"),
            workspace=tmp_path,
            run_dir=tmp_path,
            run_id="run-1",
            spec=spec,
            limits=LimitTracker(RunLimits()),
            redactor=Redactor(),
        )
    assert exc.value.error_code == "target_unavailable"


def test_local_target_dashboard_selectors_reject_wrong_labels_and_redact_endpoints(
    tmp_path: Path,
) -> None:
    samples = [
        {
            "name": "http_requests_total",
            "labels": {
                "service": "pingpong",
                "route": "/ping",
                "method": "POST",
                "status": "202",
            },
            "value": 2.0,
        }
    ]
    expressions = ['sum(rate(http_requests_total{service="pingpong",route="/ping"}[5m]))']
    selectors = _dashboard_selectors(expressions)
    assert selectors == [("http_requests_total", {"service": "pingpong", "route": "/ping"})]
    assert _selector_matches(samples, "http_requests_total", {"service": "pingpong"})
    assert not _selector_matches(samples, "http_requests_total", {"service": "wrong"})
    assert not _selector_matches(samples, "http_requests_total", {"route": "/wrong"})

    spec = _spec()
    target = LocalTarget(
        workspace=tmp_path / "workspace",
        run_dir=tmp_path / "run",
        run_id="run-1",
        spec=spec,
        limits=LimitTracker(RunLimits()),
        redactor=Redactor(secret_values=[SECRET]),
    )
    redacted = target._redact(
        f"broker 127.0.0.1:{target.kafka_port} kafka:19092 "
        f"Authorization: Bearer {SECRET} at 10.20.30.40"
    )
    assert "127.0.0.1" not in redacted
    assert "kafka:19092" not in redacted
    assert SECRET not in redacted
    assert PRIVATE_IP not in redacted
    required = target._required_series_spec()
    ping = next(
        item
        for item in required
        if item["name"] == "http_requests_total" and item["labels"]["route"] == "/ping"
    )
    assert ping["minimum"] == 1.0
    pong = next(item for item in required if item["labels"].get("event") == "pong")
    assert pong["minimum"] == 1.0

    extra_operation = ApiOperation(
        method="GET",
        path="/unused",
        operation_id="unused",
        responses=[],
    )
    extra_spec = spec.model_copy(update={"api": [*spec.api, extra_operation]})
    extra_target = LocalTarget(
        workspace=tmp_path / "workspace",
        run_dir=tmp_path / "run-extra",
        run_id="run-2",
        spec=extra_spec,
        limits=LimitTracker(RunLimits()),
        redactor=Redactor(),
    )
    extra_required = extra_target._required_series_spec()
    unused = next(
        item
        for item in extra_required
        if item["name"] == "http_requests_total" and item["labels"]["route"] == "/unused"
    )
    assert unused["minimum"] == 0.0


def test_local_target_kafka_smoke_propagates_limit_exceeded(tmp_path: Path) -> None:
    spec = _spec()
    target = LocalTarget(
        workspace=tmp_path / "workspace",
        run_dir=tmp_path / "run",
        run_id="run-1",
        spec=spec,
        limits=LimitTracker(RunLimits(max_wall_clock_s=0)),
        redactor=Redactor(),
    )
    check = next(item for item in spec.dod if isinstance(item, KafkaEventCheck))
    with pytest.raises(LimitExceeded):
        target._kafka_check(check, run_marker=f"sf-{target.run_id}", captures={})


def test_local_target_resolves_relative_workspace_and_run_dir(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    target = LocalTarget(
        workspace=Path("relative/workspace"),
        run_dir=Path("relative/run"),
        run_id="run-1",
        spec=_spec(),
        limits=LimitTracker(RunLimits()),
        redactor=Redactor(),
    )
    assert target.workspace.is_absolute()
    assert target.run_dir.is_absolute()
    assert target.workspace == (tmp_path / "relative" / "workspace").resolve()
    assert target.run_dir == (tmp_path / "relative" / "run").resolve()
