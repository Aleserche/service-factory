from __future__ import annotations

import pytest
from factory_harness.model import (
    ModelAdapter,
    ModelAdapterError,
    ModelMessage,
    ModelOutputInvalid,
    ModelRequest,
    ModelResponse,
    ModelUnavailableError,
    ScriptedFixtureMissing,
)
from factory_harness.model import protocol as protocol_module
from pydantic import ValidationError


class _StubAdapter:
    def __init__(self) -> None:
        self.requests: list[ModelRequest] = []

    def complete(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        return ModelResponse(
            content="ok",
            structured={"findings": []},
            tokens_in=3,
            tokens_out=1,
            finish_reason="stop",
        )


def test_model_protocol_request_and_response_defaults() -> None:
    message = ModelMessage(role="system", content="review the spec")
    request = ModelRequest(messages=[message])
    assert request.model == ""
    assert request.messages == [message]
    assert request.response_schema is None
    assert request.tool_schemas is None
    assert request.max_output_tokens is None
    assert request.timeout_s == 120.0
    assert request.metadata == {}

    response = ModelResponse()
    assert response.content is None
    assert response.structured is None
    assert response.tool_calls == []
    assert response.tokens_in == 0
    assert response.tokens_out == 0
    assert response.finish_reason == "stop"


def test_model_protocol_full_roundtrip_and_validation() -> None:
    request = ModelRequest(
        model="alias-from-config",
        messages=[
            ModelMessage(role="system", content="system prompt"),
            ModelMessage(role="user", content="spec data"),
        ],
        response_schema={"type": "object", "properties": {"findings": {"type": "array"}}},
        tool_schemas=[{"type": "function", "function": {"name": "read_file"}}],
        max_output_tokens=512,
        timeout_s=30.0,
        metadata={
            "run_id": "run-1",
            "stage": "spec_gate",
            "attempt": 1,
            "model_call_index": 1,
            "scenario": "default",
        },
    )
    payload = request.model_dump(mode="json")
    assert ModelRequest.model_validate(payload) == request

    response = ModelResponse(
        content='{"findings": []}',
        structured={"findings": []},
        tool_calls=[{"id": "call-1", "type": "function"}],
        tokens_in=10,
        tokens_out=2,
        finish_reason="stop",
    )
    assert ModelResponse.model_validate(response.model_dump(mode="json")) == response

    with pytest.raises(ValidationError):
        ModelRequest.model_validate({})
    with pytest.raises(ValidationError):
        ModelMessage.model_validate({"role": "user"})
    with pytest.raises(ValidationError):
        ModelRequest.model_validate({"messages": "not-a-list"})


def test_adapter_protocol_accepts_stub() -> None:
    adapter: ModelAdapter = _StubAdapter()
    assert isinstance(adapter, protocol_module.ModelAdapter)
    response = adapter.complete(ModelRequest(messages=[ModelMessage(role="user", content="hi")]))
    assert response.structured == {"findings": []}


def test_model_error_hierarchy_and_last_error() -> None:
    assert issubclass(ModelAdapterError, RuntimeError)
    assert issubclass(ModelUnavailableError, ModelAdapterError)
    assert issubclass(ScriptedFixtureMissing, ModelAdapterError)
    assert issubclass(ModelOutputInvalid, RuntimeError)

    invalid = ModelOutputInvalid(last_error="findings missing")
    assert invalid.last_error == "findings missing"
    assert invalid.error_code == "model_output_invalid"
    assert "findings missing" in str(invalid)

    coverage_invalid = ModelOutputInvalid(
        last_error="missing operation POST /ping",
        error_code="plan_coverage_invalid",
    )
    assert coverage_invalid.last_error == "missing operation POST /ping"
    assert coverage_invalid.error_code == "plan_coverage_invalid"

    plain = ModelOutputInvalid()
    assert plain.last_error is None
    assert plain.error_code == "model_output_invalid"
    assert str(plain) == "model output invalid"
