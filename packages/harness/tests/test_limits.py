from __future__ import annotations

import tomllib
from pathlib import Path

import pytest
from factory_harness.limits import LimitExceeded, LimitTracker, RunLimits, StageLimits

REPO_ROOT = Path(__file__).resolve().parents[3]


class _FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def test_default_limits_match_factory_toml() -> None:
    with (REPO_ROOT / "config" / "factory.toml").open("rb") as handle:
        config = tomllib.load(handle)
    limits = RunLimits.model_validate(config["limits"])
    defaults = RunLimits()
    assert limits == defaults
    assert defaults.max_iterations == 48
    assert defaults.max_tool_calls == 140
    assert defaults.max_tokens == 200_000
    assert defaults.max_wall_clock_s == 2400
    assert defaults.model_call_timeout_s == 120
    assert defaults.tool_timeout_s == 120
    assert defaults.max_repair_attempts == 3
    assert defaults.max_schema_retries == 2
    assert defaults.max_cost_usd == 0
    assert limits.stages["spec_gate"] == StageLimits(
        max_calls=3, max_tokens=20_000, max_wall_clock_s=120
    )
    assert limits.stages["planner"] == StageLimits(
        max_calls=4, max_tokens=30_000, max_wall_clock_s=180
    )
    assert limits.stages["human_gate"].wait_exempt is True
    assert limits.stages["builder"] == StageLimits(
        max_calls=20,
        max_tool_calls=80,
        max_tokens=80_000,
        max_wall_clock_s=600,
    )
    assert limits.stages["verifier_repair"] == StageLimits(
        max_calls=15,
        max_tool_calls=40,
        max_tokens=40_000,
        max_wall_clock_s=600,
    )
    assert limits.stages["release_verify"] == StageLimits(max_wall_clock_s=600)
    assert limits.stages["dod_report"] == StageLimits(max_wall_clock_s=30)
    assert config["model"]["mode"] == "scripted"
    assert config["model"]["scenario"] == "default"


def test_e02_stage_defaults_are_enforced() -> None:
    tracker = LimitTracker(RunLimits())
    tracker.begin_stage("builder")
    for _ in range(20):
        tracker.before_model_call()
    with pytest.raises(LimitExceeded) as call_exc:
        tracker.before_model_call()
    assert call_exc.value.limit_name == "iterations"

    tool_tracker = LimitTracker(RunLimits())
    tool_tracker.begin_stage("verifier_repair")
    for _ in range(40):
        tool_tracker.record_tool_call()
    with pytest.raises(LimitExceeded) as tool_exc:
        tool_tracker.record_tool_call()
    assert tool_exc.value.limit_name == "tool_calls"

    token_tracker = LimitTracker(RunLimits())
    token_tracker.begin_stage("builder")
    token_tracker.record_tokens(79_999, 0)
    token_tracker.record_tokens(1, 0)
    with pytest.raises(LimitExceeded) as token_exc:
        token_tracker.record_tokens(1, 0)
    assert token_exc.value.limit_name == "tokens"

    clock = _FakeClock()
    wall_tracker = LimitTracker(RunLimits(), clock=clock)
    wall_tracker.begin_stage("dod_report")
    clock.advance(30)
    with pytest.raises(LimitExceeded) as wall_exc:
        wall_tracker.check_wall_clock()
    assert wall_exc.value.limit_name == "wall_clock"


def test_iterations_limit_enforced() -> None:
    tracker = LimitTracker(RunLimits(max_iterations=2))
    tracker.before_model_call()
    tracker.before_model_call()
    with pytest.raises(LimitExceeded) as exc:
        tracker.before_model_call()
    assert exc.value.limit_name == "iterations"


def test_stage_max_calls_limit_enforced() -> None:
    tracker = LimitTracker(RunLimits())
    tracker.begin_stage("spec_gate")
    for _ in range(3):
        tracker.before_model_call()
    with pytest.raises(LimitExceeded) as exc:
        tracker.before_model_call()
    assert exc.value.limit_name == "iterations"
    assert exc.value.limit_name in {"iterations", "stage_calls"}


def test_tool_call_limit_enforced() -> None:
    tracker = LimitTracker(RunLimits(max_tool_calls=2))
    tracker.record_tool_call()
    tracker.record_tool_call()
    with pytest.raises(LimitExceeded) as exc:
        tracker.record_tool_call()
    assert exc.value.limit_name == "tool_calls"


def test_token_limits_enforced_run_and_stage() -> None:
    tracker = LimitTracker(RunLimits(max_tokens=100))
    tracker.record_tokens(60, 40)
    with pytest.raises(LimitExceeded) as exc:
        tracker.record_tokens(1, 0)
    assert exc.value.limit_name == "tokens"

    staged = LimitTracker(RunLimits())
    staged.begin_stage("spec_gate")
    staged.record_tokens(10_000, 5_000)
    with pytest.raises(LimitExceeded) as stage_exc:
        staged.record_tokens(5_001, 0)
    assert stage_exc.value.limit_name == "tokens"


def test_wall_clock_limit_and_pause_exemption() -> None:
    clock = _FakeClock()
    tracker = LimitTracker(RunLimits(max_wall_clock_s=100), clock=clock)
    clock.advance(40)
    tracker.pause()
    clock.advance(500)
    tracker.resume()
    assert tracker.elapsed_wall_clock() == 40
    clock.advance(59)
    tracker.check_wall_clock()
    clock.advance(1)
    with pytest.raises(LimitExceeded) as exc:
        tracker.check_wall_clock()
    assert exc.value.limit_name == "wall_clock"


def test_stage_wall_clock_and_effective_timeout() -> None:
    clock = _FakeClock()
    tracker = LimitTracker(RunLimits(max_wall_clock_s=2400, model_call_timeout_s=120), clock=clock)
    tracker.begin_stage("spec_gate")
    clock.advance(30)
    assert tracker.effective_timeout(120) == 90
    assert tracker.effective_timeout(30) == 30
    clock.advance(90)
    with pytest.raises(LimitExceeded) as exc:
        tracker.effective_timeout(120)
    assert exc.value.limit_name == "wall_clock"


def test_schema_retry_and_repair_limits_enforced() -> None:
    tracker = LimitTracker(RunLimits(max_schema_retries=2, max_repair_attempts=3))
    tracker.record_schema_retry()
    tracker.record_schema_retry()
    with pytest.raises(LimitExceeded) as retry_exc:
        tracker.record_schema_retry()
    assert retry_exc.value.limit_name == "schema_retries"

    for _ in range(3):
        tracker.record_repair_attempt()
    with pytest.raises(LimitExceeded) as repair_exc:
        tracker.record_repair_attempt()
    assert repair_exc.value.limit_name == "repair_attempts"


def test_cost_limit_only_applies_when_positive() -> None:
    unlimited = LimitTracker(RunLimits(max_cost_usd=0))
    unlimited.record_cost(1000.0)
    limited = LimitTracker(RunLimits(max_cost_usd=10.0))
    limited.record_cost(6.0)
    with pytest.raises(LimitExceeded) as exc:
        limited.record_cost(5.0)
    assert exc.value.limit_name == "cost"


def test_counters_snapshot_includes_run_and_stage_counters() -> None:
    clock = _FakeClock()
    tracker = LimitTracker(RunLimits(), clock=clock)
    tracker.begin_stage("spec_gate")
    tracker.before_model_call()
    tracker.record_tokens(10, 2)
    tracker.record_tool_call()
    tracker.record_schema_retry()
    tracker.record_repair_attempt()
    clock.advance(5)
    counters = tracker.counters()
    assert counters["iterations"] == 1
    assert counters["tokens"] == 12
    assert counters["tool_calls"] == 1
    assert counters["schema_retries"] == 1
    assert counters["repair_attempts"] == 1
    assert counters["stage_calls"] == 1
    assert counters["stage_tokens"] == 12
    assert counters["stage_wall_clock_s"] == 5.0
    assert tracker.stage_counters("spec_gate")["calls"] == 1
