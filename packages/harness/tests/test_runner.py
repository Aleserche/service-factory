from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from factory_harness.digests import canonical_json, sha256_bytes
from factory_harness.limits import LimitExceeded, LimitTracker, RunLimits, StageLimits
from factory_harness.metrics import catalog
from factory_harness.metrics.registry import HarnessMetrics
from factory_harness.redaction import Redactor
from factory_harness.runner import BaselineRunner
from factory_harness.stage_config import StageConfig, StageLimitsRef
from factory_harness.state.artifacts import ArtifactStore
from factory_harness.state.store import RunStore

RUN_ID = "20261225T120000Z-demo-a1b2c3"


@dataclass
class RunnerEnv:
    run_dir: Path
    store: RunStore
    artifacts: ArtifactStore
    metrics: HarnessMetrics
    limits: LimitTracker
    redactor: Redactor
    runner: BaselineRunner


@pytest.fixture
def env(tmp_path: Path) -> Iterator[RunnerEnv]:
    run_dir = tmp_path / RUN_ID
    store = RunStore(run_dir / "state.sqlite3")
    store.create_run(
        RUN_ID,
        service_name="demo",
        mode="scripted",
        factory_version="0.1.0",
        config={"model": {"mode": "scripted", "scenario": "default"}},
    )
    redactor = Redactor()
    artifacts = ArtifactStore(run_dir, RUN_ID, redactor=redactor)
    metrics = HarnessMetrics()
    limits = LimitTracker(RunLimits())
    runner = BaselineRunner(
        store=store,
        run_dir=run_dir,
        artifacts=artifacts,
        metrics=metrics,
        limits=limits,
        redactor=redactor,
        run_id=RUN_ID,
    )
    try:
        yield RunnerEnv(
            run_dir=run_dir,
            store=store,
            artifacts=artifacts,
            metrics=metrics,
            limits=limits,
            redactor=redactor,
            runner=runner,
        )
    finally:
        store.close()


def _stage_config(stage: str = "spec_gate") -> StageConfig:
    return StageConfig(
        config_version="1",
        prompt_version="test-v1",
        prompt_id="test-v1",
        prompt="Review the stage input and return typed JSON.",
        skills=["golden-path-profile"],
        tool_allowlist=["read_spec_files", "finish_stage"],
        context_recipe=["spec_files"],
        guardrails=["fail closed", "no side-effect tools"],
        output_schema={"type": "object", "properties": {"ok": {"type": "boolean"}}},
        limits=_limits_ref(stage),
    )


def _limits_ref(stage: str) -> StageLimitsRef:
    if stage == "spec_gate":
        return StageLimitsRef(
            stage="spec_gate",
            max_calls=3,
            max_tokens=20_000,
            max_wall_clock_s=120,
        )
    return StageLimitsRef(stage=stage)


def _metric_value(metrics: HarnessMetrics, family: str, **labels: str) -> float:
    for sample in metrics.snapshot_summary()[family]["samples"]:
        if sample["labels"] == labels and not sample["name"].endswith(
            ("_sum", "_count", "_bucket")
        ):
            return float(sample["value"])
    raise AssertionError(f"sample not found: {family} {labels}")


def test_start_stage_records_limits_trace_and_metrics(env: RunnerEnv) -> None:
    env.runner.start_stage(_stage_config())

    stage_counters = env.limits.stage_counters("spec_gate")
    assert stage_counters["stage"] == "spec_gate"
    assert stage_counters["calls"] == 0

    events = env.store.list_trace_events(RUN_ID)
    assert len(events) == 1
    event = events[0]
    assert event["stage"] == "spec_gate"
    assert event["attempt"] == 1
    assert event["event"] == "stage_started"
    assert event["status"] == "running"

    summary = env.metrics.snapshot_summary()
    retry_samples = summary["factory_harness_model_schema_retries_total"]["samples"]
    assert any(
        sample["labels"] == {"stage": "spec_gate"} and sample["value"] == 0.0
        for sample in retry_samples
    )
    context_samples = summary["factory_harness_context_tokens"]["samples"]
    assert {sample["labels"]["kind"] for sample in context_samples} >= {"selected", "available"}


def test_start_stage_resolves_stage_limits_from_config(tmp_path: Path) -> None:
    limits = LimitTracker(
        RunLimits(stages={"spec_gate": StageLimits(max_calls=1)}),
    )
    run_dir = tmp_path / RUN_ID
    store = RunStore(run_dir / "state.sqlite3")
    try:
        store.create_run(RUN_ID, "demo", "scripted", "0.1.0")
        runner = BaselineRunner(
            store=store,
            run_dir=run_dir,
            artifacts=ArtifactStore(run_dir, RUN_ID),
            metrics=HarnessMetrics(),
            limits=limits,
            redactor=Redactor(),
            run_id=RUN_ID,
        )
        config = _stage_config()
        config = config.model_copy(
            update={"limits": StageLimitsRef(stage="spec_gate", max_calls=2)}
        )
        runner.start_stage(config)
        assert limits.stage_counters("spec_gate")["stage"] == "spec_gate"
        limits.before_model_call("spec_gate")
        limits.before_model_call("spec_gate")
        with pytest.raises(LimitExceeded) as exc:
            limits.before_model_call("spec_gate")
        assert exc.value.limit_name == "iterations"
    finally:
        store.close()


def test_commit_artifacts_writes_files_rows_checkpoint_and_metric(
    env: RunnerEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    commit_calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
    original_commit = env.store.commit_step

    def counting_commit(*args: Any, **kwargs: Any) -> int:
        commit_calls.append((args, kwargs))
        result: int = original_commit(*args, **kwargs)
        return result

    monkeypatch.setattr(env.store, "commit_step", counting_commit)

    payloads = [
        (
            "validation_verdict",
            {
                "status": "pass",
                "errors": [],
                "note": "Authorization: Bearer abcdefghijklmnop",
            },
        ),
        (
            "normalized_spec",
            {
                "service_name": "demo",
                "callback": "http://user:pass@example.com/path?token=supersecret",
            },
        ),
    ]
    counters = {"iterations": 2, "tokens_in": 10, "tokens_out": 2}

    metas = env.runner.commit_artifacts(
        "spec_gate",
        payloads,
        counters=counters,
        model_call_index=2,
        step="stage_result",
    )

    assert len(commit_calls) == 1
    assert len(metas) == 2
    assert [meta.artifact_type for meta in metas] == [
        "validation_verdict",
        "normalized_spec",
    ]
    assert [meta.path for meta in metas] == [
        "artifacts/spec_gate/validation_verdict.json",
        "artifacts/spec_gate/normalized_spec.json",
    ]

    raw_texts: list[str] = []
    for meta in metas:
        path = env.run_dir / meta.path
        assert path.is_file()
        raw = path.read_bytes()
        assert meta.sha256 == sha256_bytes(raw)
        text = raw.decode("utf-8")
        raw_texts.append(text)
        envelope = json.loads(text)
        assert envelope["schema_version"] == "1"
        assert envelope["run_id"] == RUN_ID
        assert envelope["stage"] == "spec_gate"
        assert envelope["artifact_type"] == meta.artifact_type
        assert envelope["created_at"]
        assert isinstance(envelope["payload"], dict)

    combined = "\n".join(raw_texts)
    assert "abcdefghijklmnop" not in combined
    assert "supersecret" not in combined
    assert "user:pass" not in combined
    assert "[REDACTED]" in combined

    connection = sqlite3.connect(env.store.path)
    connection.row_factory = sqlite3.Row
    try:
        artifact_rows = connection.execute(
            "SELECT stage, artifact_type, path, sha256 FROM artifacts ORDER BY id"
        ).fetchall()
        checkpoint_rows = connection.execute(
            "SELECT stage, step, artifact_type, artifact_path, artifact_sha256, "
            "counters_json, model_call_index FROM checkpoints ORDER BY id"
        ).fetchall()
    finally:
        connection.close()

    assert len(artifact_rows) == 2
    for row, meta in zip(artifact_rows, metas, strict=True):
        assert row["stage"] == "spec_gate"
        assert row["artifact_type"] == meta.artifact_type
        assert row["path"] == meta.path
        assert row["sha256"] == meta.sha256

    assert len(checkpoint_rows) == 1
    checkpoint = checkpoint_rows[0]
    assert checkpoint["stage"] == "spec_gate"
    assert checkpoint["step"] == "stage_result"
    assert checkpoint["artifact_type"] == metas[0].artifact_type
    assert checkpoint["artifact_path"] == metas[0].path
    assert checkpoint["artifact_sha256"] == metas[0].sha256
    assert checkpoint["model_call_index"] == 2
    assert json.loads(checkpoint["counters_json"]) == json.loads(canonical_json(counters))

    assert _metric_value(env.metrics, "factory_harness_checkpoints_total", stage="spec_gate") == 1.0


def test_finish_stage_records_metrics_and_gate_result_trace(env: RunnerEnv) -> None:
    env.runner.start_stage(_stage_config())
    env.runner.finish_stage("spec_gate", "pass", 1.25)

    events = env.store.list_trace_events(RUN_ID)
    results = [
        event
        for event in events
        if event["event"] == "gate_result" and event["stage"] == "spec_gate"
    ]
    assert len(results) == 1
    assert results[0]["status"] == "pass"
    assert results[0]["duration_ms"] == 1250

    summary = env.metrics.snapshot_summary()
    assert (
        _metric_value(
            env.metrics,
            "factory_harness_stage_runs_total",
            stage="spec_gate",
            outcome="pass",
        )
        == 1.0
    )
    duration_samples = summary["factory_harness_stage_duration_seconds"]["samples"]
    sum_samples = [
        sample
        for sample in duration_samples
        if sample["name"].endswith("_sum") and sample["labels"] == {"stage": "spec_gate"}
    ]
    assert len(sum_samples) == 1
    assert sum_samples[0]["value"] == pytest.approx(1.25)


def test_latest_model_call_index_tracks_max_per_stage(env: RunnerEnv) -> None:
    assert env.runner.latest_model_call_index("spec_gate") == 0
    env.store.start_model_call(RUN_ID, "spec_gate", "default", "d1", "scripted", 1)
    env.store.start_model_call(RUN_ID, "spec_gate", "default", "d2", "scripted", 1)
    env.store.start_model_call(RUN_ID, "planner", "default", "d3", "scripted", 1)
    assert env.runner.latest_model_call_index("spec_gate") == 2
    assert env.runner.latest_model_call_index("planner") == 1
    assert env.runner.latest_model_call_index("human_gate") == 0


def test_start_stage_builder_and_verifier_emit_zero_tool_samples(env: RunnerEnv) -> None:
    env.runner.start_stage(_stage_config("builder"))
    builder_summary = env.metrics.snapshot_summary()
    tool_call_samples = builder_summary["factory_harness_tool_calls_total"]["samples"]
    assert {
        (
            sample["labels"]["stage"],
            sample["labels"]["tool"],
            sample["labels"]["outcome"],
            sample["value"],
        )
        for sample in tool_call_samples
    } == {
        ("builder", tool, outcome, 0.0)
        for tool in catalog.TOOL_LABEL_VALUES
        for outcome in catalog.TOOL_OUTCOME_LABEL_VALUES
    }
    assert builder_summary["factory_harness_repair_attempts_total"]["samples"] == []
    assert builder_summary["factory_harness_model_calls_total"]["samples"] == []
    duration_counts = [
        sample
        for sample in builder_summary["factory_harness_tool_call_duration_seconds"]["samples"]
        if sample["name"].endswith("_count")
    ]
    assert {
        (sample["labels"]["stage"], sample["labels"]["tool"], sample["value"])
        for sample in duration_counts
    } == {("builder", tool, 0.0) for tool in catalog.TOOL_LABEL_VALUES}

    env.runner.start_stage(_stage_config("verifier_repair"))
    verifier_summary = env.metrics.snapshot_summary()
    repair_samples = verifier_summary["factory_harness_repair_attempts_total"]["samples"]
    assert any(
        sample["labels"] == {"stage": "verifier_repair"} and sample["value"] == 0.0
        for sample in repair_samples
    )
    assert verifier_summary["factory_harness_model_calls_total"]["samples"] == []
    assert env.store.list_trace_events(RUN_ID)[-1]["stage"] == "verifier_repair"
