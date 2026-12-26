"""Model adapter port: request/response protocol types, adapter interface and errors."""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable

from pydantic import BaseModel, Field


class ModelAdapterError(RuntimeError):
    """Base error for model adapter failures."""


class ModelUnavailableError(ModelAdapterError):
    """Raised when the model endpoint is unreachable, errors, or returns invalid output."""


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


class ModelResponse(BaseModel):
    """Output from a model adapter call."""

    content: str | None = None
    structured: Any | None = None
    tool_calls: list[dict[str, Any]] = Field(default_factory=list)
    tokens_in: int = 0
    tokens_out: int = 0
    finish_reason: str = "stop"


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
    "ScriptedFixtureMissing",
]
