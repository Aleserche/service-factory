"""Typed planner output models and structured response schema."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

PLANNER_IDENTIFIER_PATTERN = r"^[a-z][a-z0-9_]*$"
USE_CASE_MAX_LENGTH = 20
EVENT_HANDLER_MAX_LENGTH = 22


class PlannedOperation(BaseModel):
    """One spec API operation mapped onto the golden path."""

    model_config = ConfigDict(extra="forbid")

    method: str
    path: str
    operation_id: str | None = None
    use_case: str = Field(
        min_length=1,
        max_length=USE_CASE_MAX_LENGTH,
        pattern=PLANNER_IDENTIFIER_PATTERN,
    )


class PlannedEvent(BaseModel):
    """One spec event mapped onto the golden path."""

    model_config = ConfigDict(extra="forbid")

    name: str
    role: Literal["produced", "consumed"]
    topic: str
    handler: str = Field(
        min_length=1,
        max_length=EVENT_HANDLER_MAX_LENGTH,
        pattern=PLANNER_IDENTIFIER_PATTERN,
    )


class PlannedDoDCheck(BaseModel):
    """One spec DoD check mapped onto a preview check."""

    model_config = ConfigDict(extra="forbid")

    id: str
    type: Literal["http_smoke", "kafka_event"]
    description: str = Field(min_length=1)


class Plan(BaseModel):
    """Plan artifact payload."""

    model_config = ConfigDict(extra="forbid")

    schema_version: str = "1"
    service_name: str
    spec_digest: str
    operations: list[PlannedOperation]
    events: list[PlannedEvent]


class DoDPreview(BaseModel):
    """DoD preview artifact payload."""

    model_config = ConfigDict(extra="forbid")

    schema_version: str = "1"
    spec_digest: str
    checks: list[PlannedDoDCheck]


class PlannerOutput(BaseModel):
    """Structured output returned by the planner stage model call."""

    model_config = ConfigDict(extra="forbid")

    plan: Plan
    dod_preview: DoDPreview


PLANNER_RESPONSE_SCHEMA: dict[str, Any] = PlannerOutput.model_json_schema()

__all__ = [
    "PLANNER_RESPONSE_SCHEMA",
    "DoDPreview",
    "Plan",
    "PlannedDoDCheck",
    "PlannedEvent",
    "PlannedOperation",
    "PlannerOutput",
]
