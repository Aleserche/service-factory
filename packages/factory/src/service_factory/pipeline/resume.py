"""Approval-gated resume from ``approved_pending_builder`` through build and verify."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any, TextIO

from factory_harness.digests import sha256_bytes
from factory_harness.economics.recorder import bind_economics
from factory_harness.faults import bind_fault_controller
from factory_harness.limits import LimitExceeded, LimitTracker
from factory_harness.metrics.export import merge_metric_summaries, merge_metrics_files
from factory_harness.metrics.registry import HarnessMetrics
from factory_harness.model import ModelAdapterError, ModelOutputInvalid, ModelUnavailableError
from factory_harness.redaction import Redactor
from factory_harness.runner import BaselineRunner
from factory_harness.state.artifacts import ArtifactMeta, ArtifactStore
from factory_harness.state.envelope import utc_now
from factory_harness.state.store import RunStore, UnsupportedSchemaVersion
from factory_harness.tools import (
    ProtectedFileViolation,
    load_workspace_policy,
    verify_protected_files,
)
from factory_harness.trace import record_trace_event, write_trace_jsonl
from factory_harness.version import FACTORY_VERSION

from service_factory.approvals import (
    ApprovalDigestMismatchError,
    pause_duration_seconds,
    verify_recorded_approval,
)
from service_factory.config import (
    FactoryConfig,
    make_config_redactor,
    make_model_adapter,
    validate_scripted_scenario,
)
from service_factory.economics import write_run_economics
from service_factory.gates.reporter import (
    assemble_gates,
    build_run_report,
    compute_manual_edits,
    record_release_gate_evidence,
    report_file_digest,
    report_overall,
    write_report_files,
)
from service_factory.golden_path.manifest import GoldenPathManifest, load_template_manifest
from service_factory.metrics_export import export_run_metrics
from service_factory.pipeline.artifacts import (
    ARTIFACT_BUILD_MANIFEST,
    ARTIFACT_DOD_PREVIEW,
    ARTIFACT_NORMALIZED_SPEC,
    ARTIFACT_PLAN,
    ARTIFACT_RELEASE_EVIDENCE,
    ARTIFACT_RUN_REPORT,
    ARTIFACT_RUN_REPORT_MARKDOWN,
    ARTIFACT_VERIFICATION_REPORT,
)
from service_factory.pipeline.build import (
    run_builder_stage,
    run_verifier_repair_stage,
)
from service_factory.pipeline.configs import load_stage_configs
from service_factory.pipeline.release import (
    ReleaseTargetUnavailable,
    make_release_target,
    run_release_stage,
    unavailable_release_result,
)
from service_factory.pipeline.transitions import (
    transition_after_builder,
    transition_after_release,
    transition_after_report,
    transition_after_verifier,
)
from service_factory.planner.models import Plan
from service_factory.release.scope import resolve_target_scope_config, resolved_target_scope_digest
from service_factory.render import (
    CONTRACT_TEST_REL,
    RUNTIME_TEST_REL,
    render_contract_test_source,
    render_runtime_test_source,
    render_workspace,
)
from service_factory.spec.models import NormalizedSpec


class ResumeStateError(RuntimeError):
    """Raised when a run cannot be resumed from its committed state."""

    error_code = "resume_state_invalid"


def _read_metrics_context(run_dir: Path) -> tuple[list[dict[str, Any]], float]:
    path = run_dir / "metrics.json"
    if not path.is_file():
        return [], 0.0
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except OSError, UnicodeDecodeError, json.JSONDecodeError:
        return [], 0.0
    if not isinstance(document, dict):
        return [], 0.0
    raw_gates = document.get("gate_results")
    gates = (
        [item for item in raw_gates if isinstance(item, dict)]
        if isinstance(raw_gates, list)
        else []
    )
    raw_wall = document.get("wall_clock_s")
    wall = float(raw_wall) if isinstance(raw_wall, (int, float)) else 0.0
    return gates, max(0.0, wall)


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


def _load_payload(
    store: RunStore,
    run_dir: Path,
    run_id: str,
    stage: str,
    artifact_type: str,
    *,
    missing_is_mismatch: bool,
) -> dict[str, Any]:
    row = _artifact_row(store, run_id, stage, artifact_type)
    if row is None:
        if missing_is_mismatch:
            raise ApprovalDigestMismatchError(f"missing committed {stage}/{artifact_type} artifact")
        raise ResumeStateError(f"missing committed {stage}/{artifact_type} artifact")
    artifact_path = Path(str(row["path"]))
    if not artifact_path.is_absolute():
        artifact_path = run_dir / artifact_path
    try:
        raw = artifact_path.read_bytes()
    except OSError as exc:
        if missing_is_mismatch:
            raise ApprovalDigestMismatchError(
                f"missing committed {stage}/{artifact_type} artifact file"
            ) from exc
        raise ResumeStateError(f"missing committed {stage}/{artifact_type} artifact file") from exc
    if sha256_bytes(raw) != row["sha256"]:
        raise ApprovalDigestMismatchError(f"artifact digest mismatch for {stage}/{artifact_type}")
    try:
        document = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ApprovalDigestMismatchError(
            f"artifact {stage}/{artifact_type} is not valid JSON"
        ) from exc
    if not isinstance(document, dict) or not isinstance(document.get("payload"), dict):
        raise ApprovalDigestMismatchError(f"artifact {stage}/{artifact_type} has no object payload")
    return document["payload"]


def validate_resume_inputs(
    store: RunStore,
    run_dir: Path,
    run_id: str,
    *,
    manifest: GoldenPathManifest,
    configured_mode: str,
    target_scope_digest: str,
) -> tuple[NormalizedSpec, Plan]:
    """Validates run state, required artifacts and approval without mutating state."""

    gate_results, _ = _read_metrics_context(run_dir)
    spec, plan, _ = _validate_resume_inputs(
        store,
        run_dir,
        run_id,
        run_row=store.get_run(run_id),
        gate_results=gate_results,
        manifest=manifest,
        configured_mode=configured_mode,
        target_scope_digest=target_scope_digest,
    )
    return spec, plan


def _validate_resume_inputs(
    store: RunStore,
    run_dir: Path,
    run_id: str,
    *,
    run_row: dict[str, Any],
    gate_results: list[dict[str, Any]],
    manifest: GoldenPathManifest,
    configured_mode: str,
    target_scope_digest: str,
) -> tuple[NormalizedSpec, Plan, str]:
    resume_stage = str(run_row.get("next_stage"))
    allowed_states = {
        ("approved_pending_builder", "builder"),
        ("running", "builder"),
        ("running", "verifier_repair"),
    }
    if (run_row.get("status"), resume_stage) not in allowed_states:
        raise ResumeStateError(
            "run must be resumable at builder or verifier_repair, "
            f"got status={run_row.get('status')!r} next_stage={resume_stage!r}"
        )
    if str(run_row.get("mode")) != configured_mode:
        raise ResumeStateError(
            f"configured model mode {configured_mode!r} does not match run mode "
            f"{run_row.get('mode')!r}"
        )
    spec_payload = _load_payload(
        store,
        run_dir,
        run_id,
        "spec_gate",
        ARTIFACT_NORMALIZED_SPEC,
        missing_is_mismatch=False,
    )
    plan_payload = _load_payload(
        store,
        run_dir,
        run_id,
        "planner",
        ARTIFACT_PLAN,
        missing_is_mismatch=False,
    )
    _load_payload(
        store,
        run_dir,
        run_id,
        "planner",
        ARTIFACT_DOD_PREVIEW,
        missing_is_mismatch=False,
    )
    verify_recorded_approval(
        store,
        run_dir,
        run_id,
        manifest=manifest,
        target_scope_digest=target_scope_digest,
    )
    try:
        spec = NormalizedSpec.model_validate(spec_payload)
        plan = Plan.model_validate(plan_payload)
    except Exception as exc:
        raise ResumeStateError(f"committed spec or plan artifact is invalid: {exc}") from exc
    # The builder pass is written atomically with its metrics, before the SQLite transition.
    if (run_row.get("status"), resume_stage) == ("running", "builder") and any(
        gate.get("stage") == "builder" and gate.get("status") == "pass" for gate in gate_results
    ):
        resume_stage = "verifier_repair"
    if resume_stage == "verifier_repair":
        try:
            _load_payload(
                store,
                run_dir,
                run_id,
                "builder",
                ARTIFACT_BUILD_MANIFEST,
                missing_is_mismatch=False,
            )
        except ApprovalDigestMismatchError as exc:
            raise ResumeStateError(
                f"invalid committed builder/{ARTIFACT_BUILD_MANIFEST} artifact: {exc}"
            ) from exc
        workspace = run_dir / "workspace" / spec.service_name
        if not workspace.is_dir():
            raise ResumeStateError(
                f"missing workspace directory for verifier_repair resume: {workspace}"
            )
    return spec, plan, resume_stage


def _configured_redactor(config: FactoryConfig) -> Redactor:
    return make_config_redactor(config)


def _safe_run_id(run_id: str) -> bool:
    if not isinstance(run_id, str) or not run_id or run_id != run_id.strip():
        return False
    if run_id in {".", ".."}:
        return False
    if any(character in run_id for character in ("/", "\\", "\x00")):
        return False
    return True


def resume_run(
    run_id: str,
    *,
    config: FactoryConfig,
    out: TextIO | None = None,
    err: TextIO | None = None,
) -> int:
    """Runs ``factory run --resume <run-id>`` from verified approval through verifier."""

    config = resolve_target_scope_config(config)
    out_stream = out if out is not None else sys.stdout
    err_stream = err if err is not None else sys.stderr
    redactor = _configured_redactor(config)
    if not _safe_run_id(run_id):
        print(redactor.redact_text("error: invalid run id"), file=err_stream)
        return 2
    run_dir = (Path(config.runs_dir) / run_id).resolve()
    if not run_dir.is_dir() or not (run_dir / "state.sqlite3").is_file():
        print(redactor.redact_text(f"error: run not found: {run_id}"), file=err_stream)
        return 2

    store: RunStore | None = None
    try:
        try:
            store = RunStore(run_dir / "state.sqlite3")
            resume_row = store.get_run(run_id)
        except UnsupportedSchemaVersion as exc:
            print(redactor.redact_text(f"error: {exc}"), file=err_stream)
            return 1
        except KeyError:
            print(redactor.redact_text(f"error: run not found: {run_id}"), file=err_stream)
            return 2
        except Exception as exc:
            print(redactor.redact_text(f"error: {exc}"), file=err_stream)
            return 1

        try:
            manifest = load_template_manifest()
            existing_gate_results, base_wall = _read_metrics_context(run_dir)
            resume_scope_digest = resolved_target_scope_digest(config)
            spec, plan, resume_stage = _validate_resume_inputs(
                store,
                run_dir,
                run_id,
                run_row=resume_row,
                gate_results=existing_gate_results,
                manifest=manifest,
                configured_mode=config.model_mode,
                target_scope_digest=resume_scope_digest,
            )
            workspace = run_dir / "workspace" / spec.service_name
            if workspace.is_dir():
                for relative_path, expected_source in (
                    (
                        CONTRACT_TEST_REL,
                        render_contract_test_source(spec, plan, manifest, redactor),
                    ),
                    (
                        RUNTIME_TEST_REL,
                        render_runtime_test_source(spec, plan, manifest, redactor),
                    ),
                ):
                    owned_path = workspace / relative_path
                    try:
                        if not owned_path.is_file() or any(
                            path.is_symlink()
                            for path in (owned_path, *owned_path.parents)
                            if path == workspace or path.is_relative_to(workspace)
                        ):
                            raise ResumeStateError(f"{relative_path} must be a regular file")
                        actual_source = owned_path.read_bytes()
                    except OSError as exc:
                        raise ResumeStateError(f"could not read {relative_path}: {exc}") from exc
                    if actual_source != expected_source.encode("utf-8"):
                        raise ResumeStateError(f"{relative_path} does not match the current render")
            policy = None
            if resume_stage == "verifier_repair":
                try:
                    policy = load_workspace_policy(workspace)
                except ValueError as exc:
                    raise ResumeStateError(
                        f"invalid workspace policy for verifier_repair resume: {exc}"
                    ) from exc
                # Verifier calls are accounted for by their existing replay path.
                checkpoint = store.latest_checkpoint(
                    run_id, stage="builder", artifact_type=ARTIFACT_BUILD_MANIFEST
                )
                if checkpoint is None:
                    raise ResumeStateError("missing completed builder checkpoint")
                try:
                    counters = json.loads(checkpoint["counters_json"])
                    if not isinstance(counters, dict):
                        raise ValueError("checkpoint counters must be an object")
                    limits = LimitTracker(config.limits, checkpoint_counters=counters)
                except (KeyError, TypeError, ValueError, OverflowError) as exc:
                    raise ResumeStateError("invalid completed builder checkpoint counters") from exc
            else:
                limits = LimitTracker(config.limits)
        except ApprovalDigestMismatchError as exc:
            print(
                redactor.redact_text(f"error: approval_digest_mismatch: {exc}"),
                file=err_stream,
            )
            return 1
        except ResumeStateError as exc:
            print(
                redactor.redact_text(f"error: resume_state_invalid: {exc}"),
                file=err_stream,
            )
            return 1
        except Exception as exc:
            print(redactor.redact_text(f"error: {exc}"), file=err_stream)
            return 1

        try:
            validate_scripted_scenario(config)
            adapter, adapter_name = make_model_adapter(config)
            stage_configs = load_stage_configs(config.limits)
        except Exception as exc:
            print(redactor.redact_text(f"error: {exc}"), file=err_stream)
            return 2

        metrics = HarnessMetrics()
        store.interrupt_pending_model_api_requests(run_id)
        for event_kind, counter_key in (
            ("repair_attempt", "repair_attempts"),
            ("schema_retry", "schema_retries"),
        ):
            store.seed_counter_events(
                run_id,
                event_kind,
                store.max_checkpoint_counter(run_id, counter_key),
                stage="legacy",
            )
        adapter = bind_economics(adapter, store=store, run_id=run_id, redactor=redactor)
        preserved_pause_s = 0.0
        existing_pause_metrics_path = run_dir / "metrics.json"
        if existing_pause_metrics_path.is_file():
            try:
                pause_doc = json.loads(existing_pause_metrics_path.read_text(encoding="utf-8"))
            except OSError, UnicodeDecodeError, json.JSONDecodeError:
                pause_doc = {}
            if isinstance(pause_doc, dict):
                raw_metrics = pause_doc.get("harness_metrics")
                if isinstance(raw_metrics, dict):
                    pause_family = raw_metrics.get(
                        "factory_harness_human_gate_pause_duration_seconds"
                    )
                    if isinstance(pause_family, dict):
                        for sample in pause_family.get("samples") or []:
                            if isinstance(sample, dict) and not sample.get("labels"):
                                preserved_pause_s = max(
                                    preserved_pause_s, float(sample.get("value") or 0.0)
                                )
        if preserved_pause_s <= 0.0:
            pause_run_row = store.get_run(run_id)
            pause_approval = store.latest_approval(run_id)
            if (
                isinstance(pause_approval, dict)
                and pause_approval.get("decision") == "yes"
                and isinstance(pause_approval.get("decided_at"), str)
            ):
                preserved_pause_s = pause_duration_seconds(
                    pause_run_row, str(pause_approval["decided_at"])
                )
        metrics.set_human_gate_pause_duration(preserved_pause_s)
        bind_fault_controller(
            adapter,
            store=store,
            run_id=run_id,
            redactor=redactor,
            metrics=metrics,
        )
        existing_faults: dict[tuple[str, str], int] = {}
        existing_metrics_path = run_dir / "metrics.json"
        if existing_metrics_path.is_file():
            try:
                existing_metrics_doc = json.loads(existing_metrics_path.read_text(encoding="utf-8"))
            except OSError, UnicodeDecodeError, json.JSONDecodeError:
                existing_metrics_doc = {}
            if isinstance(existing_metrics_doc, dict):
                raw_metrics = existing_metrics_doc.get("harness_metrics")
                if isinstance(raw_metrics, dict):
                    raw_faults = raw_metrics.get("factory_harness_fault_injections_total")
                    if isinstance(raw_faults, dict):
                        for sample in raw_faults.get("samples") or []:
                            if not isinstance(sample, dict):
                                continue
                            labels = sample.get("labels") or {}
                            if not isinstance(labels, dict):
                                continue
                            if sample.get("name") != "factory_harness_fault_injections_total":
                                continue
                            existing_faults[
                                (
                                    str(labels.get("stage") or "other"),
                                    str(labels.get("fault") or "other"),
                                )
                            ] = int(float(sample.get("value") or 0))
        trace_faults: dict[tuple[str, str], int] = {}
        for previous_event in store.list_trace_events(run_id):
            if previous_event.get("event") == "fault":
                key = (
                    str(previous_event.get("stage") or "other"),
                    str(previous_event.get("status") or "other"),
                )
                trace_faults[key] = trace_faults.get(key, 0) + 1
        for (stage_key, fault_key), count in trace_faults.items():
            for _ in range(max(0, count - existing_faults.get((stage_key, fault_key), 0))):
                metrics.record_fault_injection(stage_key, fault_key)
        metrics.record_checkpoint_resume(resume_stage)
        record_trace_event(
            store,
            run_id,
            {
                "stage": resume_stage,
                "attempt": 1,
                "event": "resume",
                "status": "resuming",
            },
            redactor=redactor,
        )
        artifacts = ArtifactStore(run_dir, run_id, redactor)
        runner = BaselineRunner(
            store=store,
            run_dir=run_dir,
            artifacts=artifacts,
            metrics=metrics,
            limits=limits,
            redactor=redactor,
            run_id=run_id,
        )
        finalization_errors: list[str] = []
        economics_warnings: list[str] = []
        current_stage = resume_stage
        stage_started = False
        stage_started_at = 0.0
        stage_outcome: str | None = None
        run_status = "failed"
        next_stage_value: str | None = None
        exit_code = 1
        error_message: str | None = None
        record_run_outcome: str | None = None
        gate_results: list[dict[str, Any]] = list(existing_gate_results)
        builder_cfg = stage_configs["builder"]
        verifier_cfg = stage_configs["verifier_repair"]
        release_cfg = stage_configs["release_verify"]
        dod_cfg = stage_configs["dod_report"]
        metrics_finalized = False
        report_written = False
        manual_edits_count = 0

        def finish_current_stage(outcome_value: str, *, duration_s: float | None = None) -> None:
            nonlocal stage_started, stage_outcome
            if stage_started:
                elapsed = time.monotonic() - stage_started_at if duration_s is None else duration_s
                runner.finish_stage(
                    current_stage,
                    outcome_value,
                    elapsed,
                )
                stage_started = False
                stage_outcome = outcome_value

        try:
            if policy is None:
                if not workspace.is_dir():
                    render_result = render_workspace(
                        spec=spec,
                        plan=plan,
                        manifest=manifest,
                        run_dir=run_dir,
                        redactor=redactor,
                    )
                    workspace = render_result.workspace_root
                policy = load_workspace_policy(workspace)

            store.update_run(
                run_id,
                status="running",
                next_stage=resume_stage,
                error_code=None,
            )
            run_status = "running"
            next_stage_value = resume_stage
            if resume_stage == "builder":
                stage_started_at = time.monotonic()
                runner.start_stage(builder_cfg, model_stage=True)
                stage_started = True
                build_manifest, _builder_loop = run_builder_stage(
                    spec=spec,
                    plan=plan,
                    workspace=workspace,
                    policy=policy,
                    stage_config=builder_cfg,
                    store=store,
                    run_id=run_id,
                    adapter=adapter,
                    adapter_name=adapter_name,
                    scenario=config.scenario,
                    model_alias=config.model_alias_for_stage("builder"),
                    limits=limits,
                    metrics=metrics,
                    redactor=redactor,
                )
                runner.commit_artifacts(
                    current_stage,
                    [(ARTIFACT_BUILD_MANIFEST, build_manifest.model_dump(mode="json"))],
                    counters=limits.counters(current_stage),
                    model_call_index=runner.latest_model_call_index(current_stage),
                )
                record_trace_event(
                    store,
                    run_id,
                    {
                        "stage": current_stage,
                        "attempt": 1,
                        "event": "gate_result",
                        "status": "pass",
                    },
                    redactor=redactor,
                )
                gate_results.append({"stage": current_stage, "status": "pass"})
                finish_current_stage("pass")

                # Save completed builder metrics before making verifier directly resumable.
                merge_metrics_files(
                    run_dir,
                    new_metrics=metrics,
                    status="running",
                    wall_clock_s=base_wall + limits.active_wall_clock(),
                    gate_results=gate_results,
                    redactor=redactor,
                    clear_run_outcomes=True,
                )
                # The final report merges the saved summary with this new delta.
                metrics = HarnessMetrics()
                metrics.set_human_gate_pause_duration(preserved_pause_s)
                runner.metrics = metrics
                bind_fault_controller(
                    adapter, store=store, run_id=run_id, redactor=redactor, metrics=metrics
                )

                builder_transition = transition_after_builder()
                store.update_run(
                    run_id,
                    status=builder_transition.status,
                    next_stage=builder_transition.next_stage,
                    error_code=None,
                )
                record_trace_event(
                    store,
                    run_id,
                    {
                        "stage": current_stage,
                        "attempt": 1,
                        "event": "transition",
                        "status": builder_transition.status,
                    },
                    redactor=redactor,
                )
                next_stage_value = builder_transition.next_stage

            current_stage = "verifier_repair"
            stage_started_at = time.monotonic()
            stage_outcome = None
            runner.start_stage(verifier_cfg, model_stage=True)
            stage_started = True
            metrics.ensure_model_families(current_stage, adapter_name)
            report = run_verifier_repair_stage(
                spec=spec,
                workspace=workspace,
                policy=policy,
                stage_config=verifier_cfg,
                store=store,
                run_id=run_id,
                run_dir=run_dir,
                adapter=adapter,
                adapter_name=adapter_name,
                scenario=config.scenario,
                model_alias=config.model_alias_for_stage("verifier_repair"),
                limits=limits,
                metrics=metrics,
                redactor=redactor,
            )
            verify_protected_files(workspace, policy)
            runner.commit_artifacts(
                current_stage,
                [(ARTIFACT_VERIFICATION_REPORT, report.model_dump(mode="json"))],
                counters=limits.counters(current_stage),
                model_call_index=runner.latest_model_call_index(current_stage),
            )
            if report.status == "pass":
                record_trace_event(
                    store,
                    run_id,
                    {
                        "stage": current_stage,
                        "attempt": 1,
                        "event": "gate_result",
                        "status": "pass",
                    },
                    redactor=redactor,
                )
                gate_results.append({"stage": current_stage, "status": "pass"})
                finish_current_stage("pass")
                verifier_transition = transition_after_verifier(passed=True)
                store.update_run(
                    run_id,
                    status=verifier_transition.status,
                    next_stage=verifier_transition.next_stage,
                    error_code=None,
                )
                record_trace_event(
                    store,
                    run_id,
                    {
                        "stage": current_stage,
                        "attempt": 1,
                        "event": "transition",
                        "status": verifier_transition.status,
                    },
                    redactor=redactor,
                )
                run_status = verifier_transition.status
                next_stage_value = verifier_transition.next_stage
                exit_code = 0

                current_stage = "release_verify"
                stage_started_at = time.monotonic()
                stage_outcome = None
                runner.start_stage(release_cfg, model_stage=False)
                stage_started = True
                target = None
                release_span_id = store.start_operation_span(
                    run_id,
                    stage="release_verify",
                    operation="release",
                    name=config.target_kind,
                )
                release_started = time.monotonic()
                release_span_status = "error"
                target_unavailable_code: str | None = None
                target_unavailable_message = ""
                try:
                    try:
                        target = make_release_target(
                            config=config,
                            workspace=workspace,
                            run_dir=run_dir,
                            run_id=run_id,
                            spec=spec,
                            limits=limits,
                            redactor=redactor,
                        )
                        release_stage_result = run_release_stage(
                            workspace=workspace,
                            run_dir=run_dir,
                            run_id=run_id,
                            spec=spec,
                            target=target,
                            redactor=redactor,
                            limits=limits,
                        )
                    except ReleaseTargetUnavailable as exc:
                        target_unavailable_code = "target_unavailable"
                        target_unavailable_message = redactor.redact_text(str(exc))
                        release_span_status = "unavailable"
                        release_stage_result = unavailable_release_result(
                            spec=spec,
                            target_kind=config.target_kind,
                            message=target_unavailable_message,
                            redactor=redactor,
                        )
                    else:
                        release_span_status = (
                            "pass" if release_stage_result.evidence.status == "pass" else "fail"
                        )
                finally:
                    cleanup = getattr(target, "cleanup", None) if target is not None else None
                    if callable(cleanup):
                        try:
                            cleanup_errors = cleanup()
                        except Exception as exc:
                            finalization_errors.append(f"release cleanup failed: {exc}")
                        else:
                            if isinstance(cleanup_errors, list):
                                for item in cleanup_errors:
                                    finalization_errors.append(f"release cleanup failed: {item}")
                    store.finish_operation_span(
                        release_span_id,
                        status=release_span_status,
                        duration_ms=max(0, int(round((time.monotonic() - release_started) * 1000))),
                    )
                release_evidence = release_stage_result.evidence
                runner.commit_artifacts(
                    current_stage,
                    [(ARTIFACT_RELEASE_EVIDENCE, release_evidence.model_dump(mode="json"))],
                    counters=limits.counters(current_stage),
                    model_call_index=0,
                )
                release_outcome = "pass" if release_evidence.status == "pass" else "fail"
                gate_results.append({"stage": current_stage, "status": release_outcome})
                finish_current_stage(release_outcome)
                release_transition = transition_after_release(
                    passed=release_evidence.status == "pass"
                )
                store.update_run(
                    run_id,
                    status=release_transition.status,
                    next_stage=release_transition.next_stage,
                    error_code=None,
                )
                record_trace_event(
                    store,
                    run_id,
                    {
                        "stage": current_stage,
                        "attempt": 1,
                        "event": "transition",
                        "status": release_transition.status,
                    },
                    redactor=redactor,
                )
                run_status = release_transition.status
                next_stage_value = release_transition.next_stage

                current_stage = "dod_report"
                stage_started_at = time.monotonic()
                stage_outcome = None
                runner.start_stage(dod_cfg, model_stage=False)
                stage_started = True
                report_created_at = utc_now()
                gates = assemble_gates(
                    store=store,
                    run_dir=run_dir,
                    run_id=run_id,
                    spec=spec,
                    manifest=manifest,
                    release_evidence=release_evidence,
                    release_gates=release_stage_result.gates,
                    redactor=redactor,
                )
                record_release_gate_evidence(
                    store=store,
                    run_dir=run_dir,
                    run_id=run_id,
                    gates=gates,
                    redactor=redactor,
                )
                manual_edits = compute_manual_edits(
                    workspace=workspace,
                    store=store,
                    run_id=run_id,
                )
                manual_edits_count = manual_edits.count
                overall = report_overall(gates)
                report_outcome = "pass" if overall == "pass" else "fail"
                report_transition = transition_after_report(passed=overall == "pass")
                run_status = report_transition.status
                next_stage_value = report_transition.next_stage
                exit_code = 0 if overall == "pass" else 1
                report_error_code: str | None = None
                if overall != "pass":
                    report_error_code = target_unavailable_code or "gate_failed"
                    if target_unavailable_code:
                        error_message = f"target_unavailable: {target_unavailable_message}"
                    else:
                        error_message = (
                            "gate_failed: one or more required DoD gates failed or are missing"
                        )
                dod_duration = time.monotonic() - stage_started_at
                total_wall_now = base_wall + limits.active_wall_clock()
                existing_summary: dict[str, Any] = {}
                metrics_path = run_dir / "metrics.json"
                if metrics_path.is_file():
                    try:
                        existing_metrics_doc = json.loads(metrics_path.read_text(encoding="utf-8"))
                    except OSError, UnicodeDecodeError, json.JSONDecodeError:
                        existing_metrics_doc = {}
                    if isinstance(existing_metrics_doc, dict):
                        raw_summary = existing_metrics_doc.get("harness_metrics")
                        if isinstance(raw_summary, dict):
                            existing_summary = raw_summary
                base_summary = merge_metric_summaries(existing_summary, metrics.snapshot_summary())
                delta_metrics = HarnessMetrics()
                delta_metrics.set_human_gate_pause_duration(preserved_pause_s)
                delta_metrics.record_stage_run("dod_report", report_outcome, dod_duration)
                delta_metrics.record_checkpoint("dod_report")
                delta_metrics.record_run(
                    config.model_mode, report_transition.status, total_wall_now
                )
                prospective_summary = merge_metric_summaries(
                    base_summary, delta_metrics.snapshot_summary()
                )
                gate_summaries = [
                    {
                        "gate_id": gate.gate_id,
                        "name": gate.name,
                        "status": gate.status,
                        "required": gate.required,
                    }
                    for gate in gates
                ]
                merged_gate_results = [*gate_results, *gate_summaries]
                run_report = build_run_report(
                    store=store,
                    run_dir=run_dir,
                    run_id=run_id,
                    mode=config.model_mode,
                    factory_version=FACTORY_VERSION,
                    created_at=report_created_at,
                    spec=spec,
                    manifest=manifest,
                    gates=gates,
                    metrics_summary=prospective_summary,
                    manual_edits=manual_edits,
                    target_kind=release_evidence.target_kind,
                    limits=config.limits.model_dump(mode="json"),
                    redactor=redactor,
                )
                json_path, md_path = write_report_files(run_dir, run_report, redactor)
                report_written = True
                store.commit_step(
                    run_id,
                    "dod_report",
                    "run_report",
                    limits.counters(current_stage),
                    0,
                    [
                        ArtifactMeta(
                            run_id=run_id,
                            stage="dod_report",
                            artifact_type=ARTIFACT_RUN_REPORT,
                            path="report.json",
                            sha256=report_file_digest(json_path),
                        ),
                        ArtifactMeta(
                            run_id=run_id,
                            stage="dod_report",
                            artifact_type=ARTIFACT_RUN_REPORT_MARKDOWN,
                            path="report.md",
                            sha256=report_file_digest(md_path),
                        ),
                    ],
                )
                store.update_run(
                    run_id,
                    status=run_status,
                    next_stage=None,
                    error_code=report_error_code,
                )
                finish_current_stage(report_outcome, duration_s=dod_duration)
                metrics.record_run(config.model_mode, report_transition.status, total_wall_now)
                metrics.record_checkpoint("dod_report")
                merge_metrics_files(
                    run_dir,
                    new_metrics=metrics,
                    status=run_status,
                    wall_clock_s=total_wall_now,
                    gate_results=merged_gate_results,
                    redactor=redactor,
                    run_id=run_id,
                    mode=config.model_mode,
                    factory_version=FACTORY_VERSION,
                    clear_run_outcomes=False,
                    manual_edits=manual_edits_count,
                )
                record_trace_event(
                    store,
                    run_id,
                    {
                        "stage": current_stage,
                        "attempt": 1,
                        "event": "transition",
                        "status": report_transition.status,
                        "error_code": report_error_code,
                    },
                    redactor=redactor,
                )
                metrics_finalized = True
            else:
                failure_code = report.stop_reason or "gate_failed"
                if report.stop_reason == "repeated_verifier_failure":
                    error_message = (
                        "repeated_verifier_failure: verifier gates repeated the same "
                        "failure after repair"
                    )
                else:
                    error_message = (
                        "gate_failed: verifier gates remained failing after repair attempts"
                    )
                record_trace_event(
                    store,
                    run_id,
                    {
                        "stage": current_stage,
                        "attempt": 1,
                        "event": "gate_result",
                        "status": "fail",
                        "error_code": failure_code,
                    },
                    redactor=redactor,
                )
                gate_results.append({"stage": current_stage, "status": "fail"})
                finish_current_stage("fail")
                verifier_transition = transition_after_verifier(passed=False)
                store.update_run(
                    run_id,
                    status=verifier_transition.status,
                    next_stage=verifier_transition.next_stage,
                    error_code=failure_code,
                )
                record_trace_event(
                    store,
                    run_id,
                    {
                        "stage": current_stage,
                        "attempt": 1,
                        "event": "transition",
                        "status": verifier_transition.status,
                        "error_code": failure_code,
                    },
                    redactor=redactor,
                )
                run_status = verifier_transition.status
                next_stage_value = verifier_transition.next_stage
                exit_code = 1
                record_run_outcome = "failed"
        except LimitExceeded as exc:
            metrics.record_limit_hit(exc.limit_name)
            record_trace_event(
                store,
                run_id,
                {
                    "stage": current_stage,
                    "attempt": 1,
                    "event": "limit",
                    "status": "limit_exceeded",
                    "error_code": "limit_exceeded",
                },
                redactor=redactor,
            )
            store.update_run(
                run_id,
                status="limit_exceeded",
                next_stage=None,
                error_code="limit_exceeded",
            )
            stage_outcome = "limit_exceeded" if stage_started else None
            run_status = "limit_exceeded"
            next_stage_value = None
            exit_code = 1
            record_run_outcome = "limit_exceeded"
            gate_results.append({"stage": current_stage, "status": "limit_exceeded"})
            error_message = f"limit_exceeded: {exc.limit_name}"
        except ProtectedFileViolation as exc:
            record_trace_event(
                store,
                run_id,
                {
                    "stage": current_stage,
                    "attempt": 1,
                    "event": "gate_result",
                    "status": "error",
                    "error_code": "protected_file_violation",
                },
                redactor=redactor,
            )
            store.update_run(
                run_id,
                status="failed",
                next_stage=None,
                error_code="protected_file_violation",
            )
            stage_outcome = "fail" if stage_started else None
            run_status = "failed"
            next_stage_value = None
            exit_code = 1
            record_run_outcome = "failed"
            gate_results.append({"stage": current_stage, "status": "protected_file_violation"})
            error_message = f"protected_file_violation: {exc}"
        except ModelOutputInvalid as exc:
            error_code = exc.error_code or "model_output_invalid"
            record_trace_event(
                store,
                run_id,
                {
                    "stage": current_stage,
                    "attempt": 1,
                    "event": "gate_result",
                    "status": "fail",
                    "error_code": error_code,
                },
                redactor=redactor,
            )
            store.update_run(
                run_id,
                status="failed",
                next_stage=None,
                error_code=error_code,
            )
            stage_outcome = "fail" if stage_started else None
            run_status = "failed"
            next_stage_value = None
            exit_code = 1
            record_run_outcome = "failed"
            gate_results.append({"stage": current_stage, "status": error_code})
            error_message = str(exc)
        except ModelUnavailableError as exc:
            record_trace_event(
                store,
                run_id,
                {
                    "stage": current_stage,
                    "attempt": 1,
                    "event": "gate_result",
                    "status": "error",
                    "error_code": "model_unavailable",
                },
                redactor=redactor,
            )
            store.update_run(
                run_id,
                status="failed",
                next_stage=None,
                error_code="model_unavailable",
            )
            stage_outcome = "error" if stage_started else None
            run_status = "failed"
            next_stage_value = None
            exit_code = 1
            record_run_outcome = "failed"
            gate_results.append({"stage": current_stage, "status": "model_unavailable"})
            error_message = f"model unavailable: {exc}"
        except ModelAdapterError as exc:
            record_trace_event(
                store,
                run_id,
                {
                    "stage": current_stage,
                    "attempt": 1,
                    "event": "gate_result",
                    "status": "error",
                    "error_code": "adapter_error",
                },
                redactor=redactor,
            )
            store.update_run(
                run_id,
                status="failed",
                next_stage=None,
                error_code="adapter_error",
            )
            stage_outcome = "error" if stage_started else None
            run_status = "failed"
            next_stage_value = None
            exit_code = 1
            record_run_outcome = "failed"
            gate_results.append({"stage": current_stage, "status": "adapter_error"})
            error_message = f"model adapter error: {exc}"
        except ReleaseTargetUnavailable as exc:
            record_trace_event(
                store,
                run_id,
                {
                    "stage": current_stage,
                    "attempt": 1,
                    "event": "gate_result",
                    "status": "error",
                    "error_code": "target_unavailable",
                },
                redactor=redactor,
            )
            store.update_run(
                run_id,
                status="failed",
                next_stage=None,
                error_code="target_unavailable",
            )
            stage_outcome = "error" if stage_started else None
            run_status = "failed"
            next_stage_value = None
            exit_code = 1
            record_run_outcome = "failed"
            gate_results.append({"stage": current_stage, "status": "target_unavailable"})
            error_message = f"target_unavailable: {exc}"
        except Exception as exc:
            try:
                store.update_run(
                    run_id,
                    status="failed",
                    next_stage=None,
                    error_code="internal_error",
                )
            except Exception:
                pass
            try:
                record_trace_event(
                    store,
                    run_id,
                    {
                        "stage": current_stage,
                        "attempt": 1,
                        "event": "gate_result",
                        "status": "error",
                        "error_code": "internal_error",
                    },
                    redactor=redactor,
                )
            except Exception:
                pass
            stage_outcome = "error" if stage_started else None
            run_status = "failed"
            next_stage_value = None
            exit_code = 1
            record_run_outcome = "failed"
            gate_results.append({"stage": current_stage, "status": "error"})
            error_message = f"internal error: {exc}"
        finally:
            if stage_started and stage_outcome is not None:
                try:
                    finish_current_stage(stage_outcome)
                except Exception as exc:
                    finalization_errors.append(f"finish_stage failed: {exc}")
            total_wall = base_wall + limits.active_wall_clock()
            if not metrics_finalized:
                if record_run_outcome is not None:
                    try:
                        metrics.record_run(config.model_mode, record_run_outcome, total_wall)
                    except Exception as exc:
                        finalization_errors.append(f"record_run failed: {exc}")
            try:
                write_trace_jsonl(run_dir, store, run_id, redactor=redactor)
            except Exception as exc:
                finalization_errors.append(f"write_trace_jsonl failed: {exc}")
            if not metrics_finalized:
                try:
                    merge_metrics_files(
                        run_dir,
                        new_metrics=metrics,
                        status=run_status,
                        wall_clock_s=total_wall,
                        gate_results=gate_results,
                        redactor=redactor,
                        run_id=run_id,
                        mode=config.model_mode,
                        factory_version=FACTORY_VERSION,
                        clear_run_outcomes=(run_status == "running"),
                        manual_edits=manual_edits_count,
                    )
                except Exception as exc:
                    finalization_errors.append(f"merge_metrics_files failed: {exc}")
            try:
                write_run_economics(run_dir, store, run_id, redactor)
            except Exception as exc:
                economics_warnings.append(f"economics report failed: {exc}")
            else:
                warning = export_run_metrics(run_dir, redactor=redactor)
                if warning is not None:
                    economics_warnings.append(warning)

        if finalization_errors:
            exit_code = 1
            message = "; ".join(finalization_errors)
            if error_message is None:
                error_message = f"run finalization failed: {message}"
            else:
                error_message = f"{error_message}; run finalization failed: {message}"

        summary = [f"run_id: {run_id}", f"status: {run_status}"]
        if next_stage_value is not None:
            summary.append(f"next_stage: {next_stage_value}")
        if run_status == "completed":
            summary.append(f"workspace: workspace/{spec.service_name}")
            summary.append(f"build_manifest: artifacts/builder/{ARTIFACT_BUILD_MANIFEST}.json")
            summary.append(
                f"verification_report: artifacts/verifier_repair/"
                f"{ARTIFACT_VERIFICATION_REPORT}.json"
            )
            summary.append(
                f"release_evidence: artifacts/release_verify/{ARTIFACT_RELEASE_EVIDENCE}.json"
            )
        if report_written:
            summary.append("report: report.json")
            summary.append("report_md: report.md")
        for line in summary:
            print(redactor.redact_text(line), file=out_stream)
        if error_message is not None:
            print(redactor.redact_text(f"error: {error_message}"), file=err_stream)
        for warning in economics_warnings:
            print(redactor.redact_text(f"warning: {warning}"), file=err_stream)
        return exit_code
    finally:
        if store is not None:
            store.close()


__all__ = ["ResumeStateError", "resume_run", "validate_resume_inputs"]
