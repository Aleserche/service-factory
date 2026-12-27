"""Model adapter port, live/scripted adapters and structured-call helper."""

from factory_harness.model.calls import StructuredCallResult, call_model_structured
from factory_harness.model.openai_compatible import OpenAICompatibleAdapter
from factory_harness.model.opencode import OPENCODE_DEFAULT_BASE_URL, OpenCodeAdapter
from factory_harness.model.protocol import (
    ModelAdapter,
    ModelAdapterError,
    ModelMessage,
    ModelOutputInvalid,
    ModelRequest,
    ModelResponse,
    ModelUnavailableError,
    ModelUsage,
    ScriptedFixtureMissing,
)
from factory_harness.model.routing import RoutingAdapter
from factory_harness.model.scripted import ScriptedAdapter

__all__ = [
    "ModelAdapter",
    "ModelAdapterError",
    "ModelMessage",
    "ModelOutputInvalid",
    "ModelRequest",
    "ModelResponse",
    "ModelUnavailableError",
    "ModelUsage",
    "OpenAICompatibleAdapter",
    "OPENCODE_DEFAULT_BASE_URL",
    "OpenCodeAdapter",
    "RoutingAdapter",
    "ScriptedAdapter",
    "ScriptedFixtureMissing",
    "StructuredCallResult",
    "call_model_structured",
]
