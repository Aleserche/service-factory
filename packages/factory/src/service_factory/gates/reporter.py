"""Machine-verifiable G1-G9 gate evidence, manual-edit measurement and RunReport writing."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, Literal

from factory_harness.digests import sha256_bytes
from factory_harness.redaction import Redactor
from factory_harness.state.envelope import utc_now
from factory_harness.state.store import RunStore
from factory_harness.tools.policy import FileDigest

from service_factory.approvals import compute_run_digests
from service_factory.gates.evidence import GateEvidence, write_gate_evidence_file
from service_factory.gates.report_models import (
    GATE_NAMES,
    REQUIRED_FACTS_BY_GATE,
    REQUIRED_FACTS_BY_TARGET,
    REQUIRED_GATE_IDS,
    ManualEditEntry,
    ManualEdits,
    ReportApproval,
    ReportMetrics,
    ReportSpec,
    ReportTarget,
    ReportValidation,
    RunReport,
)
from service_factory.golden_path.manifest import GoldenPathManifest
from service_factory.planner.coverage import PlanCoverageError, validate_plan_coverage
from service_factory.planner.models import DoDPreview, Plan, PlannerOutput
from service_factory.release.evidence import ReleaseEvidence
from service_factory.spec.models import NormalizedSpec, ValidationVerdict

_SHA256_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
_VOLATILE_DIRS = frozenset(
    {
        ".venv",
        "__pycache__",
        ".pytest_cache",
        ".ruff_cache",
        ".mypy_cache",
        "dist",
        "build",
        "htmlcov",
        ".factory",
    }
)
_VOLATILE_FILES = frozenset(
    {
        ".coverage",
        "coverage.xml",
        "report.json",
        "report.md",
    }
)


def _artifact_row(
    store: RunStore,
    run_id: str,
    stage: str,
    artifact_type: str,
) -> dict[str, Any] | None:
    for row in store.list_artifacts(run_id):
        if row.get("stage") == stage and row.get("artifact_type") == artifact_type:
            return row
    return None


def _load_committed_payload(
    store: RunStore,
    run_dir: Path,
    run_id: str,
    stage: str,
    artifact_type: str,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None, str | None]:
    row = _artifact_row(store, run_id, stage, artifact_type)
    if row is None:
        return None, None, f"missing committed {stage}/{artifact_type} artifact"
    path = Path(str(row["path"]))
    if not path.is_absolute():
        path = run_dir / path
    try:
        raw = path.read_bytes()
    except OSError:
        return None, row, f"missing artifact file for {stage}/{artifact_type}"
    if sha256_bytes(raw) != row.get("sha256"):
        return None, row, f"artifact digest mismatch for {stage}/{artifact_type}"
    try:
        document = json.loads(raw.decode("utf-8"))
    except UnicodeDecodeError, json.JSONDecodeError:
        return None, row, f"artifact {stage}/{artifact_type} is not valid JSON"
    if not isinstance(document, dict) or not isinstance(document.get("payload"), dict):
        return None, row, f"artifact {stage}/{artifact_type} has no object payload"
    return document["payload"], row, None


def _row_file_digest(run_dir: Path, row: dict[str, Any] | None) -> FileDigest | None:
    if row is None:
        return None
    path = Path(str(row["path"]))
    if not path.is_absolute():
        path = run_dir / path
    if not path.is_file():
        return None
    return FileDigest(path=str(row["path"]), sha256=str(row["sha256"]))


def _artifact_digests(
    run_dir: Path,
    rows: list[dict[str, Any] | None],
) -> list[FileDigest]:
    digests: list[FileDigest] = []
    for row in rows:
        digest = _row_file_digest(run_dir, row)
        if digest is not None and digest not in digests:
            digests.append(digest)
    return digests


def build_g1_evidence(
    *,
    store: RunStore,
    run_dir: Path,
    run_id: str,
    spec: NormalizedSpec,
    redactor: Redactor,
) -> GateEvidence:
    """Builds G1 spec_validated evidence from committed verdict and spec artifacts."""

    started_at = utc_now()
    verdict_payload, verdict_row, verdict_error = _load_committed_payload(
        store, run_dir, run_id, "spec_gate", "validation_verdict"
    )
    _spec_payload, spec_row, spec_error = _load_committed_payload(
        store, run_dir, run_id, "spec_gate", "normalized_spec"
    )
    errors: list[str] = []
    if verdict_error:
        errors.append(verdict_error)
    if spec_error:
        errors.append(spec_error)
    verdict_status = "missing"
    error_count = 0
    spec_digest = ""
    matches = False
    if verdict_payload is not None:
        try:
            verdict = ValidationVerdict.model_validate(verdict_payload)
        except Exception as exc:
            errors.append(f"validation verdict schema invalid: {type(exc).__name__}")
            verdict_status = "invalid"
        else:
            verdict_status = verdict.status
            error_count = len(verdict.errors)
            spec_digest = verdict.spec_digest
            matches = bool(
                verdict.status == "pass"
                and error_count == 0
                and verdict.spec_digest == spec.spec_digest
            )
            if verdict.status != "pass":
                errors.append("validation verdict is not pass")
            if error_count:
                errors.append(f"validation verdict has {error_count} errors")
            if verdict.spec_digest != spec.spec_digest:
                errors.append("validation verdict spec_digest does not match normalized spec")
    if not spec_digest:
        spec_digest = spec.spec_digest
    passed = not errors and matches and verdict_status == "pass" and error_count == 0
    facts: dict[str, Any] = {
        "verdict_status": verdict_status,
        "error_count": error_count,
        "spec_digest": spec_digest,
        "matches_spec_digest": matches,
    }
    if errors:
        facts["errors"] = errors
    return GateEvidence(
        gate_id="G1",
        name=GATE_NAMES["G1"],
        status="pass" if passed else "fail",
        required=True,
        started_at=started_at,
        finished_at=utc_now(),
        command="deterministic:g1_spec_validated",
        exit_code=0 if passed else 1,
        facts=redactor.redact_value(facts),
        artifacts=_artifact_digests(run_dir, [verdict_row, spec_row]),
    )


def build_g2_evidence(
    *,
    store: RunStore,
    run_dir: Path,
    run_id: str,
    spec: NormalizedSpec,
    manifest: GoldenPathManifest,
    redactor: Redactor,
) -> GateEvidence:
    """Builds G2 plan_approved evidence from plan/DoD artifacts and approval digests."""

    started_at = utc_now()
    plan_payload, plan_row, plan_error = _load_committed_payload(
        store, run_dir, run_id, "planner", "plan"
    )
    dod_payload, dod_row, dod_error = _load_committed_payload(
        store, run_dir, run_id, "planner", "dod_preview"
    )
    approval_payload, approval_row, approval_error = _load_committed_payload(
        store, run_dir, run_id, "human_gate", "approval_record"
    )
    _spec_payload, spec_row, spec_error = _load_committed_payload(
        store, run_dir, run_id, "spec_gate", "normalized_spec"
    )
    errors: list[str] = []
    for item in (plan_error, dod_error, approval_error, spec_error):
        if item:
            errors.append(item)

    plan: Plan | None = None
    dod_preview: DoDPreview | None = None
    if plan_payload is not None:
        try:
            plan = Plan.model_validate(plan_payload)
        except Exception as exc:
            errors.append(f"plan schema invalid: {type(exc).__name__}")
    plan_valid = plan is not None
    if dod_payload is not None:
        try:
            dod_preview = DoDPreview.model_validate(dod_payload)
        except Exception as exc:
            errors.append(f"DoD preview schema invalid: {type(exc).__name__}")
    dod_preview_valid = dod_preview is not None
    coverage_valid = False
    if plan is not None and dod_preview is not None:
        try:
            validate_plan_coverage(
                spec,
                PlannerOutput(plan=plan, dod_preview=dod_preview),
            )
        except PlanCoverageError as exc:
            errors.extend(exc.differences)
        except Exception as exc:
            errors.append(f"plan coverage validation failed: {type(exc).__name__}")
        else:
            coverage_valid = True

    computed = None
    try:
        computed = compute_run_digests(store, run_dir, run_id, manifest=manifest)
    except Exception as exc:
        errors.append(f"approval digest computation failed: {exc}")

    latest = store.latest_approval(run_id)
    approval_decision = str(latest.get("decision")) if latest is not None else None
    if approval_decision != "yes":
        errors.append("no recorded yes approval")
    digests_match = False
    factory_version_match = False
    spec_digest = ""
    plan_digest = ""
    dod_digest = ""
    template_manifest_digest = ""
    factory_version = ""
    if computed is not None:
        spec_digest = computed.spec_digest
        plan_digest = computed.plan_digest
        dod_digest = computed.dod_digest
        template_manifest_digest = computed.template_manifest_digest
        factory_version = computed.factory_version
        digest_fields = {
            "spec_digest": computed.spec_digest,
            "plan_digest": computed.plan_digest,
            "dod_digest": computed.dod_digest,
            "template_manifest_digest": computed.template_manifest_digest,
        }
        digests_match = latest is not None and all(
            latest.get(field) == value for field, value in digest_fields.items()
        )
        factory_version_match = (
            latest is not None and latest.get("factory_version") == computed.factory_version
        )
        if not digests_match:
            errors.append("approval digests do not match committed artifacts")
        if not factory_version_match:
            errors.append("approval factory_version does not match")
    if approval_payload is not None and latest is not None:
        artifact_fields = {
            "decision": latest.get("decision"),
            "approver": latest.get("approver"),
            "decided_at": latest.get("decided_at"),
            "spec_digest": latest.get("spec_digest"),
            "plan_digest": latest.get("plan_digest"),
            "dod_digest": latest.get("dod_digest"),
            "template_manifest_digest": latest.get("template_manifest_digest"),
            "factory_version": latest.get("factory_version"),
        }
        if approval_payload.get("run_id") != run_id or any(
            approval_payload.get(field) != value for field, value in artifact_fields.items()
        ):
            errors.append("approval artifact does not match recorded approval row")
            digests_match = False
    elif approval_payload is None and latest is None:
        errors.append("no approval artifact or recorded approval")
        digests_match = False

    passed = bool(
        not errors
        and plan_valid
        and dod_preview_valid
        and coverage_valid
        and digests_match
        and factory_version_match
        and approval_decision == "yes"
    )
    facts: dict[str, Any] = {
        "plan_valid": plan_valid,
        "dod_preview_valid": dod_preview_valid,
        "coverage_valid": coverage_valid,
        "approval_decision": approval_decision,
        "spec_digest": spec_digest,
        "plan_digest": plan_digest,
        "dod_digest": dod_digest,
        "template_manifest_digest": template_manifest_digest,
        "digests_match": digests_match,
        "factory_version": factory_version,
        "factory_version_match": factory_version_match,
    }
    if errors:
        facts["errors"] = errors
    return GateEvidence(
        gate_id="G2",
        name=GATE_NAMES["G2"],
        status="pass" if passed else "fail",
        required=True,
        started_at=started_at,
        finished_at=utc_now(),
        command="deterministic:g2_plan_approved",
        exit_code=0 if passed else 1,
        facts=redactor.redact_value(facts),
        artifacts=_artifact_digests(run_dir, [plan_row, dod_row, approval_row, spec_row]),
    )


def build_g6_evidence(evidence: ReleaseEvidence, redactor: Redactor) -> GateEvidence:
    """Builds G6 container_build evidence from the release target build result."""

    started_at = utc_now()
    build = evidence.build
    digest = build.image_digest
    digest_valid = isinstance(digest, str) and bool(_SHA256_RE.fullmatch(digest))
    passed = bool(build.ok and digest_valid)
    facts: dict[str, Any] = {
        "build_ok": bool(build.ok),
        "image_digest": digest,
        "image_tag": build.image_tag,
        "command": build.command,
    }
    if not digest_valid:
        facts["errors"] = ["image digest missing or invalid"]
    return GateEvidence(
        gate_id="G6",
        name=GATE_NAMES["G6"],
        status="pass" if passed else "fail",
        required=True,
        started_at=started_at,
        finished_at=utc_now(),
        command=build.command or "release:build_image",
        exit_code=build.exit_code,
        facts=redactor.redact_value({**build.facts, **facts}),
        artifacts=list(build.artifacts),
    )


def build_g7_evidence(evidence: ReleaseEvidence, redactor: Redactor) -> GateEvidence:
    """Builds G7 deploy_ready evidence for local compose or Kubernetes target facts."""

    started_at = utc_now()
    deploy = evidence.deploy
    ready = evidence.ready
    if deploy is None:
        facts: dict[str, Any] = {
            "target_kind": evidence.target_kind,
            "healthy": False,
            "deploy_ok": False,
            "ready_ok": False,
            "reason": "not_run",
        }
        return GateEvidence(
            gate_id="G7",
            name=GATE_NAMES["G7"],
            status="not_run",
            required=True,
            started_at=started_at,
            finished_at=utc_now(),
            command="",
            exit_code=None,
            facts=redactor.redact_value(facts),
            artifacts=[],
        )
    if not deploy.ok or ready is None or not ready.ok:
        underlying_error = deploy.facts.get("error")
        if not underlying_error and ready is not None:
            underlying_error = ready.facts.get("error")
        failed_facts: dict[str, Any] = {
            "target_kind": deploy.target_kind,
            "healthy": False,
            "deploy_ok": bool(deploy.ok),
            "ready_ok": bool(ready is not None and ready.ok),
            "error": underlying_error or "deploy or readiness failed",
        }
        artifacts = list(deploy.artifacts)
        if ready is not None:
            artifacts.extend(item for item in ready.artifacts if item not in artifacts)
        return GateEvidence(
            gate_id="G7",
            name=GATE_NAMES["G7"],
            status="fail",
            required=True,
            started_at=started_at,
            finished_at=utc_now(),
            command=deploy.command
            or (ready.command if ready is not None else "release:wait_ready"),
            exit_code=(
                ready.exit_code
                if ready is not None and ready.exit_code is not None
                else deploy.exit_code
            ),
            facts=redactor.redact_value(
                {
                    **deploy.facts,
                    **(ready.facts if ready is not None else {}),
                    **failed_facts,
                }
            ),
            artifacts=artifacts,
        )

    target_kind = deploy.target_kind
    deploy_facts = dict(deploy.facts)
    ready_facts = dict(ready.facts)
    if target_kind == "kubernetes":
        release_commit = ready_facts.get("release_commit", deploy_facts.get("release_commit"))
        sync_revision = ready_facts.get("sync_revision")
        running_digest = ready_facts.get("running_image_digest")
        ready_replicas = ready_facts.get("ready_replicas")
        if isinstance(ready_replicas, bool) or not isinstance(ready_replicas, int):
            ready_replicas = 0
        sync_match = bool(
            isinstance(sync_revision, str)
            and sync_revision
            and isinstance(release_commit, str)
            and release_commit
            and sync_revision == release_commit
        )
        image_match = bool(
            isinstance(running_digest, str)
            and running_digest
            and isinstance(evidence.build.image_digest, str)
            and running_digest == evidence.build.image_digest
        )
        healthy = bool(
            deploy.ok and ready.ok and sync_match and image_match and ready_replicas >= 1
        )
        facts = {
            "target_kind": "kubernetes",
            "healthy": healthy,
            "deploy_ok": bool(deploy.ok),
            "ready_ok": bool(ready.ok),
            "sync_revision": sync_revision,
            "release_commit": release_commit,
            "sync_revision_match": sync_match,
            "image_digest": running_digest,
            "g6_image_digest": evidence.build.image_digest,
            "image_digest_match": image_match,
            "ready_replicas": ready_replicas,
        }
    else:
        healthy = bool(deploy.ok and ready.ok and ready_facts.get("healthy") is True)
        facts = {
            "target_kind": "local",
            "healthy": healthy,
            "deploy_ok": bool(deploy.ok),
            "ready_ok": bool(ready.ok),
        }
        if isinstance(ready_facts.get("containers"), list):
            facts["containers"] = ready_facts["containers"]
    artifacts: list[FileDigest] = []
    for digest in [*deploy.artifacts, *ready.artifacts]:
        if digest not in artifacts:
            artifacts.append(digest)
    command = "; ".join(item for item in (deploy.command, ready.command) if item)
    exit_code = ready.exit_code if ready.exit_code is not None else deploy.exit_code
    return GateEvidence(
        gate_id="G7",
        name=GATE_NAMES["G7"],
        status="pass" if healthy else "fail",
        required=True,
        started_at=started_at,
        finished_at=utc_now(),
        command=command or "release:wait_ready",
        exit_code=exit_code,
        facts=redactor.redact_value({**deploy.facts, **ready.facts, **facts}),
        artifacts=artifacts,
    )


def build_g8_evidence(
    evidence: ReleaseEvidence,
    *,
    spec: NormalizedSpec,
    redactor: Redactor,
) -> GateEvidence:
    """Builds G8 smoke_e2e evidence requiring every spec DoD smoke check to pass."""

    started_at = utc_now()
    smoke = evidence.smoke
    expected = {check.id: check.type for check in spec.dod}
    http_expected = sum(1 for item in spec.dod if item.type == "http_smoke")
    kafka_expected = sum(1 for item in spec.dod if item.type == "kafka_event")
    if smoke is None:
        facts: dict[str, Any] = {
            "target_kind": evidence.target_kind,
            "run_marker": "",
            "http_smoke_checks": http_expected,
            "kafka_event_checks": kafka_expected,
            "passed_checks": 0,
            "all_passed": False,
            "checks": [],
            "reason": "not_run",
        }
        return GateEvidence(
            gate_id="G8",
            name=GATE_NAMES["G8"],
            status="not_run",
            required=True,
            started_at=started_at,
            finished_at=utc_now(),
            command="",
            exit_code=None,
            facts=redactor.redact_value(facts),
            artifacts=[],
        )

    observed = {check.check_id: check for check in smoke.checks}
    coverage_ok = set(observed) == set(expected) and all(
        observed[check_id].check_type == check_type for check_id, check_type in expected.items()
    )
    checks_passed = (
        coverage_ok and bool(smoke.checks) and all(check.passed for check in smoke.checks)
    )
    all_passed = bool(smoke.ok and checks_passed and smoke.run_marker)
    facts = {
        "target_kind": evidence.target_kind,
        "run_marker": smoke.run_marker,
        "http_smoke_checks": http_expected,
        "kafka_event_checks": kafka_expected,
        "passed_checks": sum(1 for check in smoke.checks if check.passed),
        "all_passed": all_passed,
        "checks": [check.model_dump(mode="json") for check in smoke.checks],
    }
    if not coverage_ok:
        facts["errors"] = ["smoke checks do not cover every spec DoD check"]
    return GateEvidence(
        gate_id="G8",
        name=GATE_NAMES["G8"],
        status="pass" if all_passed else "fail",
        required=True,
        started_at=started_at,
        finished_at=utc_now(),
        command=smoke.command or "release:smoke",
        exit_code=smoke.exit_code,
        facts=redactor.redact_value({**smoke.facts, **facts}),
        artifacts=list(smoke.artifacts),
    )


def build_g9_evidence(
    evidence: ReleaseEvidence,
    *,
    spec: NormalizedSpec,
    redactor: Redactor,
) -> GateEvidence:
    """Builds G9 observability evidence for local dashboard or Kubernetes ConfigMap facts."""

    started_at = utc_now()
    obs = evidence.observability
    if obs is None:
        facts: dict[str, Any] = {
            "target_kind": evidence.target_kind,
            "required_series_present": False,
            "dashboard_valid": False,
            "dashboard_configmap_applied": False,
            "dashboard_queries": [],
            "reason": "not_run",
        }
        return GateEvidence(
            gate_id="G9",
            name=GATE_NAMES["G9"],
            status="not_run",
            required=True,
            started_at=started_at,
            finished_at=utc_now(),
            command="",
            exit_code=None,
            facts=redactor.redact_value(facts),
            artifacts=[],
        )

    obs_facts = dict(obs.facts)
    target_kind = str(obs_facts.get("target_kind") or evidence.target_kind)
    series_present = obs_facts.get("required_series_present") is True
    dashboard_queries = obs_facts.get("dashboard_queries")
    if not isinstance(dashboard_queries, list):
        dashboard_queries = []
    missing_series = obs_facts.get("missing_series")
    if not isinstance(missing_series, list):
        missing_series = []
    dashboard_missing = obs_facts.get("dashboard_missing_series")
    if not isinstance(dashboard_missing, list):
        dashboard_missing = []
    expected_namespace = f"{spec.service_name}-test"
    expected_configmap = f"{spec.service_name}-dashboard"
    if target_kind == "kubernetes":
        configmap_applied = obs_facts.get("dashboard_configmap_applied") is True
        namespace = obs_facts.get("namespace")
        configmap_name = obs_facts.get("dashboard_configmap_name")
        configmap_valid = bool(
            configmap_applied
            and namespace == expected_namespace
            and configmap_name == expected_configmap
        )
        dashboard_valid = configmap_valid
        passed = bool(obs.ok and series_present and not missing_series and configmap_valid)
        facts = {
            **obs_facts,
            "target_kind": "kubernetes",
            "required_series_present": series_present,
            "missing_series": missing_series,
            "dashboard_valid": dashboard_valid,
            "dashboard_configmap_applied": configmap_applied,
            "dashboard_configmap_name": configmap_name,
            "namespace": namespace,
            "dashboard_queries": dashboard_queries,
        }
    else:
        dashboard_valid = obs_facts.get("dashboard_valid") is True
        passed = bool(
            obs.ok
            and series_present
            and not missing_series
            and dashboard_valid
            and bool(dashboard_queries)
            and not dashboard_missing
        )
        facts = {
            **obs_facts,
            "target_kind": "local",
            "required_series_present": series_present,
            "missing_series": missing_series,
            "dashboard_valid": dashboard_valid,
            "dashboard_queries": dashboard_queries,
            "dashboard_missing_series": dashboard_missing,
        }
    return GateEvidence(
        gate_id="G9",
        name=GATE_NAMES["G9"],
        status="pass" if passed else "fail",
        required=True,
        started_at=started_at,
        finished_at=utc_now(),
        command=obs.command or "release:observability_check",
        exit_code=obs.exit_code,
        facts=redactor.redact_value(facts),
        artifacts=list(obs.artifacts),
    )


def build_release_gates(
    evidence: ReleaseEvidence,
    *,
    spec: NormalizedSpec,
    redactor: Redactor,
) -> list[GateEvidence]:
    """Builds G6-G9 gates in order from ReleaseEvidence."""

    gates = [build_g6_evidence(evidence, redactor)]
    if evidence.build.ok and _SHA256_RE.fullmatch(evidence.build.image_digest or ""):
        gates.append(build_g7_evidence(evidence, redactor))
        if evidence.ready is not None and evidence.ready.ok and gates[-1].status == "pass":
            gates.append(build_g8_evidence(evidence, spec=spec, redactor=redactor))
            if gates[-1].status == "pass":
                gates.append(build_g9_evidence(evidence, spec=spec, redactor=redactor))
            else:
                gates.extend(_not_run_release_gates(("G9",), evidence.target_kind, redactor))
        else:
            gates.extend(_not_run_release_gates(("G8", "G9"), evidence.target_kind, redactor))
    else:
        gates.extend(_not_run_release_gates(("G7", "G8", "G9"), evidence.target_kind, redactor))
    return gates


def _not_run_release_gates(
    gate_ids: tuple[str, ...],
    target_kind: str,
    redactor: Redactor,
) -> list[GateEvidence]:
    now = utc_now()
    return [
        GateEvidence(
            gate_id=gate_id,
            name=GATE_NAMES[gate_id],
            status="not_run",
            required=True,
            started_at=now,
            finished_at=now,
            command="",
            exit_code=None,
            facts=redactor.redact_value(
                {
                    "target_kind": target_kind,
                    "reason": "not_run",
                    "healthy": False,
                    "required_series_present": False,
                    "dashboard_valid": False,
                    "dashboard_configmap_applied": False,
                    "all_passed": False,
                    "checks": [],
                }
            ),
            artifacts=[],
        )
        for gate_id in gate_ids
    ]


def _verification_gates(
    *,
    store: RunStore,
    run_dir: Path,
    run_id: str,
    redactor: Redactor,
) -> list[GateEvidence]:
    payload, _row, error = _load_committed_payload(
        store, run_dir, run_id, "verifier_repair", "verification_report"
    )
    gates_by_id: dict[str, GateEvidence] = {}
    if payload is not None and error is None:
        raw_gates = payload.get("gates")
        if isinstance(raw_gates, list):
            for item in raw_gates:
                try:
                    gate = GateEvidence.model_validate(item)
                except Exception:
                    continue
                if gate.gate_id in {"G3", "G4", "G5"}:
                    gates_by_id[gate.gate_id] = gate
    now = utc_now()
    result: list[GateEvidence] = []
    for gate_id in ("G3", "G4", "G5"):
        found = gates_by_id.get(gate_id)
        if found is not None:
            result.append(found)
        else:
            result.append(
                GateEvidence(
                    gate_id=gate_id,
                    name=GATE_NAMES[gate_id],
                    status="not_run",
                    required=True,
                    started_at=now,
                    finished_at=now,
                    command="",
                    exit_code=None,
                    facts=redactor.redact_value({"reason": error or "verification gate missing"}),
                    artifacts=[],
                )
            )
    return result


def assemble_gates(
    *,
    store: RunStore,
    run_dir: Path,
    run_id: str,
    spec: NormalizedSpec,
    manifest: GoldenPathManifest,
    release_evidence: ReleaseEvidence | None,
    release_gates: list[GateEvidence] | None = None,
    redactor: Redactor,
) -> list[GateEvidence]:
    """Assembles exactly G1-G9, fail-closed for missing or failed required gates."""

    by_id: dict[str, GateEvidence] = {}
    by_id["G1"] = build_g1_evidence(
        store=store, run_dir=run_dir, run_id=run_id, spec=spec, redactor=redactor
    )
    by_id["G2"] = build_g2_evidence(
        store=store,
        run_dir=run_dir,
        run_id=run_id,
        spec=spec,
        manifest=manifest,
        redactor=redactor,
    )
    for gate in _verification_gates(store=store, run_dir=run_dir, run_id=run_id, redactor=redactor):
        by_id[gate.gate_id] = gate
    if release_gates is not None:
        for gate in release_gates:
            by_id[gate.gate_id] = gate
    elif release_evidence is not None:
        for gate in build_release_gates(release_evidence, spec=spec, redactor=redactor):
            by_id[gate.gate_id] = gate
    now = utc_now()
    gates: list[GateEvidence] = []
    for gate_id in REQUIRED_GATE_IDS:
        gate = by_id.get(gate_id)
        if gate is None:
            gate = GateEvidence(
                gate_id=gate_id,
                name=GATE_NAMES[gate_id],
                status="not_run",
                required=True,
                started_at=now,
                finished_at=now,
                command="",
                exit_code=None,
                facts=redactor.redact_value({"reason": "gate evidence missing"}),
                artifacts=[],
            )
        gates.append(gate)
    return gates


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def gate_evidence_is_valid(gate: GateEvidence) -> bool:
    """Strictly checks pass status plus machine-verifiable required facts for a gate."""

    if gate.status != "pass" or not gate.required:
        return False
    required = REQUIRED_FACTS_BY_GATE.get(gate.gate_id)
    if required is None or any(key not in gate.facts for key in required):
        return False
    facts = gate.facts
    if gate.gate_id == "G1":
        spec_digest = facts.get("spec_digest")
        return bool(
            facts.get("verdict_status") == "pass"
            and facts.get("error_count") == 0
            and isinstance(spec_digest, str)
            and bool(_SHA256_RE.fullmatch(spec_digest))
            and facts.get("matches_spec_digest") is True
        )
    if gate.gate_id == "G2":
        return bool(
            facts.get("plan_valid") is True
            and facts.get("dod_preview_valid") is True
            and facts.get("coverage_valid") is True
            and facts.get("approval_decision") == "yes"
            and facts.get("digests_match") is True
            and facts.get("factory_version_match") is True
            and all(
                isinstance(facts.get(key), str) and bool(_SHA256_RE.fullmatch(facts[key]))
                for key in (
                    "spec_digest",
                    "plan_digest",
                    "dod_digest",
                    "template_manifest_digest",
                )
            )
            and isinstance(facts.get("factory_version"), str)
            and bool(facts.get("factory_version"))
        )
    if gate.gate_id == "G3":
        commands = facts.get("commands")
        return bool(
            isinstance(commands, list)
            and commands
            and all(
                isinstance(item, dict)
                and item.get("exit_code") == 0
                and item.get("timed_out") is not True
                for item in commands
            )
        )
    if gate.gate_id in {"G4", "G5"}:
        valid = bool(
            facts.get("parse_ok") is True
            and _is_int(facts.get("tests"))
            and int(facts["tests"]) > 0
            and _is_int(facts.get("passed"))
            and int(facts["passed"]) > 0
            and facts.get("failed") == 0
            and facts.get("errors") == 0
            and facts.get("skipped") == 0
            and isinstance(facts.get("junit"), str)
            and facts.get("junit")
        )
        if gate.gate_id == "G5":
            valid = valid and all(
                _is_int(facts.get(key)) and int(facts[key]) >= 1
                for key in ("http_tests", "kafka_tests", "contract_schema_tests")
            )
        return valid
    if gate.gate_id == "G6":
        digest = facts.get("image_digest")
        return bool(
            facts.get("build_ok") is True
            and isinstance(digest, str)
            and bool(_SHA256_RE.fullmatch(digest))
        )
    if gate.gate_id == "G7":
        target_kind = facts.get("target_kind")
        if target_kind not in REQUIRED_FACTS_BY_TARGET["G7"]:
            return False
        target_required = REQUIRED_FACTS_BY_TARGET["G7"][str(target_kind)]
        if any(key not in facts for key in target_required):
            return False
        if not (
            facts.get("healthy") is True
            and facts.get("deploy_ok") is True
            and facts.get("ready_ok") is True
        ):
            return False
        if target_kind == "kubernetes":
            return bool(
                facts.get("sync_revision_match") is True
                and facts.get("image_digest_match") is True
                and _is_int(facts.get("ready_replicas"))
                and int(facts.get("ready_replicas", 0)) >= 1
            )
        return True
    if gate.gate_id == "G8":
        checks = facts.get("checks")
        return bool(
            facts.get("target_kind") in {"local", "kubernetes"}
            and isinstance(facts.get("run_marker"), str)
            and facts.get("run_marker")
            and _is_int(facts.get("http_smoke_checks"))
            and _is_int(facts.get("kafka_event_checks"))
            and _is_int(facts.get("passed_checks"))
            and isinstance(checks, list)
            and checks
            and all(
                isinstance(item, dict)
                and isinstance(item.get("check_id"), str)
                and bool(item.get("check_id"))
                and item.get("check_type") in {"http_smoke", "kafka_event"}
                and item.get("passed") is True
                for item in checks
            )
            and facts.get("all_passed") is True
            and facts.get("passed_checks") == len(checks)
            and sum(1 for item in checks if item.get("check_type") == "http_smoke")
            == facts.get("http_smoke_checks")
            and sum(1 for item in checks if item.get("check_type") == "kafka_event")
            == facts.get("kafka_event_checks")
        )
    if gate.gate_id == "G9":
        target_kind = facts.get("target_kind")
        if target_kind not in REQUIRED_FACTS_BY_TARGET["G9"]:
            return False
        target_required = REQUIRED_FACTS_BY_TARGET["G9"][str(target_kind)]
        if any(key not in facts for key in target_required):
            return False
        if facts.get("required_series_present") is not True:
            return False
        if target_kind == "local":
            return bool(
                facts.get("dashboard_valid") is True
                and isinstance(facts.get("dashboard_queries"), list)
                and facts.get("dashboard_queries")
                and facts.get("missing_series", []) == []
                and facts.get("dashboard_missing_series", []) == []
            )
        if target_kind == "kubernetes":
            return bool(
                facts.get("dashboard_configmap_applied") is True
                and isinstance(facts.get("dashboard_configmap_name"), str)
                and facts.get("dashboard_configmap_name")
                and isinstance(facts.get("namespace"), str)
                and facts.get("namespace")
                and facts.get("missing_series", []) == []
            )
        return False
    return False


def report_overall(gates: list[GateEvidence]) -> Literal["pass", "fail"]:
    """Returns pass only when every required G1-G9 gate has valid evidence."""

    by_id: dict[str, GateEvidence] = {}
    for gate in gates:
        by_id[gate.gate_id] = gate
    if any(gate_id not in by_id for gate_id in REQUIRED_GATE_IDS):
        return "fail"
    if not all(gate_evidence_is_valid(by_id[gate_id]) for gate_id in REQUIRED_GATE_IDS):
        return "fail"
    return "pass"


def record_release_gate_evidence(
    *,
    store: RunStore,
    run_dir: Path,
    run_id: str,
    gates: list[GateEvidence],
    redactor: Redactor,
) -> None:
    """Persists G1, G2 and G6-G9 evidence files and rows; G3-G5 rows already exist."""

    for gate in gates:
        if gate.gate_id in {"G3", "G4", "G5"}:
            continue
        redacted_facts = redactor.redact_value(gate.facts)
        store.record_gate_evidence(
            run_id,
            gate_id=gate.gate_id,
            name=gate.name,
            status=gate.status,
            required=gate.required,
            started_at=gate.started_at,
            finished_at=gate.finished_at,
            command=redactor.redact_text(gate.command),
            exit_code=gate.exit_code,
            facts=redacted_facts,
            artifacts=[artifact.model_dump(mode="json") for artifact in gate.artifacts],
        )
        write_gate_evidence_file(run_dir, gate, redactor, attempt=0)


def _is_volatile(relative_path: str) -> bool:
    parts = relative_path.split("/")
    for component in parts[:-1]:
        if component in _VOLATILE_DIRS or component.endswith(".egg-info"):
            return True
    if parts[-1] in _VOLATILE_DIRS:
        return True
    name = parts[-1]
    if name in _VOLATILE_FILES:
        return True
    if name.endswith((".pyc", ".pyo")):
        return True
    if name.startswith("junit") and name.endswith(".xml"):
        return True
    if name.startswith("test-results") and name.endswith(".xml"):
        return True
    return False


def _canonical_source_manifest(workspace: Path) -> dict[str, str]:
    manifest: dict[str, str] = {}
    if not workspace.is_dir():
        return manifest
    for path in sorted(workspace.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        relative = path.relative_to(workspace).as_posix()
        if _is_volatile(relative):
            continue
        manifest[relative] = sha256_bytes(path.read_bytes())
    return manifest


def _renderer_attribution(workspace: Path) -> dict[str, str]:
    attribution_path = workspace / ".factory" / "render_attribution.json"
    if not attribution_path.is_file():
        return {}
    try:
        document = json.loads(attribution_path.read_text(encoding="utf-8"))
    except OSError, UnicodeDecodeError, json.JSONDecodeError:
        return {}
    if not isinstance(document, dict) or document.get("schema_version") != "1":
        return {}
    entries = document.get("files")
    if not isinstance(entries, list):
        return {}
    ledger: dict[str, str] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        path = entry.get("path")
        digest = entry.get("sha256")
        if isinstance(path, str) and isinstance(digest, str) and path and digest:
            ledger[path] = digest
    return ledger


def _model_write_attribution(store: RunStore, run_id: str) -> dict[str, str]:
    ledger: dict[str, str] = {}
    for row in store.list_tool_calls(run_id):
        if row.get("tool_name") != "write_file" or row.get("status") != "committed":
            continue
        raw = row.get("result_json")
        if not isinstance(raw, str) or not raw:
            continue
        try:
            result = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if not isinstance(result, dict):
            continue
        path = result.get("path")
        digest = result.get("sha256")
        if isinstance(path, str) and isinstance(digest, str) and path and digest:
            ledger[path] = digest
    return ledger


def factory_attribution_ledger(
    workspace: Path,
    store: RunStore,
    run_id: str,
) -> dict[str, str]:
    """Combines renderer/formatter/lock attribution with every model write_file result."""

    ledger = _renderer_attribution(workspace)
    ledger.update(_model_write_attribution(store, run_id))
    return {path: digest for path, digest in ledger.items() if not _is_volatile(path)}


def compute_manual_edits(
    *,
    workspace: Path,
    store: RunStore,
    run_id: str,
) -> ManualEdits:
    """Compares final canonical source hashes with factory-attributed writes."""

    final_manifest = _canonical_source_manifest(workspace)
    ledger = factory_attribution_ledger(workspace, store, run_id)
    entries: list[ManualEditEntry] = []
    for path in sorted(set(final_manifest) | set(ledger)):
        actual = final_manifest.get(path)
        expected = ledger.get(path)
        if actual is not None and expected is not None:
            if actual != expected:
                entries.append(
                    ManualEditEntry(
                        path=path,
                        reason="unexplained_delta",
                        expected_sha256=expected,
                        actual_sha256=actual,
                    )
                )
        elif actual is not None and expected is None:
            entries.append(
                ManualEditEntry(
                    path=path,
                    reason="unaccounted_source_file",
                    actual_sha256=actual,
                )
            )
        elif actual is None and expected is not None:
            entries.append(
                ManualEditEntry(
                    path=path,
                    reason="missing_attributed_file",
                    expected_sha256=expected,
                )
            )
    return ManualEdits(count=len(entries), entries=entries)


def build_run_report(
    *,
    store: RunStore,
    run_dir: Path,
    run_id: str,
    mode: str,
    factory_version: str,
    created_at: str,
    spec: NormalizedSpec,
    manifest: GoldenPathManifest,
    gates: list[GateEvidence],
    metrics_summary: dict[str, Any],
    manual_edits: ManualEdits,
    target_kind: str,
    limits: dict[str, Any],
    redactor: Redactor,
) -> RunReport:
    """Builds a schema-valid RunReport from committed artifacts and gates."""

    verdict_payload, verdict_row, _verdict_error = _load_committed_payload(
        store, run_dir, run_id, "spec_gate", "validation_verdict"
    )
    validation_status = "missing"
    if isinstance(verdict_payload, dict):
        raw_status = verdict_payload.get("status")
        if isinstance(raw_status, str) and raw_status:
            validation_status = raw_status
    validation_digest = str(verdict_row["sha256"]) if verdict_row is not None else ""
    latest = store.latest_approval(run_id) or {}
    approval = ReportApproval(
        decision=str(latest.get("decision") or ""),
        approver=str(latest.get("approver") or ""),
        decided_at=str(latest.get("decided_at") or ""),
        spec_digest=str(latest.get("spec_digest") or ""),
        plan_digest=str(latest.get("plan_digest") or ""),
        dod_digest=str(latest.get("dod_digest") or ""),
        template_manifest_digest=str(latest.get("template_manifest_digest") or ""),
        factory_version=str(latest.get("factory_version") or ""),
    )
    target = ReportTarget(
        kind="kubernetes" if target_kind == "kubernetes" else "local",
        namespace=f"{spec.service_name}-test" if target_kind == "kubernetes" else None,
    )
    report = RunReport(
        schema_version="1",
        run_id=run_id,
        mode=mode if mode in {"scripted", "live"} else "scripted",
        factory_version=factory_version,
        created_at=created_at,
        spec=ReportSpec(name=spec.service_name, digest=spec.spec_digest),
        validation=ReportValidation(status=validation_status, digest=validation_digest),
        approval=approval,
        target=target,
        limits=redactor.redact_value(limits),
        gates=gates,
        metrics=ReportMetrics(
            summary=metrics_summary,
            metrics_json="metrics.json",
            metrics_prom="metrics.prom",
        ),
        manual_edits=manual_edits,
        overall=report_overall(gates),
    )
    redacted = redactor.redact_value(report.model_dump(mode="json"))
    return RunReport.model_validate(redacted)


def render_report_markdown(report: RunReport) -> str:
    """Renders a human-readable markdown mirror of the RunReport."""

    lines = [
        f"# Run report: {report.run_id}",
        "",
        f"- overall: **{report.overall}**",
        f"- mode: {report.mode}",
        f"- factory_version: {report.factory_version}",
        f"- created_at: {report.created_at}",
        f"- service: {report.spec.name} ({report.spec.digest})",
        f"- validation: {report.validation.status} ({report.validation.digest})",
        f"- target: {report.target.kind}"
        + (f" ({report.target.namespace})" if report.target.namespace else ""),
        f"- manual_edits: {report.manual_edits.count}",
        "",
        "## Approval",
        "",
        f"- decision: {report.approval.decision}",
        f"- approver: {report.approval.approver}",
        f"- decided_at: {report.approval.decided_at}",
        f"- spec_digest: {report.approval.spec_digest}",
        f"- plan_digest: {report.approval.plan_digest}",
        f"- dod_digest: {report.approval.dod_digest}",
        f"- template_manifest_digest: {report.approval.template_manifest_digest}",
        f"- factory_version: {report.approval.factory_version}",
        "",
        "## Gates",
        "",
        "| Gate | Name | Status | Required | Exit | Artifacts |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for gate in report.gates:
        artifacts = ", ".join(artifact.path for artifact in gate.artifacts) or "-"
        exit_text = "-" if gate.exit_code is None else str(gate.exit_code)
        lines.append(
            f"| {gate.gate_id} | {gate.name} | {gate.status} | "
            f"{'yes' if gate.required else 'no'} | {exit_text} | {artifacts} |"
        )
    for gate in report.gates:
        lines.extend(
            [
                "",
                f"### {gate.gate_id} {gate.name} ({gate.status})",
                "",
                "```json",
                json.dumps(gate.facts, indent=2, sort_keys=True),
                "```",
            ]
        )
    lines.extend(["", "## Manual edits", ""])
    if report.manual_edits.count == 0:
        lines.append(
            "0 manual edits: every canonical source file matches factory-attributed writes."
        )
    else:
        lines.append(f"{report.manual_edits.count} manual edit(s):")
        for entry in report.manual_edits.entries:
            lines.append(
                f"- `{entry.path}` ({entry.reason}) expected={entry.expected_sha256 or '-'} "
                f"actual={entry.actual_sha256 or '-'}"
            )
    lines.extend(
        [
            "",
            "## Metrics",
            "",
            "- per-run summary: [metrics.json](metrics.json)",
            "- Prometheus textfile snapshot: [metrics.prom](metrics.prom)",
            f"- metric families: {', '.join(sorted(report.metrics.summary)) or '(none)'}",
            "",
            "```json",
            json.dumps(report.metrics.summary, indent=2, sort_keys=True),
            "```",
            "",
            "## Limits",
            "",
            "```json",
            json.dumps(report.limits, indent=2, sort_keys=True),
            "```",
            "",
        ]
    )
    return "\n".join(lines)


def write_report_files(
    run_dir: str | Path,
    report: RunReport,
    redactor: Redactor,
) -> tuple[Path, Path]:
    """Writes redacted report.json and report.md under the run directory."""

    root = Path(run_dir)
    payload = redactor.redact_value(report.model_dump(mode="json"))
    redacted_report = RunReport.model_validate(payload)
    json_text = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    markdown = redactor.redact_text(render_report_markdown(redacted_report))
    json_path = root / "report.json"
    md_path = root / "report.md"
    json_path.write_text(json_text, encoding="utf-8")
    md_path.write_text(markdown, encoding="utf-8")
    return json_path, md_path


def report_file_digest(path: Path) -> str:
    """Returns the sha256 digest of a written report file."""

    return f"sha256:{hashlib.sha256(path.read_bytes()).hexdigest()}"


__all__ = [
    "assemble_gates",
    "build_g1_evidence",
    "build_g2_evidence",
    "build_g6_evidence",
    "build_g7_evidence",
    "build_g8_evidence",
    "build_g9_evidence",
    "build_release_gates",
    "build_run_report",
    "compute_manual_edits",
    "factory_attribution_ledger",
    "gate_evidence_is_valid",
    "record_release_gate_evidence",
    "render_report_markdown",
    "report_file_digest",
    "report_overall",
    "write_report_files",
]
