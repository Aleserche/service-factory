"""Model adapter port, live/scripted adapters and structured-call helper."""

from factory_harness.model.calls import StructuredCallResult, call_model_structured
from factory_harness.model.openai_compatible import OpenAICompatibleAdapter
from factory_harness.model.protocol import (
    ModelAdapter,
    ModelAdapterError,
    ModelMessage,
    ModelOutputInvalid,
    ModelRequest,
    ModelResponse,
    ModelUnavailableError,
    ScriptedFixtureMissing,
)
from factory_harness.model.scripted import ScriptedAdapter

__all__ = [
    "ModelAdapter",
    "ModelAdapterError",
    "ModelMessage",
    "ModelOutputInvalid",
    "ModelRequest",
    "ModelResponse",
    "ModelUnavailableError",
    "OpenAICompatibleAdapter",
    "ScriptedAdapter",
    "ScriptedFixtureMissing",
    "StructuredCallResult",
    "call_model_structured",
]
