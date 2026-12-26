"""Deterministic offline fault-plan models for harness resilience tests."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from factory_harness.metrics import catalog


class ModelFault(BaseModel):
    """One deterministic model-adapter fault injection."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["duplicate_response"]
    stage: str = Field(min_length=1)
    call_index: int = Field(ge=2)

    @model_validator(mode="after")
    def _check_target(self) -> ModelFault:
        if self.stage not in {"builder", "verifier_repair"}:
            raise ValueError(f"unknown fault-instrumented model stage: {self.stage}")
        return self


class ToolFault(BaseModel):
    """One deterministic tool-executor fault injection."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["transient_failure", "crash"]
    stage: str = Field(min_length=1)
    tool: str = Field(min_length=1)
    phase: Literal["before_execute", "after_side_effect", "after_commit"] = "before_execute"
    failures: int = Field(default=1, ge=1)
    occurrence: int = Field(default=1, ge=1)
    error_code: str = Field(default="injected_tool_failure", min_length=1)
    message: str = Field(default="injected transient tool failure", min_length=1)

    @model_validator(mode="after")
    def _check_kind_phase(self) -> ToolFault:
        if self.kind == "transient_failure" and self.phase != "before_execute":
            raise ValueError("transient_failure faults must use phase=before_execute")
        if self.stage not in {"builder", "verifier_repair"}:
            raise ValueError(f"unknown tool stage: {self.stage}")
        if self.tool not in catalog.TOOLS:
            raise ValueError(f"unknown tool: {self.tool}")
        return self


class FaultPlan(BaseModel):
    """Deterministic offline fault plan loaded from fixtures/faults/<scenario>.yaml."""

    model_config = ConfigDict(extra="forbid")

    version: Literal["1"] = "1"
    scenario: str = Field(min_length=1)
    model_faults: list[ModelFault] = Field(default_factory=list)
    tool_faults: list[ToolFault] = Field(default_factory=list)


__all__ = ["FaultPlan", "ModelFault", "ToolFault"]
