"""Model adapter port: request/response protocol types, adapter interface and errors."""

from __future__ import annotations

import math
from typing import Any, Literal, Protocol, Self, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

TOKEN_INT_MAX = (1 << 63) - 1


class ModelAdapterError(RuntimeError):
    """Base error for model adapter failures."""


class ModelUnavailableError(ModelAdapterError):
    """Raised when the model endpoint is unreachable, errors, or returns invalid output."""

    def __init__(self, message: str | None = None, *, usage: ModelUsage | None = None) -> None:
        self.usage = usage
        super().__init__(message)


class ScriptedFixtureMissing(ModelAdapterError):
    """Raised when a scripted model request has no matching fixture file."""


class ModelOutputInvalid(RuntimeError):
    """Raised when model output fails schema validation after retries are exhausted."""

    def __init__(
        self,
        message: str | None = None,
        *,
        last_error: str | None = None,
        error_code: str = "model_output_invalid",
    ) -> None:
        if message is None:
            message = (
                f"model output invalid: {last_error}" if last_error else "model output invalid"
            )
        self.last_error = last_error
        self.error_code = error_code
        super().__init__(message)


class ModelMessage(BaseModel):
    """One chat message in a model request, including tool-call exchanges."""

    role: str
    content: str
    tool_call_id: str | None = None
    name: str | None = None
    tool_calls: list[dict[str, Any]] | None = None


class ModelRequest(BaseModel):
    """Input to a model adapter call."""

    model: str = ""
    messages: list[ModelMessage]
    response_schema: dict[str, Any] | None = None
    tool_schemas: list[dict[str, Any]] | None = None
    max_output_tokens: int | None = None
    timeout_s: float = 120.0
    metadata: dict[str, Any] = Field(default_factory=dict)


UsageSource = Literal["provider_reported", "scripted_fixture", "unavailable"]
TotalTokensSource = Literal["provider_reported", "derived", "unavailable"]


class ModelUsage(BaseModel):
    """Normalized token usage and cost reported or supplied by one response."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    input_tokens: int | None = Field(default=None, strict=True, ge=0, le=TOKEN_INT_MAX)
    output_tokens: int | None = Field(default=None, strict=True, ge=0, le=TOKEN_INT_MAX)
    cached_input_tokens: int | None = Field(default=None, strict=True, ge=0, le=TOKEN_INT_MAX)
    cache_write_tokens: int | None = Field(default=None, strict=True, ge=0, le=TOKEN_INT_MAX)
    reasoning_tokens: int | None = Field(default=None, strict=True, ge=0, le=TOKEN_INT_MAX)
    total_tokens: int | None = Field(default=None, strict=True, ge=0, le=TOKEN_INT_MAX)
    total_tokens_source: TotalTokensSource = "unavailable"
    provider_reported_cost: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    provider_cost_currency: str | None = None
    source: UsageSource = "unavailable"
    semantics: str = "unknown"

    @field_validator("provider_reported_cost", mode="before")
    @classmethod
    def _validate_provider_cost(cls, value: Any) -> float | None:
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError("provider_reported_cost must be a finite number")
        try:
            number = float(value)
        except OverflowError as exc:
            raise ValueError("provider_reported_cost must be a finite number") from exc
        if not math.isfinite(number):
            raise ValueError("provider_reported_cost must be finite")
        return number

    @model_validator(mode="after")
    def _validate_token_subsets(self) -> Self:
        if (
            self.cached_input_tokens is not None
            and self.input_tokens is not None
            and self.cached_input_tokens > self.input_tokens
        ):
            raise ValueError("cached_input_tokens must not exceed input_tokens")
        if (
            self.reasoning_tokens is not None
            and self.output_tokens is not None
            and self.reasoning_tokens > self.output_tokens
        ):
            raise ValueError("reasoning_tokens must not exceed output_tokens")
        return self


class ModelResponse(BaseModel):
    """Output from a model adapter call."""

    content: str | None = None
    structured: Any | None = None
    tool_calls: list[dict[str, Any]] = Field(default_factory=list)
    tokens_in: int = Field(default=0, strict=True, ge=0, le=TOKEN_INT_MAX)
    tokens_out: int = Field(default=0, strict=True, ge=0, le=TOKEN_INT_MAX)
    finish_reason: str = "stop"
    usage: ModelUsage | None = None


@runtime_checkable
class ModelAdapter(Protocol):
    """Port implemented by live, scripted, and (later) fault-injecting adapters."""

    def complete(self, request: ModelRequest) -> ModelResponse: ...


__all__ = [
    "ModelAdapter",
    "ModelAdapterError",
    "ModelMessage",
    "ModelOutputInvalid",
    "ModelRequest",
    "ModelResponse",
    "ModelUnavailableError",
    "ModelUsage",
    "ScriptedFixtureMissing",
    "TotalTokensSource",
    "UsageSource",
]
