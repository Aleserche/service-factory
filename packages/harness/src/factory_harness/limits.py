"""Configured run/stage limits and their runtime tracker."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class LimitExceeded(Exception):
    """Raised when any configured run or stage limit is reached."""

    def __init__(self, limit_name: str, message: str | None = None) -> None:
        self.limit_name = limit_name
        super().__init__(message or f"limit exceeded: {limit_name}")


class StageLimits(BaseModel):
    """Per-stage caps; None means the cap is not applied for that stage."""

    model_config = ConfigDict(extra="forbid")

    max_calls: int | None = Field(default=None, ge=0)
    max_tool_calls: int | None = Field(default=None, ge=0)
    max_tokens: int | None = Field(default=None, ge=0)
    max_wall_clock_s: float | None = Field(default=None, ge=0)
    wait_exempt: bool = False


def _default_stages() -> dict[str, StageLimits]:
    return {
        "spec_gate": StageLimits(max_calls=3, max_tokens=20_000, max_wall_clock_s=120),
        "planner": StageLimits(max_calls=4, max_tokens=30_000, max_wall_clock_s=180),
        "human_gate": StageLimits(wait_exempt=True),
        "builder": StageLimits(
            max_calls=20,
            max_tool_calls=80,
            max_tokens=80_000,
            max_wall_clock_s=600,
        ),
        "verifier_repair": StageLimits(
            max_calls=15,
            max_tool_calls=40,
            max_tokens=40_000,
            max_wall_clock_s=600,
        ),
        "release_verify": StageLimits(max_wall_clock_s=600),
        "dod_report": StageLimits(max_wall_clock_s=30),
    }


class RunLimits(BaseModel):
    """Run-wide limits loaded from config/factory.toml plus env overrides."""

    model_config = ConfigDict(extra="forbid")

    max_iterations: int = Field(default=48, ge=0)
    max_tool_calls: int = Field(default=140, ge=0)
    max_tokens: int = Field(default=200_000, ge=0)
    max_wall_clock_s: float = Field(default=2400, ge=0)
    model_call_timeout_s: float = Field(default=120, ge=0)
    tool_timeout_s: float = Field(default=120, ge=0)
    max_repair_attempts: int = Field(default=3, ge=0)
    max_schema_retries: int = Field(default=2, ge=0)
    smoke_timeout_s: float = Field(default=60, ge=0)
    max_cost_usd: float = Field(default=0, ge=0)
    stages: dict[str, StageLimits] = Field(default_factory=_default_stages)


@dataclass
class _StageUsage:
    limits: StageLimits = field(default_factory=StageLimits)
    calls: int = 0
    tool_calls: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    started_active: float = 0.0
    ended_active: float | None = None

    def elapsed(self, active_wall: float) -> float:
        end = active_wall if self.ended_active is None else self.ended_active
        return max(0.0, end - self.started_active)


class LimitTracker:
    """Tracks run and stage counters and enforces configured limits."""

    def __init__(
        self,
        limits: RunLimits | None = None,
        *,
        clock: Callable[[], float] = time.monotonic,
        checkpoint_counters: dict[str, Any] | None = None,
    ) -> None:
        self.limits = limits or RunLimits()
        self._clock = clock
        self._run_started = clock()
        self._paused_total = 0.0
        self._pause_started: float | None = None

        # Only restore run-wide usage; stage limits start fresh at the next stage.
        saved = checkpoint_counters
        self._iterations = int(saved["iterations"]) if saved is not None else 0
        self._tool_calls = int(saved["tool_calls"]) if saved is not None else 0
        self._tokens_in = int(saved["tokens_in"]) if saved is not None else 0
        self._tokens_out = int(saved["tokens_out"]) if saved is not None else 0
        self._schema_retries = int(saved["schema_retries"]) if saved is not None else 0
        self._repair_attempts = int(saved["repair_attempts"]) if saved is not None else 0
        self._cost_usd = float(saved["cost_usd"]) if saved is not None else 0.0
        self._prior_wall_clock = float(saved["wall_clock_s"]) if saved is not None else 0.0

        self._stages: dict[str, _StageUsage] = {}
        self._current_stage: str | None = None

    # -- wall clock ---------------------------------------------------------
    def active_wall_clock(self) -> float:
        """Returns active time in this invocation, excluding restored usage."""
        now = self._clock()
        paused = self._paused_total
        if self._pause_started is not None:
            paused += now - self._pause_started
        return max(0.0, now - self._run_started - paused)

    def elapsed_wall_clock(self) -> float:
        return self._prior_wall_clock + self.active_wall_clock()

    def pause(self) -> None:
        """Excludes wait time (for example human_gate) from active wall clock."""
        if self._pause_started is None:
            self._pause_started = self._clock()

    def resume(self) -> None:
        if self._pause_started is not None:
            now = self._clock()
            self._paused_total += now - self._pause_started
            self._pause_started = None

    # -- stage lifecycle ----------------------------------------------------
    def begin_stage(self, stage: str, stage_limits: StageLimits | None = None) -> None:
        limits = (
            stage_limits
            if stage_limits is not None
            else self.limits.stages.get(stage, StageLimits())
        )
        self._stages[stage] = _StageUsage(
            limits=limits,
            started_active=self.active_wall_clock(),
        )
        self._current_stage = stage

    def end_stage(self, stage: str | None = None) -> None:
        target = stage or self._current_stage
        if target is None:
            return
        usage = self._stages.get(target)
        if usage is not None and usage.ended_active is None:
            usage.ended_active = self.active_wall_clock()
        if self._current_stage == target:
            self._current_stage = None

    def _resolve_stage(self, stage: str | None) -> _StageUsage | None:
        target = stage if stage is not None else self._current_stage
        if target is None:
            return None
        usage = self._stages.get(target)
        if usage is None:
            usage = _StageUsage(
                limits=self.limits.stages.get(target, StageLimits()),
                started_active=self.active_wall_clock(),
            )
            self._stages[target] = usage
        return usage

    # -- checks and counters ------------------------------------------------
    def check_wall_clock(self, stage: str | None = None) -> None:
        active = self.active_wall_clock()
        if self._prior_wall_clock + active >= self.limits.max_wall_clock_s:
            raise LimitExceeded(
                "wall_clock",
                f"run wall-clock limit reached ({self.limits.max_wall_clock_s}s)",
            )
        usage = self._resolve_stage(stage)
        if (
            usage is not None
            and not usage.limits.wait_exempt
            and usage.limits.max_wall_clock_s is not None
            and usage.elapsed(active) >= usage.limits.max_wall_clock_s
        ):
            raise LimitExceeded(
                "wall_clock",
                f"stage wall-clock limit reached ({usage.limits.max_wall_clock_s}s)",
            )

    def remaining_wall_clock(self, stage: str | None = None) -> float:
        active = self.active_wall_clock()
        remaining = max(0.0, self.limits.max_wall_clock_s - self._prior_wall_clock - active)
        usage = self._resolve_stage(stage)
        if (
            usage is not None
            and not usage.limits.wait_exempt
            and usage.limits.max_wall_clock_s is not None
        ):
            remaining = min(
                remaining, max(0.0, usage.limits.max_wall_clock_s - usage.elapsed(active))
            )
        return remaining

    def effective_timeout(
        self,
        requested_s: float | None = None,
        stage: str | None = None,
    ) -> float:
        """Timeout capped by run/stage remaining wall clock and model_call_timeout_s."""
        self.check_wall_clock(stage)
        base = (
            self.limits.model_call_timeout_s
            if requested_s is None
            else min(requested_s, self.limits.model_call_timeout_s)
        )
        return min(base, self.remaining_wall_clock(stage))

    def before_model_call(self, stage: str | None = None) -> None:
        self.check_wall_clock(stage)
        if self._iterations >= self.limits.max_iterations:
            raise LimitExceeded(
                "iterations",
                f"max_iterations limit reached ({self.limits.max_iterations})",
            )
        usage = self._resolve_stage(stage)
        if (
            usage is not None
            and usage.limits.max_calls is not None
            and usage.calls >= usage.limits.max_calls
        ):
            raise LimitExceeded(
                "iterations",
                f"stage model-call limit reached ({usage.limits.max_calls})",
            )
        self._iterations += 1
        if usage is not None:
            usage.calls += 1

    def record_tokens(
        self,
        tokens_in: int,
        tokens_out: int,
        stage: str | None = None,
    ) -> None:
        if tokens_in < 0 or tokens_out < 0:
            raise ValueError("token counts must be non-negative")
        self._tokens_in += tokens_in
        self._tokens_out += tokens_out
        usage = self._resolve_stage(stage)
        if usage is not None:
            usage.tokens_in += tokens_in
            usage.tokens_out += tokens_out
        total = self._tokens_in + self._tokens_out
        if total > self.limits.max_tokens:
            raise LimitExceeded(
                "tokens",
                f"max_tokens limit reached ({self.limits.max_tokens})",
            )
        if (
            usage is not None
            and usage.limits.max_tokens is not None
            and usage.tokens_in + usage.tokens_out > usage.limits.max_tokens
        ):
            raise LimitExceeded(
                "tokens",
                f"stage token limit reached ({usage.limits.max_tokens})",
            )

    def record_tool_call(self, stage: str | None = None) -> None:
        self.check_wall_clock(stage)
        if self._tool_calls >= self.limits.max_tool_calls:
            raise LimitExceeded(
                "tool_calls",
                f"max_tool_calls limit reached ({self.limits.max_tool_calls})",
            )
        usage = self._resolve_stage(stage)
        if (
            usage is not None
            and usage.limits.max_tool_calls is not None
            and usage.tool_calls >= usage.limits.max_tool_calls
        ):
            raise LimitExceeded(
                "tool_calls",
                f"stage tool-call limit reached ({usage.limits.max_tool_calls})",
            )
        self._tool_calls += 1
        if usage is not None:
            usage.tool_calls += 1

    def record_schema_retry(self, stage: str | None = None) -> None:
        self.check_wall_clock(stage)
        if self._schema_retries >= self.limits.max_schema_retries:
            raise LimitExceeded(
                "schema_retries",
                f"max_schema_retries limit reached ({self.limits.max_schema_retries})",
            )
        self._schema_retries += 1

    def record_repair_attempt(self, stage: str | None = None) -> None:
        self.check_wall_clock(stage)
        if self._repair_attempts >= self.limits.max_repair_attempts:
            raise LimitExceeded(
                "repair_attempts",
                f"max_repair_attempts limit reached ({self.limits.max_repair_attempts})",
            )
        self._repair_attempts += 1

    def record_cost(self, cost_usd: float) -> None:
        if cost_usd < 0:
            raise ValueError("cost must be non-negative")
        self._cost_usd += cost_usd
        if self.limits.max_cost_usd > 0 and self._cost_usd > self.limits.max_cost_usd:
            raise LimitExceeded(
                "cost",
                f"max_cost_usd limit reached ({self.limits.max_cost_usd})",
            )

    # -- snapshots ----------------------------------------------------------
    def counters(self, stage: str | None = None) -> dict[str, Any]:
        active = self.active_wall_clock()
        result: dict[str, Any] = {
            "iterations": self._iterations,
            "tool_calls": self._tool_calls,
            "tokens_in": self._tokens_in,
            "tokens_out": self._tokens_out,
            "tokens": self._tokens_in + self._tokens_out,
            "schema_retries": self._schema_retries,
            "repair_attempts": self._repair_attempts,
            "cost_usd": self._cost_usd,
            "wall_clock_s": round(self._prior_wall_clock + active, 3),
        }
        usage = self._resolve_stage(stage)
        if usage is not None:
            result.update(
                {
                    "stage_calls": usage.calls,
                    "stage_tool_calls": usage.tool_calls,
                    "stage_tokens_in": usage.tokens_in,
                    "stage_tokens_out": usage.tokens_out,
                    "stage_tokens": usage.tokens_in + usage.tokens_out,
                    "stage_wall_clock_s": round(usage.elapsed(active), 3),
                }
            )
        return result

    def stage_counters(self, stage: str) -> dict[str, Any]:
        usage = self._stages.get(stage)
        if usage is None:
            return {}
        active = self.active_wall_clock()
        return {
            "stage": stage,
            "calls": usage.calls,
            "tool_calls": usage.tool_calls,
            "tokens_in": usage.tokens_in,
            "tokens_out": usage.tokens_out,
            "tokens": usage.tokens_in + usage.tokens_out,
            "wall_clock_s": round(usage.elapsed(active), 3),
        }
