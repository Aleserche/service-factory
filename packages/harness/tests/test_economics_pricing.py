from __future__ import annotations

import copy
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from factory_harness.economics.pricing import (
    PricingCatalog,
    PricingEntry,
    estimate_request_cost,
    evaluate_request_costs,
    load_pricing_catalog,
)
from pydantic import ValidationError


def _entry(**overrides: Any) -> PricingEntry:
    data: dict[str, Any] = {
        "provider": "openai",
        "model_id": "gpt-test",
        "billing_mode": "payg",
    }
    data.update(overrides)
    return PricingEntry(**data)


def test_payg_with_cached_input_and_billed_separately_reasoning() -> None:
    entry = _entry(
        input_per_million=10.0,
        cached_input_per_million=1.0,
        output_per_million=20.0,
        reasoning_per_million=30.0,
        reasoning_billed_separately=True,
        per_request=0.01,
        source="test-catalog",
    )
    request = {
        "input_tokens": 1_000_000,
        "cached_input_tokens": 200_000,
        "output_tokens": 500_000,
        "reasoning_tokens": 100_000,
        "provider_reported_cost": 1.5,
        "provider_cost_currency": "USD",
        "usage_source": "provider_reported",
    }
    original = copy.deepcopy(request)

    result = estimate_request_cost(request, entry)

    assert result["status"] == "estimated"
    assert result["reason"] is None
    assert result["billing_mode"] == "payg"
    assert result["currency"] == "USD"
    assert result["estimated_cost"] == pytest.approx(19.21)
    assert result["estimated_cost_usd"] == pytest.approx(19.21)
    assert result["marginal_cost"] == pytest.approx(19.21)
    assert result["allocated_cost"] is None
    assert result["effective_cost"] == pytest.approx(19.21)
    assert result["effective_cost_usd"] == pytest.approx(19.21)
    assert result["credit_consumption"] is None
    assert result["provider_reported_cost"] == 1.5
    assert result["provider_reported_currency"] == "USD"
    assert result["entry_source"] == "test-catalog"
    assert result["components"]["input"] == pytest.approx(8.0)
    assert result["components"]["cached_input"] == pytest.approx(0.2)
    assert result["components"]["output"] == pytest.approx(8.0)
    assert result["components"]["reasoning"] == pytest.approx(3.0)
    assert result["components"]["per_request"] == pytest.approx(0.01)
    assert request == original


def test_payg_reasoning_included_in_output_unless_billed_separately() -> None:
    entry = _entry(
        input_per_million=10.0,
        output_per_million=20.0,
        reasoning_per_million=30.0,
        reasoning_billed_separately=False,
    )
    request = {
        "input_tokens": 1_000_000,
        "output_tokens": 500_000,
        "reasoning_tokens": 100_000,
    }

    result = estimate_request_cost(request, entry)

    assert result["status"] == "estimated"
    assert result["estimated_cost"] == pytest.approx(20.0)
    assert result["components"]["output"] == pytest.approx(10.0)
    assert "reasoning" not in result["components"]


def test_payg_missing_cached_tokens_with_cached_rate_is_unavailable() -> None:
    entry = _entry(
        input_per_million=10.0,
        cached_input_per_million=1.0,
        output_per_million=20.0,
    )
    request = {"input_tokens": 1000, "output_tokens": 500}

    result = estimate_request_cost(request, entry)

    assert result["status"] == "unavailable"
    assert result["reason"] == "cached_tokens_unavailable"
    assert result["estimated_cost"] is None
    assert result["estimated_cost_usd"] is None
    assert result["effective_cost"] is None


def test_payg_cached_tokens_greater_than_input_is_unavailable() -> None:
    entry = _entry(
        input_per_million=10.0,
        cached_input_per_million=1.0,
        output_per_million=20.0,
    )
    request = {
        "input_tokens": 1000,
        "cached_input_tokens": 1500,
        "output_tokens": 500,
    }

    result = estimate_request_cost(request, entry)

    assert result["status"] == "unavailable"
    assert result["reason"] == "cached_tokens_unavailable"


def test_payg_missing_usage_is_unavailable_not_zero() -> None:
    entry = _entry(input_per_million=10.0, output_per_million=20.0)

    result = estimate_request_cost(
        {"provider_reported_cost": 0.4, "provider_cost_currency": "USD"}, entry
    )

    assert result["status"] == "unavailable"
    assert result["reason"] == "usage_unavailable"
    assert result["estimated_cost"] is None
    assert result["estimated_cost_usd"] is None
    assert result["provider_reported_cost"] == 0.4
    assert result["provider_reported_currency"] == "USD"


def test_payg_none_usage_values_are_unavailable() -> None:
    entry = _entry(input_per_million=10.0, output_per_million=20.0)

    result = estimate_request_cost(
        {"input_tokens": None, "output_tokens": 10, "total_tokens": None}, entry
    )

    assert result["status"] == "unavailable"
    assert result["reason"] == "usage_unavailable"
    assert result["estimated_cost"] is None


def test_payg_missing_rates_are_unavailable() -> None:
    entry = _entry(input_per_million=10.0)
    result = estimate_request_cost({"input_tokens": 10, "output_tokens": 5}, entry)
    assert result["status"] == "unavailable"
    assert result["reason"] == "rate_unavailable"
    assert result["estimated_cost"] is None


def test_payg_cache_write_measured_without_rate_is_unavailable() -> None:
    entry = _entry(input_per_million=10.0, output_per_million=20.0)
    request = {"input_tokens": 1000, "output_tokens": 500, "cache_write_tokens": 100}

    result = estimate_request_cost(request, entry)

    assert result["status"] == "unavailable"
    assert result["reason"] == "cache_write_rate_unavailable"
    assert result["estimated_cost"] is None


def test_payg_cache_write_rate_requires_tokens_and_bills_separately() -> None:
    entry = _entry(
        input_per_million=10.0,
        output_per_million=20.0,
        cache_write_per_million=5.0,
    )
    missing = estimate_request_cost({"input_tokens": 1000, "output_tokens": 500}, entry)
    assert missing["status"] == "unavailable"
    assert missing["reason"] == "cache_write_tokens_unavailable"

    present = estimate_request_cost(
        {"input_tokens": 1_000_000, "output_tokens": 500_000, "cache_write_tokens": 200_000},
        entry,
    )
    assert present["status"] == "estimated"
    # cache write is a separate class, never added to input
    assert present["components"]["input"] == pytest.approx(10.0)
    assert present["components"]["cache_write"] == pytest.approx(1.0)
    assert present["components"]["output"] == pytest.approx(10.0)
    assert present["estimated_cost"] == pytest.approx(21.0)


def test_payg_billed_separately_reasoning_requires_rate_and_tokens() -> None:
    missing_rate = _entry(
        input_per_million=10.0,
        output_per_million=20.0,
        reasoning_billed_separately=True,
    )
    result = estimate_request_cost(
        {"input_tokens": 100, "output_tokens": 50, "reasoning_tokens": 10},
        missing_rate,
    )
    assert result["status"] == "unavailable"
    assert result["reason"] == "rate_unavailable"

    missing_tokens = _entry(
        input_per_million=10.0,
        output_per_million=20.0,
        reasoning_per_million=30.0,
        reasoning_billed_separately=True,
    )
    result = estimate_request_cost(
        {"input_tokens": 100, "output_tokens": 50},
        missing_tokens,
    )
    assert result["status"] == "unavailable"
    assert result["reason"] == "reasoning_tokens_unavailable"

    invalid_tokens = estimate_request_cost(
        {"input_tokens": 100, "output_tokens": 50, "reasoning_tokens": 60},
        missing_tokens,
    )
    assert invalid_tokens["status"] == "unavailable"
    assert invalid_tokens["reason"] == "reasoning_tokens_unavailable"


@pytest.mark.parametrize("billing_mode", ["free", "local"])
def test_free_and_local_are_zero_marginal_with_tokens_retained(billing_mode: str) -> None:
    entry = _entry(billing_mode=billing_mode)
    request = {"input_tokens": 100, "output_tokens": 50, "total_tokens": 150}
    original = copy.deepcopy(request)

    result = estimate_request_cost(request, entry)

    assert result["status"] == "zero_marginal"
    assert result["reason"] is None
    assert result["billing_mode"] == billing_mode
    assert result["estimated_cost"] == 0.0
    assert result["estimated_cost_usd"] == 0.0
    assert result["marginal_cost"] == 0.0
    assert result["allocated_cost"] == 0.0
    assert result["effective_cost"] == 0.0
    assert result["effective_cost_usd"] == 0.0
    assert result["quota_consumption"] == 150
    assert result["quota_unit"] == "tokens"
    assert result["credit_consumption"] is None
    assert request == original


def test_free_cost_without_usage_is_zero_marginal() -> None:
    entry = _entry(billing_mode="free")

    result = estimate_request_cost({}, entry)

    assert result["status"] == "zero_marginal"
    assert result["estimated_cost"] == 0.0
    assert result["quota_consumption"] is None
    assert result["quota_unit"] is None


def test_subscription_without_explicit_price_is_unavailable_not_free() -> None:
    entry = _entry(billing_mode="subscription", currency="USD")
    request = {
        "input_tokens": 100,
        "output_tokens": 200,
        "total_tokens": 300,
    }
    original = copy.deepcopy(request)

    result = estimate_request_cost(request, entry)

    assert result["status"] == "unavailable"
    assert result["reason"] == "subscription_price_unavailable"
    assert result["billing_mode"] == "subscription"
    assert result["marginal_cost"] is None
    assert result["allocated_cost"] is None
    assert result["estimated_cost"] is None
    assert result["effective_cost"] is None
    assert result["effective_cost_usd"] is None
    assert result["quota_consumption"] == 300
    assert result["quota_unit"] == "tokens"
    assert request == original


def test_subscription_explicit_allocated_without_marginal_is_available() -> None:
    entry = _entry(billing_mode="subscription", allocated_per_request=2.5, currency="USD")
    result = estimate_request_cost({"total_tokens": 10}, entry)
    assert result["status"] == "estimated"
    assert result["marginal_cost"] is None
    assert result["allocated_cost"] == pytest.approx(2.5)
    assert result["estimated_cost"] == pytest.approx(2.5)
    assert result["effective_cost"] == pytest.approx(2.5)


def test_subscription_explicit_allocated_and_quota_unit() -> None:
    entry = _entry(
        billing_mode="subscription",
        per_request=0.2,
        allocated_per_request=12.5,
        quota_per_request=3.0,
        quota_unit="requests",
    )

    result = estimate_request_cost({"total_tokens": 42}, entry)

    assert result["status"] == "estimated"
    assert result["marginal_cost"] == pytest.approx(0.2)
    assert result["allocated_cost"] == pytest.approx(12.5)
    assert result["estimated_cost"] == pytest.approx(12.5)
    assert result["effective_cost"] == pytest.approx(12.5)
    assert result["effective_cost_usd"] == pytest.approx(12.5)
    assert result["quota_consumption"] == pytest.approx(3.0)
    assert result["quota_unit"] == "requests"


def test_subscription_quota_defaults_and_explicit_marginal_zero() -> None:
    entry = _entry(
        billing_mode="subscription",
        per_request=0.0,
        quota_per_request=2.0,
    )

    result = estimate_request_cost({"input_tokens": 10, "output_tokens": 5}, entry)

    assert result["status"] == "zero_marginal"
    assert result["marginal_cost"] == 0.0
    assert result["estimated_cost"] == 0.0
    assert result["effective_cost"] == 0.0
    assert result["quota_consumption"] == pytest.approx(2.0)
    assert result["quota_unit"] == "quota_units"


def test_subscription_zero_allocation_with_positive_marginal_is_not_zero_marginal() -> None:
    entry = _entry(
        billing_mode="subscription",
        per_request=2.0,
        allocated_per_request=0.0,
    )
    result = estimate_request_cost({"total_tokens": 10}, entry)
    assert result["status"] == "estimated"
    assert result["marginal_cost"] == pytest.approx(2.0)
    assert result["allocated_cost"] == pytest.approx(0.0)
    assert result["effective_cost"] == pytest.approx(0.0)


def test_subscription_configured_quota_unit_does_not_relabel_unconverted_tokens() -> None:
    entry = _entry(
        billing_mode="subscription",
        per_request=0.1,
        quota_unit="requests",
    )
    result = estimate_request_cost({"total_tokens": 150}, entry)
    assert result["quota_consumption"] == 150
    assert result["quota_unit"] == "tokens"


def test_unsafe_currency_quota_and_provider_currency_labels_are_sanitized() -> None:
    entry = _entry(
        billing_mode="subscription",
        per_request=1.0,
        currency="https://example.com/currency",
        quota_per_request=2.0,
        quota_unit="/home/alice/quota",
    )
    request = {
        "total_tokens": 10,
        "provider_reported_cost": 1.0,
        "provider_cost_currency": "/home/alice/cost-currency",
    }
    result = estimate_request_cost(request, entry)
    assert result["currency"].startswith("redacted_reference_")
    assert result["quota_unit"].startswith("redacted_reference_")
    assert result["provider_reported_currency"].startswith("redacted_reference_")


def test_distinct_unsafe_currency_and_quota_labels_remain_distinct() -> None:
    first = estimate_request_cost(
        {"total_tokens": 10},
        _entry(
            billing_mode="subscription",
            per_request=1.0,
            currency="https://example.com/currency-a",
            quota_per_request=1.0,
            quota_unit="/home/alice/quota-a",
        ),
    )
    second = estimate_request_cost(
        {"total_tokens": 10},
        _entry(
            billing_mode="subscription",
            per_request=1.0,
            currency="https://example.com/currency-b",
            quota_per_request=1.0,
            quota_unit="/home/alice/quota-b",
        ),
    )
    assert first["currency"].startswith("redacted_reference_")
    assert second["currency"].startswith("redacted_reference_")
    assert first["currency"] != second["currency"]
    assert first["quota_unit"] != second["quota_unit"]
    assert first["quota_unit"].startswith("redacted_reference_")
    assert second["quota_unit"].startswith("redacted_reference_")


def test_unsafe_pricing_provenance_is_replaced_with_safe_reference() -> None:
    catalog = PricingCatalog(
        pricing_version="file:/tmp/pricing-v1.json",
        source="https://example.com/rates.json",
        entries=[
            _entry(
                input_per_million=1.0,
                output_per_million=2.0,
                source="/home/alice/rate-card.json",
            )
        ],
    )
    results = evaluate_request_costs(
        [{"provider": "openai", "model_id": "gpt-test", "input_tokens": 10, "output_tokens": 5}],
        catalog,
    )
    result = results[0]
    rendered = json.dumps(result)
    assert "/tmp/" not in rendered
    assert "/home/" not in rendered
    assert "https://" not in rendered
    assert result["pricing_version"].startswith("redacted_reference_")
    assert result["pricing_source"].startswith("redacted_reference_")
    assert result["entry_source"].startswith("redacted_reference_")
    assert result["status"] == "estimated"


def test_credit_consumption_separate_from_usd_without_conversion() -> None:
    entry = _entry(
        billing_mode="credit",
        currency="credits",
        per_request=4.0,
    )

    result = estimate_request_cost({"total_tokens": 100}, entry)

    assert result["status"] == "estimated"
    assert result["currency"] == "credits"
    assert result["estimated_cost"] == pytest.approx(4.0)
    assert result["credit_consumption"] == pytest.approx(4.0)
    assert result["estimated_cost_usd"] is None
    assert result["effective_cost"] == pytest.approx(4.0)
    assert result["effective_cost_usd"] is None


def test_credit_consumption_converts_with_explicit_credit_usd_value() -> None:
    entry = _entry(
        billing_mode="credit",
        currency="credits",
        input_per_million=2.0,
        output_per_million=4.0,
        credit_usd_value=0.25,
    )
    request = {"input_tokens": 1_000_000, "output_tokens": 500_000}

    result = estimate_request_cost(request, entry)

    # 2.0 + 2.0 = 4.0 credits, 4.0 * 0.25 = 1.0 USD
    assert result["status"] == "estimated"
    assert result["estimated_cost"] == pytest.approx(4.0)
    assert result["credit_consumption"] == pytest.approx(4.0)
    assert result["estimated_cost_usd"] == pytest.approx(1.0)
    assert result["effective_cost_usd"] == pytest.approx(1.0)


def test_credit_without_rates_or_per_request_is_unavailable() -> None:
    entry = _entry(billing_mode="credit", currency="credits")

    result = estimate_request_cost({"input_tokens": 10, "output_tokens": 5}, entry)

    assert result["status"] == "unavailable"
    assert result["reason"] == "rate_unavailable"
    assert result["estimated_cost"] is None
    assert result["credit_consumption"] is None


def test_credit_token_rules_missing_tokens_unavailable() -> None:
    entry = _entry(
        billing_mode="credit",
        currency="credits",
        input_per_million=2.0,
        output_per_million=4.0,
    )

    result = estimate_request_cost({"input_tokens": 10}, entry)

    assert result["status"] == "unavailable"
    assert result["reason"] == "usage_unavailable"


def test_credit_cache_write_measured_without_rate_unavailable() -> None:
    entry = _entry(
        billing_mode="credit",
        currency="credits",
        per_request=1.0,
    )

    result = estimate_request_cost(
        {"cache_write_tokens": 10},
        entry,
    )

    assert result["status"] == "unavailable"
    assert result["reason"] == "cache_write_rate_unavailable"


def test_evaluate_request_costs_matches_entries_and_keeps_provider_cost() -> None:
    catalog = PricingCatalog(
        pricing_version="2026-12-27",
        source="catalog-source",
        entries=[
            _entry(
                model_id="priced",
                input_per_million=10.0,
                output_per_million=20.0,
                source="entry-source",
            )
        ],
    )
    requests = [
        {
            "provider": "openai",
            "model_id": "priced",
            "input_tokens": 1_000_000,
            "output_tokens": 1_000_000,
        },
        {
            "provider": "openai",
            "model_id": "missing",
            "input_tokens": 10,
            "output_tokens": 5,
            "provider_reported_cost": 0.7,
            "provider_cost_currency": "EUR",
        },
        SimpleNamespace(
            provider="openai",
            model_id="priced",
            input_tokens=1_000_000,
            output_tokens=0,
        ),
    ]

    results = evaluate_request_costs(requests, catalog)

    assert len(results) == 3
    assert results[0]["status"] == "estimated"
    assert results[0]["estimated_cost"] == pytest.approx(30.0)
    assert results[0]["pricing_version"] == "2026-12-27"
    assert results[0]["pricing_source"] == "entry-source"
    assert results[0]["entry_source"] == "entry-source"

    assert results[1]["status"] == "unavailable"
    assert results[1]["reason"] == "no_pricing_entry"
    assert results[1]["estimated_cost"] is None
    assert results[1]["estimated_cost_usd"] is None
    assert results[1]["effective_cost"] is None
    assert results[1]["provider_reported_cost"] == 0.7
    assert results[1]["provider_reported_currency"] == "EUR"
    assert results[1]["pricing_version"] == "2026-12-27"
    assert results[1]["pricing_source"] == "catalog-source"

    assert results[2]["status"] == "estimated"
    assert results[2]["estimated_cost"] == pytest.approx(10.0)
    assert results[2]["pricing_source"] == "entry-source"


def test_evaluate_request_costs_with_no_catalog_is_unavailable() -> None:
    request = {
        "provider": "openai",
        "model_id": "gpt-test",
        "input_tokens": 10,
        "output_tokens": 5,
        "provider_reported_cost": 0.3,
        "provider_cost_currency": "USD",
    }

    results = evaluate_request_costs([request], None)

    assert len(results) == 1
    result = results[0]
    assert result["status"] == "unavailable"
    assert result["reason"] == "no_pricing_catalog"
    assert result["estimated_cost"] is None
    assert result["estimated_cost_usd"] is None
    assert result["marginal_cost"] is None
    assert result["allocated_cost"] is None
    assert result["effective_cost"] is None
    assert result["effective_cost_usd"] is None
    assert result["provider_reported_cost"] == 0.3
    assert result["provider_reported_currency"] == "USD"
    assert result["pricing_version"] is None
    assert result["pricing_source"] is None


def test_pricing_version_change_reprices_without_mutating_usage() -> None:
    request = {
        "provider": "openai",
        "model_id": "gpt-test",
        "input_tokens": 1_000_000,
        "output_tokens": 1_000_000,
        "total_tokens": 2_000_000,
        "usage_source": "provider_reported",
    }
    snapshot = copy.deepcopy(request)
    v1 = PricingCatalog(
        pricing_version="v1",
        source="catalog",
        entries=[_entry(input_per_million=1.0, output_per_million=2.0)],
    )
    v2 = PricingCatalog(
        pricing_version="v2",
        source="catalog",
        entries=[_entry(input_per_million=3.0, output_per_million=4.0)],
    )

    first = evaluate_request_costs([request], v1)[0]
    second = evaluate_request_costs([request], v2)[0]

    assert first["pricing_version"] == "v1"
    assert first["estimated_cost"] == pytest.approx(3.0)
    assert second["pricing_version"] == "v2"
    assert second["estimated_cost"] == pytest.approx(7.0)
    assert first["pricing_source"] == "catalog"
    assert second["pricing_source"] == "catalog"
    assert request == snapshot


def test_pricing_catalog_rejects_duplicate_provider_model_entries() -> None:
    entries = [
        _entry(provider="openai", model_id="same"),
        _entry(provider="openai", model_id="same", billing_mode="free"),
    ]

    with pytest.raises((ValueError, ValidationError)):
        PricingCatalog(pricing_version="v1", source="test", entries=entries)


def test_pricing_models_reject_blank_and_extra_fields() -> None:
    with pytest.raises((ValueError, ValidationError)):
        _entry(provider="   ")
    with pytest.raises((ValueError, ValidationError)):
        _entry(model_id="")
    with pytest.raises((ValueError, ValidationError)):
        _entry(currency="  ")
    with pytest.raises((ValueError, ValidationError)):
        _entry(input_per_million=-1.0)
    with pytest.raises((ValueError, ValidationError)):
        _entry(unexpected_field=1)
    with pytest.raises((ValueError, ValidationError)):
        PricingCatalog(pricing_version="", source="test", entries=[])
    with pytest.raises((ValueError, ValidationError)):
        PricingCatalog(pricing_version="v1", source=" ", entries=[])
    with pytest.raises((ValueError, ValidationError)):
        PricingCatalog.model_validate(
            {"pricing_version": "v1", "source": "test", "entries": [], "extra": 1}
        )


def test_cost_arithmetic_overflow_is_unavailable_not_infinite() -> None:
    entry = _entry(input_per_million=1e308, output_per_million=1e308)
    result = estimate_request_cost(
        {
            "input_tokens": 9_000_000_000_000_000_000,
            "output_tokens": 0,
            "cached_input_tokens": 0,
            "total_tokens": 9_000_000_000_000_000_000,
        },
        entry,
    )
    assert result["status"] == "unavailable"
    assert result["reason"] == "cost_overflow"
    assert result["estimated_cost"] is None
    assert result["estimated_cost_usd"] is None
    json.dumps(result, allow_nan=False)


def test_load_pricing_catalog_valid_and_invalid_files(tmp_path: Path) -> None:
    valid_path = tmp_path / "pricing.json"
    valid_path.write_text(
        json.dumps(
            {
                "schema_version": "1",
                "pricing_version": "2026-12-27",
                "source": "owner-supplied",
                "entries": [
                    {
                        "provider": "openai",
                        "model_id": "gpt-test",
                        "billing_mode": "payg",
                        "input_per_million": 10.0,
                        "output_per_million": 20.0,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    catalog = load_pricing_catalog(valid_path)
    assert catalog.schema_version == "1"
    assert catalog.pricing_version == "2026-12-27"
    assert catalog.source == "owner-supplied"
    assert len(catalog.entries) == 1
    assert catalog.entries[0].currency == "USD"

    malformed_path = tmp_path / "malformed.json"
    malformed_path.write_text("{not json", encoding="utf-8")
    with pytest.raises(ValueError):
        load_pricing_catalog(malformed_path)

    with pytest.raises(ValueError):
        load_pricing_catalog(tmp_path / "missing.json")

    duplicate_path = tmp_path / "duplicate.json"
    duplicate_path.write_text(
        json.dumps(
            {
                "pricing_version": "v1",
                "source": "owner-supplied",
                "entries": [
                    {
                        "provider": "openai",
                        "model_id": "gpt-test",
                        "billing_mode": "payg",
                    },
                    {
                        "provider": "openai",
                        "model_id": "gpt-test",
                        "billing_mode": "free",
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError):
        load_pricing_catalog(duplicate_path)

    bad_schema_path = tmp_path / "bad-schema.json"
    bad_schema_path.write_text(
        json.dumps(
            {
                "schema_version": "2",
                "pricing_version": "v1",
                "source": "owner-supplied",
                "entries": [],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError):
        load_pricing_catalog(bad_schema_path)

    not_object_path = tmp_path / "not-object.json"
    not_object_path.write_text("[]", encoding="utf-8")
    with pytest.raises(ValueError):
        load_pricing_catalog(not_object_path)
