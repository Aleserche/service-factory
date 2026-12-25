"""Versioned per-stage configuration models."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from factory_harness.limits import StageLimits


class StageLimitsRef(BaseModel):
    """Per-stage limits block referencing a named stage in config/factory.toml."""

    model_config = ConfigDict(extra="forbid")

    stage: str = Field(min_length=1)
    max_calls: int | None = Field(default=None, ge=0)
    max_tool_calls: int | None = Field(default=None, ge=0)
    max_tokens: int | None = Field(default=None, ge=0)
    max_wall_clock_s: float | None = Field(default=None, ge=0)
    wait_exempt: bool = False

    def to_stage_limits(self) -> StageLimits:
        return StageLimits(
            max_calls=self.max_calls,
            max_tool_calls=self.max_tool_calls,
            max_tokens=self.max_tokens,
            max_wall_clock_s=self.max_wall_clock_s,
            wait_exempt=self.wait_exempt,
        )

    def resolve(self, configured: Mapping[str, StageLimits] | None = None) -> StageLimits:
        """Merges non-None inline overrides over configured limits for this stage."""
        base = (configured or {}).get(self.stage) or StageLimits()
        merged = base.model_dump()
        for field_name in ("max_calls", "max_tool_calls", "max_tokens", "max_wall_clock_s"):
            value = getattr(self, field_name)
            if value is not None:
                merged[field_name] = value
        if self.wait_exempt:
            merged["wait_exempt"] = True
        return StageLimits.model_validate(merged)

    @classmethod
    def from_stage_limits(cls, stage: str, limits: StageLimits) -> StageLimitsRef:
        return cls(stage=stage, **limits.model_dump())


class StageConfig(BaseModel):
    """Declarative configuration for one pipeline stage (no side-effect tools by default)."""

    model_config = ConfigDict(extra="forbid")

    config_version: str = Field(min_length=1)
    prompt_version: str = Field(min_length=1)
    prompt_id: str | None = None
    prompt: str = Field(min_length=1)
    skills: list[str] = Field(min_length=1)
    tool_allowlist: list[str] = Field(default_factory=list)
    context_recipe: list[str] | dict[str, Any]
    guardrails: list[str] = Field(min_length=1)
    output_schema: dict[str, Any]
    limits: StageLimitsRef

    @field_validator("config_version", "prompt_version", "prompt")
    @classmethod
    def _non_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("must not be blank")
        return value

    @field_validator("prompt_id")
    @classmethod
    def _optional_non_blank(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueError("must not be blank when provided")
        return value

    @field_validator("skills", "tool_allowlist", "guardrails")
    @classmethod
    def _non_empty_items(cls, value: list[str]) -> list[str]:
        if any(not item.strip() for item in value):
            raise ValueError("entries must be non-empty strings")
        return value

    @field_validator("context_recipe")
    @classmethod
    def _non_empty_recipe(cls, value: list[str] | dict[str, Any]) -> list[str] | dict[str, Any]:
        if not value:
            raise ValueError("context_recipe must not be empty")
        if isinstance(value, list) and any(not item.strip() for item in value):
            raise ValueError("context_recipe entries must be non-empty strings")
        return value

    @field_validator("guardrails")
    @classmethod
    def _non_empty_guardrails(cls, value: list[str]) -> list[str]:
        if not value:
            raise ValueError("guardrails must not be empty")
        return value

    @field_validator("output_schema")
    @classmethod
    def _non_empty_output_schema(cls, value: dict[str, Any]) -> dict[str, Any]:
        if not value:
            raise ValueError("output_schema must not be an empty object")
        return value
