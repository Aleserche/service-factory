"""Baseline stage runner: stage lifecycle, artifact commits, trace and metrics."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from factory_harness.limits import LimitTracker
from factory_harness.metrics.registry import HarnessMetrics
from factory_harness.redaction import Redactor
from factory_harness.stage_config import StageConfig
from factory_harness.state.artifacts import ArtifactMeta, ArtifactStore
from factory_harness.state.store import RunStore
from factory_harness.trace import record_trace_event


class BaselineRunner:
    """Generic harness runner for configured pipeline stages."""

    def __init__(
        self,
        *,
        store: RunStore,
        run_dir: Path,
        artifacts: ArtifactStore,
        metrics: HarnessMetrics,
        limits: LimitTracker,
        redactor: Redactor,
        run_id: str,
    ) -> None:
        self.store = store
        self.run_dir = Path(run_dir)
        self.artifacts = artifacts
        self.metrics = metrics
        self.limits = limits
        self.redactor = redactor
        self.run_id = run_id
        self._stage_spans: dict[str, int] = {}

    def start_stage(self, config: StageConfig, *, model_stage: bool = True) -> None:
        """Begins stage limit tracking and records the stage_started trace/metrics."""
        stage = config.limits.stage
        self.limits.begin_stage(stage, config.limits.resolve(self.limits.limits.stages))
        self._stage_spans[stage] = self.store.start_operation_span(
            self.run_id, stage=stage, operation="stage", name=stage
        )
        self.metrics.record_stage_started(stage, model_stage=model_stage)
        record_trace_event(
            self.store,
            self.run_id,
            {
                "stage": stage,
                "attempt": 1,
                "event": "stage_started",
                "status": "running",
            },
            redactor=self.redactor,
        )

    def commit_artifacts(
        self,
        stage: str,
        artifacts_payloads: list[tuple[str, Any]],
        *,
        counters: dict[str, Any],
        model_call_index: int,
        step: str = "stage_result",
    ) -> list[ArtifactMeta]:
        """Writes artifact files, then commits rows and checkpoint in one transaction."""
        metas: list[ArtifactMeta] = []
        for artifact_type, payload in artifacts_payloads:
            metas.append(self.artifacts.write(stage, artifact_type, payload))
        self.store.commit_step(
            self.run_id,
            stage,
            step,
            counters,
            model_call_index,
            metas,
        )
        self.metrics.record_checkpoint(stage)
        return metas

    def finish_stage(self, stage: str, outcome: str, duration_s: float) -> None:
        """Ends stage tracking and records the stage run metric and gate_result trace."""
        span_id = self._stage_spans.pop(stage, None)
        if span_id is not None:
            self.store.finish_operation_span(
                span_id,
                status=outcome,
                duration_ms=max(0, int(round(duration_s * 1000))),
            )
        self.limits.end_stage(stage)
        self.metrics.record_stage_run(stage, outcome, duration_s)
        record_trace_event(
            self.store,
            self.run_id,
            {
                "stage": stage,
                "attempt": 1,
                "event": "gate_result",
                "status": outcome,
                "duration_ms": int(duration_s * 1000),
            },
            redactor=self.redactor,
        )

    def latest_model_call_index(self, stage: str) -> int:
        """Returns the highest recorded model_call_index for a stage, or 0 if none."""
        indices = [
            int(call["model_call_index"])
            for call in self.store.list_model_calls(self.run_id)
            if call.get("stage") == stage and call.get("model_call_index") is not None
        ]
        return max(indices, default=0)


__all__ = ["BaselineRunner"]
