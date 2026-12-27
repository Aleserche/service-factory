"""Provider-usage normalization and validation without zero substitution."""

from __future__ import annotations

from typing import Any

from factory_harness.model.protocol import ModelUsage

OPENAI_CHAT_SEMANTICS = "openai_chat_completions_v1"


def _optional_non_negative_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, float) and value.is_integer() and value >= 0:
        return int(value)
    if isinstance(value, str):
        try:
            parsed = int(value)
        except ValueError:
            return None
        return parsed if parsed >= 0 else None
    return None


def _optional_cost(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        return number if number >= 0 else None
    return None


def _first_int(*values: Any) -> int | None:
    for value in values:
        parsed = _optional_non_negative_int(value)
        if parsed is not None:
            return parsed
    return None


def _valid_subset(value: int | None, total: int | None) -> int | None:
    if value is None or total is None:
        return None
    return value if value <= total else None


def parse_openai_chat_usage(raw: Any) -> ModelUsage:
    """Normalizes OpenAI-compatible usage semantics.

    `prompt_tokens` includes cached tokens and `completion_tokens` includes reasoning
    tokens; both are subset details and are never added to totals. `cache_write_tokens`
    is a separate optional class. Missing or invalid values remain None.
    """

    if not isinstance(raw, dict) or not raw:
        return ModelUsage(source="unavailable", semantics=OPENAI_CHAT_SEMANTICS)

    input_tokens = _first_int(raw.get("prompt_tokens"), raw.get("input_tokens"))
    output_tokens = _first_int(raw.get("completion_tokens"), raw.get("output_tokens"))

    prompt_details = raw.get("prompt_tokens_details")
    if not isinstance(prompt_details, dict):
        prompt_details = {}
    completion_details = raw.get("completion_tokens_details")
    if not isinstance(completion_details, dict):
        completion_details = {}

    cached_raw = _first_int(
        raw.get("cached_input_tokens"),
        prompt_details.get("cached_tokens"),
        raw.get("cached_tokens"),
    )
    reasoning_raw = _first_int(
        raw.get("reasoning_tokens"),
        completion_details.get("reasoning_tokens"),
    )
    cached_input_tokens = _valid_subset(cached_raw, input_tokens)
    reasoning_tokens = _valid_subset(reasoning_raw, output_tokens)
    cache_write_tokens = _first_int(
        raw.get("cache_write_tokens"),
        prompt_details.get("cache_write_tokens"),
    )

    provider_total = _optional_non_negative_int(raw.get("total_tokens"))
    if provider_total is not None:
        total_tokens = provider_total
        total_source = "provider_reported"
    elif input_tokens is not None and output_tokens is not None:
        total_tokens = input_tokens + output_tokens
        total_source = "derived"
    else:
        total_tokens = None
        total_source = "unavailable"

    currency = raw.get("provider_cost_currency")
    provider_cost = _optional_cost(raw.get("provider_reported_cost"))
    if provider_cost is None:
        currency = None
    elif not isinstance(currency, str) or not currency.strip():
        provider_cost = None
        currency = None
    else:
        currency = currency.strip()

    has_valid_field = any(
        value is not None
        for value in (
            input_tokens,
            output_tokens,
            cached_input_tokens,
            cache_write_tokens,
            reasoning_tokens,
            provider_total,
            provider_cost,
        )
    )
    return ModelUsage(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cached_input_tokens=cached_input_tokens,
        cache_write_tokens=cache_write_tokens,
        reasoning_tokens=reasoning_tokens,
        total_tokens=total_tokens,
        total_tokens_source=total_source,
        provider_reported_cost=provider_cost,
        provider_cost_currency=currency,
        source="provider_reported" if has_valid_field else "unavailable",
        semantics=OPENAI_CHAT_SEMANTICS,
    )


def usage_from_scripted_response(
    *,
    tokens_in: int | None,
    tokens_out: int | None,
    explicit: ModelUsage | None,
) -> ModelUsage:
    """Builds fixture usage; scripted values are never labelled provider-measured."""

    if explicit is not None:
        updates: dict[str, Any] = {}
        if explicit.semantics == "unknown":
            updates["semantics"] = "scripted_fixture_v1"
        if explicit.input_tokens is None and tokens_in is not None:
            updates["input_tokens"] = tokens_in
        if explicit.output_tokens is None and tokens_out is not None:
            updates["output_tokens"] = tokens_out
        merged = explicit.model_copy(update=updates)
        has_value = any(
            value is not None
            for value in (
                merged.input_tokens,
                merged.output_tokens,
                merged.cached_input_tokens,
                merged.cache_write_tokens,
                merged.reasoning_tokens,
                merged.total_tokens,
                merged.provider_reported_cost,
            )
        )
        merged = merged.model_copy(
            update={"source": "scripted_fixture" if has_value else "unavailable"}
        )
        return _with_derived_total(merged)
    if tokens_in is None and tokens_out is None:
        return ModelUsage(
            source="unavailable",
            semantics="scripted_fixture_v1",
        )
    return _with_derived_total(
        ModelUsage(
            input_tokens=tokens_in,
            output_tokens=tokens_out,
            source="scripted_fixture",
            semantics="scripted_fixture_v1",
        )
    )


def _with_derived_total(usage: ModelUsage) -> ModelUsage:
    if usage.total_tokens is not None:
        return usage
    if usage.input_tokens is None or usage.output_tokens is None:
        return usage
    return usage.model_copy(
        update={
            "total_tokens": usage.input_tokens + usage.output_tokens,
            "total_tokens_source": "derived",
        }
    )


__all__ = [
    "OPENAI_CHAT_SEMANTICS",
    "parse_openai_chat_usage",
    "usage_from_scripted_response",
]
