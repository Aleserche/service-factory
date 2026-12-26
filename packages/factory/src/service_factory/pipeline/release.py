"""Deterministic release_verify stage: calls the configured ReleaseTarget port only."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from factory_harness.limits import LimitExceeded, LimitTracker
from factory_harness.redaction import Redactor

from service_factory.config import FactoryConfig
from service_factory.gates.evidence import GateEvidence
from service_factory.gates.reporter import build_release_gates, gate_evidence_is_valid
from service_factory.release import (
    BuildImageResult,
    DeployResult,
    ObservabilityResult,
    ReadyResult,
    ReleaseEvidence,
    ReleaseTarget,
    ReleaseTargetUnavailable,
    SmokeResult,
)
from service_factory.release.local import LocalTarget
from service_factory.spec.models import NormalizedSpec


@dataclass(frozen=True)
class ReleaseStageResult:
    """ReleaseEvidence plus the G6-G9 gate records derived from it."""

    evidence: ReleaseEvidence
    gates: list[GateEvidence]


def make_release_target(
    *,
    config: FactoryConfig,
    workspace: Path,
    run_dir: Path,
    run_id: str,
    spec: NormalizedSpec,
    limits: LimitTracker,
    redactor: Redactor,
) -> ReleaseTarget:
    """Builds the configured ReleaseTarget; LocalTarget is the offline E02 target."""

    if config.target_kind == "local":
        return LocalTarget(
            workspace=workspace,
            run_dir=run_dir,
            run_id=run_id,
            spec=spec,
            limits=limits,
            redactor=redactor,
        )
    if config.target_kind == "kubernetes":
        from service_factory.release.kubernetes import KubernetesTarget

        return KubernetesTarget(
            config=config,
            workspace=workspace,
            run_dir=run_dir,
            run_id=run_id,
            spec=spec,
            limits=limits,
            redactor=redactor,
        )
    raise ReleaseTargetUnavailable(f"unsupported FACTORY_TARGET: {config.target_kind}")


def _failed_build(error: Exception) -> BuildImageResult:
    return BuildImageResult(
        ok=False,
        exit_code=1,
        command="",
        facts={"build_ok": False, "error": f"build_image failed: {type(error).__name__}"},
    )


def _failed_deploy(error: Exception, target_kind: str) -> DeployResult:
    return DeployResult(
        ok=False,
        target_kind="kubernetes" if target_kind == "kubernetes" else "local",
        exit_code=1,
        command="",
        facts={"deploy_ok": False, "error": f"deploy failed: {type(error).__name__}"},
    )


def _failed_ready(error: Exception) -> ReadyResult:
    return ReadyResult(
        ok=False,
        exit_code=1,
        command="",
        facts={"healthy": False, "error": f"wait_ready failed: {type(error).__name__}"},
    )


def _failed_smoke(error: Exception, target_kind: str) -> SmokeResult:
    return SmokeResult(
        ok=False,
        run_marker="unavailable",
        checks=[],
        exit_code=1,
        command="",
        facts={
            "target_kind": "kubernetes" if target_kind == "kubernetes" else "local",
            "all_passed": False,
            "error": f"smoke failed: {type(error).__name__}",
        },
    )


def _failed_observability(error: Exception, target_kind: str) -> ObservabilityResult:
    return ObservabilityResult(
        ok=False,
        exit_code=1,
        command="",
        facts={
            "target_kind": "kubernetes" if target_kind == "kubernetes" else "local",
            "required_series_present": False,
            "error": f"observability_check failed: {type(error).__name__}",
        },
    )


def unavailable_release_result(
    *,
    spec: NormalizedSpec,
    target_kind: str,
    message: str,
    redactor: Redactor,
) -> ReleaseStageResult:
    """Builds a failed ReleaseStageResult so dod_report still writes a failed RunReport."""

    evidence = ReleaseEvidence(
        service_name=spec.service_name,
        spec_digest=spec.spec_digest,
        target_kind="kubernetes" if target_kind == "kubernetes" else "local",
        status="fail",
        build=BuildImageResult(
            ok=False,
            exit_code=1,
            command="",
            facts={"build_ok": False, "error": f"target_unavailable: {message}"},
        ),
    )
    gates = build_release_gates(evidence, spec=spec, redactor=redactor)
    return ReleaseStageResult(evidence=evidence, gates=gates)


def run_release_stage(
    *,
    workspace: Path,
    run_dir: Path,
    run_id: str,
    spec: NormalizedSpec,
    target: ReleaseTarget,
    redactor: Redactor,
    limits: LimitTracker | None = None,
) -> ReleaseStageResult:
    """Calls build_image, deploy, wait_ready, smoke, observability_check in order."""

    target_kind = target.target_kind
    try:
        build = target.build_image()
    except LimitExceeded:
        raise
    except Exception as exc:
        build = _failed_build(exc)

    deploy: DeployResult | None = None
    ready: ReadyResult | None = None
    smoke: SmokeResult | None = None
    observability: ObservabilityResult | None = None
    if build.ok:
        try:
            deploy = target.deploy(build)
        except LimitExceeded:
            raise
        except Exception as exc:
            deploy = _failed_deploy(exc, target_kind)
    if build.ok and deploy is not None and deploy.ok:
        try:
            ready = target.wait_ready(build, deploy)
        except LimitExceeded:
            raise
        except Exception as exc:
            ready = _failed_ready(exc)
    if build.ok and deploy is not None and deploy.ok and ready is not None and ready.ok:
        try:
            smoke = target.smoke(build, ready)
        except LimitExceeded:
            raise
        except Exception as exc:
            smoke = _failed_smoke(exc, target_kind)
    if (
        build.ok
        and deploy is not None
        and deploy.ok
        and ready is not None
        and ready.ok
        and smoke is not None
        and smoke.ok
    ):
        try:
            observability = target.observability_check(build, ready, smoke)
        except LimitExceeded:
            raise
        except Exception as exc:
            observability = _failed_observability(exc, target_kind)

    placeholder = ReleaseEvidence(
        service_name=spec.service_name,
        spec_digest=spec.spec_digest,
        target_kind=target_kind,
        status="fail",
        build=build,
        deploy=deploy,
        ready=ready,
        smoke=smoke,
        observability=observability,
    )
    gates = build_release_gates(placeholder, spec=spec, redactor=redactor)
    passed = all(gate.status == "pass" and gate_evidence_is_valid(gate) for gate in gates)
    evidence = placeholder.model_copy(update={"status": "pass" if passed else "fail"})
    del run_dir, run_id, limits
    return ReleaseStageResult(evidence=evidence, gates=gates)


__all__ = [
    "ReleaseStageResult",
    "ReleaseTargetUnavailable",
    "make_release_target",
    "run_release_stage",
    "unavailable_release_result",
]
