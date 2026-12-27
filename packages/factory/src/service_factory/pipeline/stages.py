"""Spec gate stage orchestration and validation run lifecycle."""

from __future__ import annotations

import json
import re
import secrets
import sys
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TextIO

import yaml
from factory_harness.economics.recorder import bind_economics
from factory_harness.faults import bind_fault_controller
from factory_harness.limits import LimitExceeded, LimitTracker
from factory_harness.metrics.export import write_metrics_files
from factory_harness.metrics.registry import HarnessMetrics
from factory_harness.model import (
    ModelAdapter,
    ModelAdapterError,
    ModelOutputInvalid,
    ModelUnavailableError,
)
from factory_harness.redaction import Redactor
from factory_harness.runner import BaselineRunner
from factory_harness.stage_config import StageConfig
from factory_harness.state.artifacts import ArtifactStore
from factory_harness.state.envelope import utc_now
from factory_harness.state.store import RunStore
from factory_harness.trace import record_trace_event, write_trace_jsonl
from factory_harness.version import FACTORY_VERSION

from service_factory.config import (
    FactoryConfig,
    make_config_redactor,
    make_model_adapter,
    validate_scripted_scenario,
)
from service_factory.economics import write_run_economics
from service_factory.golden_path.manifest import GoldenPathManifest, load_template_manifest
from service_factory.metrics_export import export_run_metrics
from service_factory.pipeline.artifacts import (
    ARTIFACT_DOD_PREVIEW,
    ARTIFACT_NORMALIZED_SPEC,
    ARTIFACT_PLAN,
    ARTIFACT_VALIDATION_VERDICT,
)
from service_factory.pipeline.configs import load_stage_configs
from service_factory.pipeline.transitions import (
    transition_after_planner,
    transition_after_spec_gate,
)
from service_factory.planner.planner import run_planner
from service_factory.spec.deterministic import run_deterministic_validation
from service_factory.spec.models import (
    NormalizedSpec,
    ValidationVerdict,
    verdict_from_deterministic,
)
from service_factory.spec.semantic import run_semantic_review

_DNS_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_STAGE = "spec_gate"


@dataclass(frozen=True)
class StageOutcome:
    """Terminal result of the spec gate stage body."""

    stage_outcome: str
    run_status: str
    exit_code: int
    verdict: ValidationVerdict
    normalized_spec: NormalizedSpec | None = None


def derive_service_name(spec_folder: Path) -> str:
    """Returns the spec service name when it is a valid DNS label, else ``spec``."""
    try:
        loaded = yaml.safe_load((Path(spec_folder) / "spec.yaml").read_text(encoding="utf-8"))
    except OSError, UnicodeDecodeError, yaml.YAMLError:
        return "spec"
    if not isinstance(loaded, dict):
        return "spec"
    service = loaded.get("service")
    if not isinstance(service, dict):
        return "spec"
    name = service.get("name")
    if isinstance(name, str) and _DNS_LABEL_RE.fullmatch(name):
        return name
    return "spec"


def estimate_context_tokens(spec_folder: Path) -> int:
    """Deterministic context-size estimate: total spec folder characters // 4."""
    total_chars = 0
    for path in sorted(Path(spec_folder).rglob("*")):
        if not path.is_file():
            continue
        try:
            total_chars += len(path.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            continue
    return total_chars // 4


def _new_run_id(runs_dir: Path, service_name: str) -> str:
    while True:
        timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        run_id = f"{timestamp}-{service_name}-{secrets.token_hex(3)}"
        if not (runs_dir / run_id).exists():
            return run_id


def _safe_run_config(config: FactoryConfig) -> dict[str, Any]:
    """Non-secret run configuration subset persisted in the RunStore."""
    snapshot: dict[str, Any] = {
        "model_mode": config.model_mode,
        "scenario": config.scenario,
        "limits": config.limits.model_dump(mode="json"),
        "factory_version": FACTORY_VERSION,
    }
    if config.model_mode == "live" and config.model_alias and not config.routing_configured:
        snapshot["model_provider"] = config.model_provider
        snapshot["model_alias"] = config.model_alias
    if config.routing_configured:
        snapshot["routing"] = config.routing_snapshot()
    return snapshot


def run_spec_gate_body(
    *,
    spec_folder: Path,
    store: RunStore,
    run_id: str,
    runner: BaselineRunner,
    adapter: ModelAdapter,
    adapter_name: str,
    scenario: str,
    model_alias: str,
    limits: LimitTracker,
    metrics: HarnessMetrics,
    stage_config: StageConfig,
    manifest: GoldenPathManifest,
    redactor: Redactor,
) -> StageOutcome:
    """Runs deterministic validation, semantic review and artifact commits."""
    stage = stage_config.limits.stage
    result = run_deterministic_validation(spec_folder, manifest)
    record_trace_event(
        store,
        run_id,
        {
            "stage": stage,
            "attempt": 1,
            "event": "gate_result",
            "status": "fail" if result.errors else "pass",
            "payload_digest": result.spec_digest or None,
        },
        redactor=redactor,
    )

    if result.errors:
        verdict = verdict_from_deterministic(result)
        runner.commit_artifacts(
            stage,
            [(ARTIFACT_VALIDATION_VERDICT, verdict.model_dump(mode="json"))],
            counters=limits.counters(stage),
            model_call_index=0,
        )
        store.update_run(
            run_id,
            status="rejected_spec",
            next_stage=None,
            spec_digest=result.spec_digest,
        )
        return StageOutcome(
            stage_outcome="rejected",
            run_status="rejected_spec",
            exit_code=1,
            verdict=verdict,
        )

    assert result.spec is not None
    findings = run_semantic_review(
        Path(spec_folder),
        result.spec,
        store=store,
        run_id=run_id,
        adapter=adapter,
        adapter_name=adapter_name,
        scenario=scenario,
        limits=limits,
        metrics=metrics,
        stage_config=stage_config,
        model_alias=model_alias,
        redactor=redactor,
    )
    verdict = verdict_from_deterministic(result, findings)
    latest_index = runner.latest_model_call_index(stage)

    if verdict.status == "rejected":
        runner.commit_artifacts(
            stage,
            [(ARTIFACT_VALIDATION_VERDICT, verdict.model_dump(mode="json"))],
            counters=limits.counters(stage),
            model_call_index=latest_index,
        )
        store.update_run(
            run_id,
            status="rejected_spec",
            next_stage=None,
            spec_digest=result.spec_digest,
        )
        return StageOutcome(
            stage_outcome="rejected",
            run_status="rejected_spec",
            exit_code=1,
            verdict=verdict,
        )

    runner.commit_artifacts(
        stage,
        [
            (ARTIFACT_VALIDATION_VERDICT, verdict.model_dump(mode="json")),
            (ARTIFACT_NORMALIZED_SPEC, result.spec.model_dump(mode="json")),
        ],
        counters=limits.counters(stage),
        model_call_index=latest_index,
    )
    store.update_run(
        run_id,
        status="completed",
        next_stage="planner",
        spec_digest=result.spec_digest,
    )
    return StageOutcome(
        stage_outcome="pass",
        run_status="completed",
        exit_code=0,
        verdict=verdict,
        normalized_spec=result.spec,
    )


def _summary_status(outcome: StageOutcome | None, run_status: str) -> str:
    if outcome is not None:
        return outcome.stage_outcome
    if run_status == "rejected_spec":
        return "rejected"
    if run_status == "limit_exceeded":
        return "limit_exceeded"
    return "failed"


def run_validate(
    spec_folder: str | Path,
    *,
    config: FactoryConfig,
    out: TextIO | None = None,
    err: TextIO | None = None,
) -> int:
    """Runs ``factory validate`` end to end and returns the CLI exit code."""
    out_stream = out if out is not None else sys.stdout
    err_stream = err if err is not None else sys.stderr
    redactor = make_config_redactor(config)

    folder = Path(spec_folder)
    if not folder.is_dir():
        print(
            redactor.redact_text(f"error: spec folder not found or not a directory: {spec_folder}"),
            file=err_stream,
        )
        return 2

    try:
        validate_scripted_scenario(config)
        adapter, adapter_name = make_model_adapter(config)
    except Exception as exc:
        print(redactor.redact_text(f"error: {exc}"), file=err_stream)
        return 2

    try:
        stage_configs = load_stage_configs(config.limits)
        spec_cfg = stage_configs[_STAGE]
        stage = spec_cfg.limits.stage
    except Exception as exc:
        print(redactor.redact_text(f"error: {exc}"), file=err_stream)
        return 2

    service_name = derive_service_name(folder)
    runs_dir = Path(config.runs_dir)
    runs_dir.mkdir(parents=True, exist_ok=True)
    run_id = _new_run_id(runs_dir, service_name)
    run_dir = runs_dir / run_id
    run_dir.mkdir(parents=True, exist_ok=False)

    store = RunStore(run_dir / "state.sqlite3")
    finalization_errors: list[str] = []
    economics_warnings: list[str] = []
    try:
        store.create_run(
            run_id,
            service_name,
            config.model_mode,
            FACTORY_VERSION,
            status="running",
            next_stage=_STAGE,
            config=redactor.redact_value(_safe_run_config(config)),
        )

        metrics = HarnessMetrics()
        adapter = bind_economics(adapter, store=store, run_id=run_id, redactor=redactor)
        bind_fault_controller(
            adapter,
            store=store,
            run_id=run_id,
            redactor=redactor,
            metrics=metrics,
        )
        limits = LimitTracker(config.limits)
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

        stage_started = False
        stage_started_at = 0.0
        stage_outcome: str | None = None
        outcome: StageOutcome | None = None
        verdict: ValidationVerdict | None = None
        run_status = "failed"
        exit_code = 1
        error_message: str | None = None
        gate_results: list[dict[str, Any]] = []

        try:
            manifest = load_template_manifest()
            stage_started_at = time.monotonic()
            runner.start_stage(spec_cfg)
            metrics.ensure_model_families(_STAGE, adapter_name)
            stage_started = True
            selected = estimate_context_tokens(folder)
            available = (
                spec_cfg.limits.max_tokens
                if spec_cfg.limits.max_tokens is not None
                else config.limits.max_tokens
            )
            metrics.record_context_selection(stage, selected=selected, available=available)

            outcome = run_spec_gate_body(
                spec_folder=folder,
                store=store,
                run_id=run_id,
                runner=runner,
                adapter=adapter,
                adapter_name=adapter_name,
                scenario=config.scenario,
                model_alias=config.model_alias_for_stage(_STAGE),
                limits=limits,
                metrics=metrics,
                stage_config=spec_cfg,
                manifest=manifest,
                redactor=redactor,
            )
            verdict = outcome.verdict
            stage_outcome = outcome.stage_outcome
            run_status = outcome.run_status
            exit_code = outcome.exit_code
            gate_results.append({"stage": stage, "status": stage_outcome})
        except LimitExceeded as exc:
            metrics.record_limit_hit(exc.limit_name)
            record_trace_event(
                store,
                run_id,
                {
                    "stage": stage,
                    "attempt": 1,
                    "event": "limit",
                    "status": "limit_exceeded",
                    "error_code": "limit_exceeded",
                },
                redactor=redactor,
            )
            store.update_run(run_id, status="limit_exceeded", error_code="limit_exceeded")
            stage_outcome = "limit_exceeded" if stage_started else None
            run_status = "limit_exceeded"
            exit_code = 1
            gate_results.append({"stage": stage, "status": "limit_exceeded"})
            error_message = f"limit exceeded: {exc.limit_name}"
        except ModelUnavailableError as exc:
            record_trace_event(
                store,
                run_id,
                {
                    "stage": stage,
                    "attempt": 1,
                    "event": "gate_result",
                    "status": "model_unavailable",
                    "error_code": "model_unavailable",
                },
                redactor=redactor,
            )
            store.update_run(run_id, status="failed", error_code="model_unavailable")
            stage_outcome = "error" if stage_started else None
            run_status = "failed"
            exit_code = 1
            gate_results.append({"stage": stage, "status": "model_unavailable"})
            error_message = f"model unavailable: {exc}"
        except ModelAdapterError as exc:
            record_trace_event(
                store,
                run_id,
                {
                    "stage": stage,
                    "attempt": 1,
                    "event": "gate_result",
                    "status": "adapter_error",
                    "error_code": "adapter_error",
                },
                redactor=redactor,
            )
            store.update_run(run_id, status="failed", error_code="adapter_error")
            stage_outcome = "error" if stage_started else None
            run_status = "failed"
            exit_code = 1
            gate_results.append({"stage": stage, "status": "adapter_error"})
            error_message = f"model adapter error: {exc}"
        except Exception as exc:
            try:
                store.update_run(run_id, status="failed", error_code="internal_error")
            except Exception:
                pass
            try:
                record_trace_event(
                    store,
                    run_id,
                    {
                        "stage": stage,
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
            exit_code = 1
            gate_results.append({"stage": stage, "status": "error"})
            error_message = f"internal error: {exc}"
        finally:
            if stage_started and stage_outcome is not None:
                try:
                    runner.finish_stage(
                        stage,
                        stage_outcome,
                        time.monotonic() - stage_started_at,
                    )
                except Exception as exc:
                    finalization_errors.append(f"finish_stage failed: {exc}")
            try:
                metrics.record_run(config.model_mode, run_status, limits.active_wall_clock())
            except Exception as exc:
                finalization_errors.append(f"record_run failed: {exc}")
            try:
                write_trace_jsonl(run_dir, store, run_id, redactor=redactor)
            except Exception as exc:
                finalization_errors.append(f"write_trace_jsonl failed: {exc}")
            try:
                write_metrics_files(
                    run_dir,
                    run_id=run_id,
                    mode=config.model_mode,
                    factory_version=FACTORY_VERSION,
                    status=run_status,
                    metrics=metrics,
                    wall_clock_s=limits.active_wall_clock(),
                    gate_results=gate_results,
                    redactor=redactor,
                )
            except Exception as exc:
                finalization_errors.append(f"write_metrics_files failed: {exc}")
            try:
                write_run_economics(run_dir, store, run_id, redactor)
            except Exception as exc:
                economics_warnings.append(f"economics report failed: {exc}")
            else:
                warning = export_run_metrics(run_dir, redactor=redactor)
                if warning is not None:
                    economics_warnings.append(warning)
    finally:
        store.close()

    if finalization_errors:
        exit_code = 1
        message = "; ".join(finalization_errors)
        if error_message is None:
            error_message = f"run finalization failed: {message}"
        else:
            error_message = f"{error_message}; run finalization failed: {message}"

    errors_count = len(verdict.errors) if verdict is not None else 0
    summary = [
        f"run_id: {run_id}",
        f"status: {_summary_status(outcome, run_status)}",
        f"errors: {errors_count}",
    ]
    for line in summary:
        print(redactor.redact_text(line), file=out_stream)
    if verdict is not None:
        for finding in verdict.errors:
            detail = f"{finding.code} {finding.location} {finding.message}"
            if finding.feature:
                detail += f" feature={finding.feature}"
            print(redactor.redact_text(detail), file=err_stream)
    if error_message is not None:
        print(redactor.redact_text(f"error: {error_message}"), file=err_stream)
    for warning in economics_warnings:
        print(redactor.redact_text(f"warning: {warning}"), file=err_stream)
    return exit_code


def run_pipeline(
    spec_folder: str | Path,
    *,
    config: FactoryConfig,
    out: TextIO | None = None,
    err: TextIO | None = None,
) -> int:
    """Runs ``factory run`` end to end (spec_gate -> planner) and returns exit code."""
    out_stream = out if out is not None else sys.stdout
    err_stream = err if err is not None else sys.stderr
    redactor = make_config_redactor(config)

    folder = Path(spec_folder)
    if not folder.is_dir():
        print(
            redactor.redact_text(f"error: spec folder not found or not a directory: {spec_folder}"),
            file=err_stream,
        )
        return 2

    try:
        validate_scripted_scenario(config)
        adapter, adapter_name = make_model_adapter(config)
    except Exception as exc:
        print(redactor.redact_text(f"error: {exc}"), file=err_stream)
        return 2

    try:
        stage_configs = load_stage_configs(config.limits)
        spec_cfg = stage_configs[_STAGE]
        planner_cfg = stage_configs["planner"]
        human_cfg = stage_configs["human_gate"]
    except Exception as exc:
        print(redactor.redact_text(f"error: {exc}"), file=err_stream)
        return 2

    service_name = derive_service_name(folder)
    runs_dir = Path(config.runs_dir)
    runs_dir.mkdir(parents=True, exist_ok=True)
    run_id = _new_run_id(runs_dir, service_name)
    run_dir = runs_dir / run_id
    run_dir.mkdir(parents=True, exist_ok=False)

    store = RunStore(run_dir / "state.sqlite3")
    finalization_errors: list[str] = []
    economics_warnings: list[str] = []
    try:
        store.create_run(
            run_id,
            service_name,
            config.model_mode,
            FACTORY_VERSION,
            status="running",
            next_stage=_STAGE,
            config=redactor.redact_value(_safe_run_config(config)),
        )

        metrics = HarnessMetrics()
        adapter = bind_economics(adapter, store=store, run_id=run_id, redactor=redactor)
        bind_fault_controller(
            adapter,
            store=store,
            run_id=run_id,
            redactor=redactor,
            metrics=metrics,
        )
        limits = LimitTracker(config.limits)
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

        current_stage = _STAGE
        stage_started = False
        stage_started_at = 0.0
        stage_outcome: str | None = None
        outcome: StageOutcome | None = None
        verdict: ValidationVerdict | None = None
        run_status = "failed"
        next_stage_value: str | None = None
        exit_code = 1
        error_message: str | None = None
        gate_results: list[dict[str, Any]] = []
        record_run_outcome: str | None = None

        def finish_current_stage(outcome_value: str) -> None:
            nonlocal stage_started, stage_outcome
            if stage_started:
                runner.finish_stage(
                    current_stage,
                    outcome_value,
                    time.monotonic() - stage_started_at,
                )
                stage_started = False
                stage_outcome = outcome_value

        try:
            manifest = load_template_manifest()

            stage_started_at = time.monotonic()
            runner.start_stage(spec_cfg)
            metrics.ensure_model_families(_STAGE, adapter_name)
            stage_started = True
            selected = estimate_context_tokens(folder)
            available = (
                spec_cfg.limits.max_tokens
                if spec_cfg.limits.max_tokens is not None
                else config.limits.max_tokens
            )
            metrics.record_context_selection(current_stage, selected=selected, available=available)

            outcome = run_spec_gate_body(
                spec_folder=folder,
                store=store,
                run_id=run_id,
                runner=runner,
                adapter=adapter,
                adapter_name=adapter_name,
                scenario=config.scenario,
                model_alias=config.model_alias_for_stage(_STAGE),
                limits=limits,
                metrics=metrics,
                stage_config=spec_cfg,
                manifest=manifest,
                redactor=redactor,
            )
            verdict = outcome.verdict
            gate_results.append({"stage": current_stage, "status": outcome.stage_outcome})
            finish_current_stage(outcome.stage_outcome)

            if outcome.stage_outcome != "pass":
                spec_transition = transition_after_spec_gate(rejected=True)
                store.update_run(
                    run_id,
                    status=spec_transition.status,
                    next_stage=spec_transition.next_stage,
                )
                run_status = spec_transition.status
                next_stage_value = spec_transition.next_stage
                exit_code = outcome.exit_code
                record_run_outcome = spec_transition.status
            else:
                normalized_spec = outcome.normalized_spec
                assert normalized_spec is not None
                spec_transition = transition_after_spec_gate(rejected=False)
                store.update_run(
                    run_id,
                    status=spec_transition.status,
                    next_stage=spec_transition.next_stage,
                )
                run_status = spec_transition.status
                next_stage_value = spec_transition.next_stage

                current_stage = "planner"
                stage_started_at = time.monotonic()
                # Clear the previous stage outcome before planner begins so an
                # unexpected exception (including BaseException) in planner cannot
                # finalize it with spec_gate's stale "pass" outcome.
                stage_outcome = None
                runner.start_stage(planner_cfg)
                metrics.ensure_model_families("planner", adapter_name)
                stage_started = True
                selected_tokens = len(normalized_spec.model_dump_json()) // 4
                available_tokens = (
                    planner_cfg.limits.max_tokens
                    if planner_cfg.limits.max_tokens is not None
                    else config.limits.max_tokens
                )
                metrics.record_context_selection(
                    current_stage,
                    selected=selected_tokens,
                    available=available_tokens,
                )

                planner_result = run_planner(
                    normalized_spec,
                    store=store,
                    run_id=run_id,
                    adapter=adapter,
                    adapter_name=adapter_name,
                    scenario=config.scenario,
                    limits=limits,
                    metrics=metrics,
                    stage_config=planner_cfg,
                    model_alias=config.model_alias_for_stage("planner"),
                    manifest=manifest,
                    redactor=redactor,
                )
                runner.commit_artifacts(
                    current_stage,
                    [
                        (ARTIFACT_PLAN, planner_result.plan.model_dump(mode="json")),
                        (
                            ARTIFACT_DOD_PREVIEW,
                            planner_result.dod_preview.model_dump(mode="json"),
                        ),
                    ],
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

                # Planner success pauses at the non-LLM human gate. The run exits
                # without further model or side-effectful tool calls until a
                # digest-bound human approval is recorded by the approval CLI.
                planner_transition = transition_after_planner(failed=False)
                current_stage = "human_gate"
                stage_started_at = time.monotonic()
                stage_outcome = None
                runner.start_stage(human_cfg, model_stage=False)
                stage_started = True

                paused_at = utc_now()
                raw_run_config = json.loads(store.get_run(run_id)["config_json"])
                run_config = raw_run_config if isinstance(raw_run_config, dict) else {}
                run_config["paused_at"] = paused_at
                store.update_run(
                    run_id,
                    status=planner_transition.status,
                    next_stage=planner_transition.next_stage,
                    config=run_config,
                )
                run_status = planner_transition.status
                next_stage_value = planner_transition.next_stage

                record_trace_event(
                    store,
                    run_id,
                    {
                        "stage": current_stage,
                        "attempt": 1,
                        "event": "transition",
                        "status": planner_transition.status,
                    },
                    redactor=redactor,
                )
                runner.commit_artifacts(
                    current_stage,
                    [],
                    counters=limits.counters(current_stage),
                    model_call_index=0,
                    step="paused_for_approval",
                )
                metrics.set_human_gate_pause_duration(0.0)
                gate_results.append({"stage": current_stage, "status": planner_transition.status})
                finish_current_stage("pass")

                # Intentionally omit record_run here: a paused run is non-terminal
                # until a human approval or rejection is recorded through the CLI.
                exit_code = 0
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
            next_stage_value = None
            stage_outcome = "limit_exceeded" if stage_started else None
            run_status = "limit_exceeded"
            exit_code = 1
            record_run_outcome = "limit_exceeded"
            gate_results.append({"stage": current_stage, "status": "limit_exceeded"})
            error_message = f"limit exceeded: {exc.limit_name}"
        except ModelOutputInvalid as exc:
            error_code = exc.error_code or "model_output_invalid"
            record_trace_event(
                store,
                run_id,
                {
                    "stage": current_stage,
                    "attempt": 1,
                    "event": "gate_result",
                    "status": "plan_failed",
                    "error_code": error_code,
                },
                redactor=redactor,
            )
            planner_transition = transition_after_planner(failed=True)
            store.update_run(
                run_id,
                status=planner_transition.status,
                next_stage=planner_transition.next_stage,
                error_code=error_code,
            )
            next_stage_value = planner_transition.next_stage
            stage_outcome = "fail" if stage_started else None
            run_status = planner_transition.status
            exit_code = 1
            record_run_outcome = planner_transition.status
            gate_results.append({"stage": current_stage, "status": "plan_failed"})
            error_message = str(exc)
        except ModelUnavailableError as exc:
            record_trace_event(
                store,
                run_id,
                {
                    "stage": current_stage,
                    "attempt": 1,
                    "event": "gate_result",
                    "status": "model_unavailable",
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
            next_stage_value = None
            stage_outcome = "error" if stage_started else None
            run_status = "failed"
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
                    "status": "adapter_error",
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
            next_stage_value = None
            stage_outcome = "error" if stage_started else None
            run_status = "failed"
            exit_code = 1
            record_run_outcome = "failed"
            gate_results.append({"stage": current_stage, "status": "adapter_error"})
            error_message = f"model adapter error: {exc}"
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
            next_stage_value = None
            stage_outcome = "error" if stage_started else None
            run_status = "failed"
            exit_code = 1
            record_run_outcome = "failed"
            gate_results.append({"stage": current_stage, "status": "error"})
            error_message = f"internal error: {exc}"
        finally:
            if stage_started and stage_outcome is not None:
                try:
                    runner.finish_stage(
                        current_stage,
                        stage_outcome,
                        time.monotonic() - stage_started_at,
                    )
                except Exception as exc:
                    finalization_errors.append(f"finish_stage failed: {exc}")
            if record_run_outcome is not None:
                try:
                    metrics.record_run(
                        config.model_mode,
                        record_run_outcome,
                        limits.active_wall_clock(),
                    )
                except Exception as exc:
                    finalization_errors.append(f"record_run failed: {exc}")
            try:
                write_trace_jsonl(run_dir, store, run_id, redactor=redactor)
            except Exception as exc:
                finalization_errors.append(f"write_trace_jsonl failed: {exc}")
            try:
                write_metrics_files(
                    run_dir,
                    run_id=run_id,
                    mode=config.model_mode,
                    factory_version=FACTORY_VERSION,
                    status=run_status,
                    metrics=metrics,
                    wall_clock_s=limits.active_wall_clock(),
                    gate_results=gate_results,
                    redactor=redactor,
                )
            except Exception as exc:
                finalization_errors.append(f"write_metrics_files failed: {exc}")
            try:
                write_run_economics(run_dir, store, run_id, redactor)
            except Exception as exc:
                economics_warnings.append(f"economics report failed: {exc}")
            else:
                warning = export_run_metrics(run_dir, redactor=redactor)
                if warning is not None:
                    economics_warnings.append(warning)
    finally:
        store.close()

    if finalization_errors:
        exit_code = 1
        message = "; ".join(finalization_errors)
        if error_message is None:
            error_message = f"run finalization failed: {message}"
        else:
            error_message = f"{error_message}; run finalization failed: {message}"

    errors_count = len(verdict.errors) if verdict is not None else 0
    summary = [
        f"run_id: {run_id}",
        f"status: {run_status}",
    ]
    if next_stage_value is not None:
        summary.append(f"next_stage: {next_stage_value}")
    if verdict is not None:
        summary.append(f"errors: {errors_count}")
    for line in summary:
        print(redactor.redact_text(line), file=out_stream)
    if verdict is not None:
        for finding in verdict.errors:
            detail = f"{finding.code} {finding.location} {finding.message}"
            if finding.feature:
                detail += f" feature={finding.feature}"
            print(redactor.redact_text(detail), file=err_stream)
    if error_message is not None:
        print(redactor.redact_text(f"error: {error_message}"), file=err_stream)
    for warning in economics_warnings:
        print(redactor.redact_text(f"warning: {warning}"), file=err_stream)
    return exit_code


__all__ = [
    "StageOutcome",
    "derive_service_name",
    "estimate_context_tokens",
    "run_pipeline",
    "run_spec_gate_body",
    "run_validate",
]
