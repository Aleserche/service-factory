from __future__ import annotations

import json
from pathlib import Path

import pytest
from factory_harness.economics.usage import parse_openai_chat_usage
from factory_harness.model import (
    ModelAdapterError,
    ModelMessage,
    ModelRequest,
    ModelResponse,
    ScriptedAdapter,
)


def test_parse_openai_usage_preserves_subsets_and_derives_missing_total() -> None:
    usage = parse_openai_chat_usage(
        {
            "prompt_tokens": 100,
            "completion_tokens": 40,
            "prompt_tokens_details": {"cached_tokens": 60, "cache_write_tokens": 5},
            "completion_tokens_details": {"reasoning_tokens": 12},
        }
    )
    assert usage.source == "provider_reported"
    assert usage.semantics == "openai_chat_completions_v1"
    assert usage.input_tokens == 100
    assert usage.output_tokens == 40
    assert usage.cached_input_tokens == 60
    assert usage.cache_write_tokens == 5
    assert usage.reasoning_tokens == 12
    assert usage.total_tokens == 140
    assert usage.total_tokens_source == "derived"
    assert usage.provider_reported_cost is None
    assert usage.provider_cost_currency is None


def test_parse_openai_usage_uses_provider_total_and_optional_provider_cost() -> None:
    usage = parse_openai_chat_usage(
        {
            "prompt_tokens": 100,
            "completion_tokens": 40,
            "total_tokens": 141,
            "provider_reported_cost": 0.25,
            "provider_cost_currency": "USD",
        }
    )
    assert usage.total_tokens == 141
    assert usage.total_tokens_source == "provider_reported"
    assert usage.provider_reported_cost == 0.25
    assert usage.provider_cost_currency == "USD"


def test_parse_openai_usage_missing_is_unavailable_not_zero() -> None:
    usage = parse_openai_chat_usage(None)
    assert usage.source == "unavailable"
    assert usage.input_tokens is None
    assert usage.output_tokens is None
    assert usage.cached_input_tokens is None
    assert usage.cache_write_tokens is None
    assert usage.reasoning_tokens is None
    assert usage.total_tokens is None
    assert usage.total_tokens_source == "unavailable"
    assert usage.provider_reported_cost is None


def test_parse_openai_usage_preserves_valid_secondary_fields_without_primary_counts() -> None:
    usage = parse_openai_chat_usage(
        {
            "total_tokens": 25,
            "cache_write_tokens": 4,
            "provider_reported_cost": 0.4,
            "provider_cost_currency": "USD",
        }
    )
    assert usage.source == "provider_reported"
    assert usage.input_tokens is None
    assert usage.output_tokens is None
    assert usage.cache_write_tokens == 4
    assert usage.total_tokens == 25
    assert usage.total_tokens_source == "provider_reported"
    assert usage.provider_reported_cost == 0.4
    assert usage.provider_cost_currency == "USD"


def test_parse_openai_usage_rejects_invalid_subset_values() -> None:
    usage = parse_openai_chat_usage(
        {
            "prompt_tokens": 10,
            "completion_tokens": 5,
            "prompt_tokens_details": {"cached_tokens": 11},
            "completion_tokens_details": {"reasoning_tokens": 6},
        }
    )
    assert usage.input_tokens == 10
    assert usage.output_tokens == 5
    assert usage.cached_input_tokens is None
    assert usage.reasoning_tokens is None
    assert usage.total_tokens == 15
    assert usage.total_tokens_source == "derived"


def test_openai_adapter_parses_usage_subsets_and_missing_usage(
    monkeypatch: object | None = None,
) -> None:
    from factory_harness.model.openai_compatible import OpenAICompatibleAdapter

    body = {
        "choices": [{"message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}],
        "usage": {
            "prompt_tokens": 20,
            "completion_tokens": 7,
            "total_tokens": 27,
            "prompt_tokens_details": {"cached_tokens": 5},
            "completion_tokens_details": {"reasoning_tokens": 2},
        },
    }
    request = ModelRequest(messages=[ModelMessage(role="user", content="hi")])
    response = OpenAICompatibleAdapter._parse_body(body, request)
    assert response.tokens_in == 20
    assert response.tokens_out == 7
    assert response.usage is not None
    assert response.usage.source == "provider_reported"
    assert response.usage.cached_input_tokens == 5
    assert response.usage.reasoning_tokens == 2
    assert response.usage.total_tokens == 27
    assert response.usage.total_tokens_source == "provider_reported"

    missing = OpenAICompatibleAdapter._parse_body(
        {"choices": [{"message": {"role": "assistant", "content": "ok"}}]}, request
    )
    assert missing.tokens_in == 0
    assert missing.tokens_out == 0
    assert missing.usage is not None
    assert missing.usage.source == "unavailable"
    assert missing.usage.input_tokens is None
    assert missing.usage.output_tokens is None


def test_scripted_adapter_marks_fixture_usage_without_claiming_measurement(
    tmp_path: Path,
) -> None:
    stage_dir = tmp_path / "scenario" / "spec_gate"
    stage_dir.mkdir(parents=True)
    (stage_dir / "1.json").write_text(
        json.dumps(
            {
                "structured": {"findings": []},
                "tokens_in": 10,
                "tokens_out": 2,
                "finish_reason": "stop",
                "tool_calls": [],
            }
        ),
        encoding="utf-8",
    )
    (stage_dir / "2.json").write_text(
        json.dumps(
            {
                "structured": {"findings": []},
                "usage": {
                    "input_tokens": 50,
                    "output_tokens": 8,
                    "cached_input_tokens": 20,
                    "reasoning_tokens": 1,
                    "total_tokens": 58,
                    "source": "scripted_fixture",
                },
                "finish_reason": "stop",
                "tool_calls": [],
            }
        ),
        encoding="utf-8",
    )
    adapter = ScriptedAdapter(tmp_path)

    first = adapter.complete(
        ModelRequest(
            messages=[ModelMessage(role="user", content="x")],
            metadata={
                "scenario": "scenario",
                "stage": "spec_gate",
                "model_call_index": 1,
            },
        )
    )
    assert first.usage is not None
    assert first.usage.source == "scripted_fixture"
    assert first.usage.input_tokens == 10
    assert first.usage.output_tokens == 2
    assert first.usage.total_tokens == 12
    assert first.usage.total_tokens_source == "derived"

    second = adapter.complete(
        ModelRequest(
            messages=[ModelMessage(role="user", content="x")],
            metadata={
                "scenario": "scenario",
                "stage": "spec_gate",
                "model_call_index": 2,
            },
        )
    )
    assert second.usage is not None
    assert second.usage.source == "scripted_fixture"
    assert second.usage.cached_input_tokens == 20
    assert second.usage.reasoning_tokens == 1
    assert second.usage.total_tokens == 58


def test_openai_invalid_response_payload_preserves_parsed_usage() -> None:
    from factory_harness.model import ModelUnavailableError
    from factory_harness.model.openai_compatible import OpenAICompatibleAdapter

    request = ModelRequest(messages=[ModelMessage(role="user", content="hi")])
    try:
        OpenAICompatibleAdapter._parse_body(
            {
                "choices": [],
                "usage": {"prompt_tokens": 9, "completion_tokens": 3, "total_tokens": 12},
            },
            request,
        )
    except ModelUnavailableError as exc:
        assert exc.usage is not None
        assert exc.usage.input_tokens == 9
        assert exc.usage.output_tokens == 3
        assert exc.usage.total_tokens == 12
    else:  # pragma: no cover
        raise AssertionError("invalid choices should raise ModelUnavailableError")


def test_scripted_fixture_without_usage_fields_is_unavailable_not_zero(tmp_path: Path) -> None:
    stage_dir = tmp_path / "scenario" / "spec_gate"
    stage_dir.mkdir(parents=True)
    (stage_dir / "1.json").write_text(
        json.dumps({"structured": {"findings": []}, "finish_reason": "stop", "tool_calls": []}),
        encoding="utf-8",
    )
    (stage_dir / "2.json").write_text(
        json.dumps(
            {
                "structured": {"findings": []},
                "tokens_in": 7,
                "tokens_out": 3,
                "usage": {"input_tokens": 5, "source": "scripted_fixture"},
                "finish_reason": "stop",
                "tool_calls": [],
            }
        ),
        encoding="utf-8",
    )
    adapter = ScriptedAdapter(tmp_path)
    first = adapter.complete(
        ModelRequest(
            messages=[ModelMessage(role="user", content="x")],
            metadata={"scenario": "scenario", "stage": "spec_gate", "model_call_index": 1},
        )
    )
    assert first.usage is not None
    assert first.usage.source == "unavailable"
    assert first.usage.input_tokens is None
    assert first.usage.output_tokens is None

    second = adapter.complete(
        ModelRequest(
            messages=[ModelMessage(role="user", content="x")],
            metadata={"scenario": "scenario", "stage": "spec_gate", "model_call_index": 2},
        )
    )
    assert second.usage is not None
    assert second.usage.source == "scripted_fixture"
    assert second.usage.input_tokens == 5
    assert second.usage.output_tokens == 3
    assert second.usage.total_tokens == 8


def test_scripted_fixture_invalid_negative_tokens_are_rejected(tmp_path: Path) -> None:
    stage_dir = tmp_path / "scenario" / "spec_gate"
    stage_dir.mkdir(parents=True)
    (stage_dir / "1.json").write_text(
        json.dumps(
            {
                "structured": {"findings": []},
                "tokens_in": -50,
                "usage": {"input_tokens": None, "output_tokens": 5},
                "finish_reason": "stop",
                "tool_calls": [],
            }
        ),
        encoding="utf-8",
    )
    adapter = ScriptedAdapter(tmp_path)
    with pytest.raises(ModelAdapterError):
        adapter.complete(
            ModelRequest(
                messages=[ModelMessage(role="user", content="x")],
                metadata={"scenario": "scenario", "stage": "spec_gate", "model_call_index": 1},
            )
        )


def test_usage_rejects_invalid_subsets_and_storage_overflow() -> None:
    from factory_harness.model.protocol import TOKEN_INT_MAX, ModelUsage
    from factory_harness.model.usage import usage_from_scripted_response

    with pytest.raises(ValueError):
        ModelUsage(input_tokens=4, output_tokens=5, cached_input_tokens=40)
    with pytest.raises(ValueError):
        ModelUsage(input_tokens=5, output_tokens=3, reasoning_tokens=30)
    with pytest.raises(ValueError):
        ModelUsage(input_tokens=TOKEN_INT_MAX + 1)
    with pytest.raises(ValueError):
        ModelUsage(total_tokens=TOKEN_INT_MAX + 1)
    with pytest.raises(ValueError):
        usage_from_scripted_response(tokens_in=TOKEN_INT_MAX, tokens_out=1, explicit=None)


def test_scripted_fixture_rejects_invalid_subset_and_overflow_after_merge(
    tmp_path: Path,
) -> None:
    from factory_harness.model.protocol import TOKEN_INT_MAX

    cases = [
        {
            "structured": {"findings": []},
            "tokens_in": 4,
            "tokens_out": 5,
            "usage": {
                "input_tokens": None,
                "output_tokens": 5,
                "cached_input_tokens": 40,
                "source": "scripted_fixture",
            },
            "finish_reason": "stop",
            "tool_calls": [],
        },
        {
            "structured": {"findings": []},
            "tokens_in": 5,
            "tokens_out": 3,
            "usage": {
                "input_tokens": 5,
                "output_tokens": 3,
                "reasoning_tokens": 30,
                "source": "scripted_fixture",
            },
            "finish_reason": "stop",
            "tool_calls": [],
        },
        {
            "structured": {"findings": []},
            "tokens_in": TOKEN_INT_MAX,
            "tokens_out": 1,
            "finish_reason": "stop",
            "tool_calls": [],
        },
    ]
    adapter = ScriptedAdapter(tmp_path)
    for index, payload in enumerate(cases, start=1):
        scenario = f"invalid-{index}"
        stage_dir = tmp_path / scenario / "spec_gate"
        stage_dir.mkdir(parents=True)
        (stage_dir / "1.json").write_text(json.dumps(payload), encoding="utf-8")
        with pytest.raises(ModelAdapterError):
            adapter.complete(
                ModelRequest(
                    messages=[ModelMessage(role="user", content="x")],
                    metadata={
                        "scenario": scenario,
                        "stage": "spec_gate",
                        "model_call_index": 1,
                    },
                )
            )


def test_usage_rejects_lax_coercions_and_nonfinite_cost() -> None:
    from factory_harness.model.protocol import ModelUsage

    for payload in (
        {"input_tokens": True},
        {"input_tokens": "2"},
        {"input_tokens": 2.0},
        {"provider_reported_cost": float("inf")},
        {"provider_reported_cost": 10**400},
    ):
        with pytest.raises(ValueError):
            ModelUsage.model_validate(payload)
    for raw_cost in (float("inf"), 10**400):
        parsed = parse_openai_chat_usage(
            {
                "prompt_tokens": 5,
                "completion_tokens": 2,
                "provider_reported_cost": raw_cost,
                "provider_cost_currency": "USD",
            }
        )
        assert parsed.provider_reported_cost is None
        assert parsed.provider_cost_currency is None


def test_scripted_fixture_rejects_lax_numeric_types_and_infinite_cost(
    tmp_path: Path,
) -> None:
    cases = [
        {
            "structured": {"findings": []},
            "tokens_in": True,
            "tokens_out": 2,
            "finish_reason": "stop",
            "tool_calls": [],
        },
        {
            "structured": {"findings": []},
            "tokens_in": "2",
            "tokens_out": 2,
            "finish_reason": "stop",
            "tool_calls": [],
        },
        {
            "structured": {"findings": []},
            "tokens_in": 2.0,
            "tokens_out": 2,
            "finish_reason": "stop",
            "tool_calls": [],
        },
        {
            "structured": {"findings": []},
            "tokens_in": 2,
            "tokens_out": 2,
            "usage": {
                "input_tokens": True,
                "output_tokens": 2,
                "source": "scripted_fixture",
            },
            "finish_reason": "stop",
            "tool_calls": [],
        },
        {
            "structured": {"findings": []},
            "tokens_in": 2,
            "tokens_out": 2,
            "usage": {
                "input_tokens": 2,
                "output_tokens": 2,
                "provider_reported_cost": float("inf"),
                "source": "scripted_fixture",
            },
            "finish_reason": "stop",
            "tool_calls": [],
        },
        {
            "structured": {"findings": []},
            "tokens_in": 2,
            "tokens_out": 2,
            "usage": {
                "input_tokens": 2,
                "output_tokens": 2,
                "provider_reported_cost": 10**400,
                "source": "scripted_fixture",
            },
            "finish_reason": "stop",
            "tool_calls": [],
        },
    ]
    adapter = ScriptedAdapter(tmp_path)
    for index, payload in enumerate(cases, start=1):
        scenario = f"lax-{index}"
        stage_dir = tmp_path / scenario / "spec_gate"
        stage_dir.mkdir(parents=True)
        (stage_dir / "1.json").write_text(json.dumps(payload), encoding="utf-8")
        with pytest.raises(ModelAdapterError):
            adapter.complete(
                ModelRequest(
                    messages=[ModelMessage(role="user", content="x")],
                    metadata={
                        "scenario": scenario,
                        "stage": "spec_gate",
                        "model_call_index": 1,
                    },
                )
            )


def test_model_response_defaults_are_backwards_compatible() -> None:
    response = ModelResponse()
    assert response.tokens_in == 0
    assert response.tokens_out == 0
    assert response.usage is None
