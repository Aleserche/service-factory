from __future__ import annotations

from pathlib import Path

from factory_harness.limits import LimitTracker, RunLimits
from factory_harness.metrics.registry import HarnessMetrics
from factory_harness.redaction import Redactor
from factory_harness.runner import BaselineRunner
from factory_harness.stage_config import StageConfig, StageLimitsRef
from factory_harness.state.artifacts import ArtifactStore
from factory_harness.state.store import RunStore

RUN_ID = "20261227T120000Z-spans-a1b2c3"


def _config(stage: str = "builder") -> StageConfig:
    return StageConfig(
        config_version="1",
        prompt_version="test-v1",
        prompt_id="test-v1",
        prompt="Run the stage.",
        skills=["test-skill"],
        tool_allowlist=[],
        context_recipe=["plan"],
        guardrails=["test guardrail"],
        output_schema={"type": "object"},
        limits=StageLimitsRef(stage=stage),
    )


def test_runner_records_stage_operation_span_with_outcome(tmp_path: Path) -> None:
    run_dir = tmp_path / RUN_ID
    store = RunStore(run_dir / "state.sqlite3")
    try:
        store.create_run(RUN_ID, "demo", "scripted", "0.1.0")
        runner = BaselineRunner(
            store=store,
            run_dir=run_dir,
            artifacts=ArtifactStore(run_dir, RUN_ID),
            metrics=HarnessMetrics(),
            limits=LimitTracker(RunLimits()),
            redactor=Redactor(),
            run_id=RUN_ID,
        )
        runner.start_stage(_config(), model_stage=False)
        runner.finish_stage("builder", "pass", 0.25)

        spans = store.list_operation_spans(RUN_ID)
        assert len(spans) == 1
        span = spans[0]
        assert span["stage"] == "builder"
        assert span["operation"] == "stage"
        assert span["name"] == "builder"
        assert span["status"] == "pass"
        assert span["duration_ms"] == 250
        assert span["started_at"].endswith("Z")
        assert span["finished_at"].endswith("Z")
    finally:
        store.close()
