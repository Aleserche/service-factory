"""Versioned pricing catalog and deterministic request cost evaluation."""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from factory_harness.economics.provenance import safe_reference

BillingMode = Literal["payg", "subscription", "credit", "free", "local"]

_MILLION = 1_000_000.0


def _require_nonblank(value: str) -> str:
    if not value.strip():
        raise ValueError("must not be blank")
    return value


class PricingEntry(BaseModel):
    """One explicit pricing rule for a provider/model pair."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    provider: str
    model_id: str
    billing_mode: BillingMode
    currency: str = "USD"
    input_per_million: float | None = Field(default=None, ge=0)
    cached_input_per_million: float | None = Field(default=None, ge=0)
    cache_write_per_million: float | None = Field(default=None, ge=0)
    output_per_million: float | None = Field(default=None, ge=0)
    reasoning_per_million: float | None = Field(default=None, ge=0)
    reasoning_billed_separately: bool = False
    per_request: float | None = Field(default=None, ge=0)
    allocated_per_request: float | None = Field(default=None, ge=0)
    quota_unit: str | None = None
    quota_per_request: float | None = Field(default=None, ge=0)
    credit_usd_value: float | None = Field(default=None, ge=0)
    source: str | None = None

    @field_validator("provider", "model_id", "currency")
    @classmethod
    def _validate_nonblank(cls, value: str) -> str:
        return _require_nonblank(value)


class PricingCatalog(BaseModel):
    """Versioned catalog of pricing entries, unique per provider/model pair."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    schema_version: Literal["1"] = "1"
    pricing_version: str
    source: str
    entries: list[PricingEntry] = Field(default_factory=list)

    @field_validator("pricing_version", "source")
    @classmethod
    def _validate_nonblank(cls, value: str) -> str:
        return _require_nonblank(value)

    @model_validator(mode="after")
    def _validate_unique_entries(self) -> Self:
        seen: set[tuple[str, str]] = set()
        duplicates: list[tuple[str, str]] = []
        for entry in self.entries:
            key = (entry.provider, entry.model_id)
            if key in seen:
                duplicates.append(key)
            seen.add(key)
        if duplicates:
            rendered = ", ".join(f"{provider}/{model_id}" for provider, model_id in duplicates)
            raise ValueError(f"duplicate pricing entries: {rendered}")
        return self


def load_pricing_catalog(path: str | Path) -> PricingCatalog:
    """Loads and validates a JSON pricing catalog, failing closed."""

    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except OSError as exc:
        raise ValueError("pricing catalog could not be read") from exc
    except json.JSONDecodeError as exc:
        raise ValueError(f"pricing catalog is not valid JSON: {exc.msg}") from exc
    try:
        return PricingCatalog.model_validate(raw)
    except ValidationError as exc:
        raise ValueError(f"pricing catalog is invalid: {exc}") from exc


def _field(request: Mapping[str, Any] | object, name: str) -> Any:
    if isinstance(request, Mapping):
        return request.get(name)
    return getattr(request, name, None)


def _token_field(request: Mapping[str, Any] | object, name: str) -> int | None:
    value = _field(request, name)
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    if value < 0:
        return None
    return value


def _measured_total_tokens(request: Mapping[str, Any] | object) -> int | None:
    total = _token_field(request, "total_tokens")
    if total is not None:
        return total
    input_tokens = _token_field(request, "input_tokens")
    output_tokens = _token_field(request, "output_tokens")
    if input_tokens is not None and output_tokens is not None:
        return input_tokens + output_tokens
    return None


def _finite_cost(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) else None


def _to_usd(amount: float, entry: PricingEntry) -> float | None:
    if not math.isfinite(amount):
        return None
    if entry.currency.upper() == "USD":
        return amount
    if entry.credit_usd_value is not None:
        try:
            converted = amount * entry.credit_usd_value
        except OverflowError:
            return None
        return converted if math.isfinite(converted) else None
    return None


def _result(
    *,
    status: str,
    reason: str | None,
    request: Mapping[str, Any] | object,
    entry: PricingEntry | None,
    estimated_cost: float | None = None,
    estimated_cost_usd: float | None = None,
    marginal_cost: float | None = None,
    allocated_cost: float | None = None,
    effective_cost: float | None = None,
    effective_cost_usd: float | None = None,
    quota_consumption: float | int | None = None,
    quota_unit: str | None = None,
    credit_consumption: float | None = None,
    components: dict[str, float] | None = None,
) -> dict[str, Any]:
    return {
        "status": status,
        "reason": reason,
        "billing_mode": entry.billing_mode if entry is not None else None,
        "currency": safe_reference(entry.currency) if entry is not None else None,
        "estimated_cost": estimated_cost,
        "estimated_cost_usd": estimated_cost_usd,
        "provider_reported_cost": _finite_cost(_field(request, "provider_reported_cost")),
        "provider_reported_currency": safe_reference(_field(request, "provider_cost_currency")),
        "marginal_cost": marginal_cost,
        "allocated_cost": allocated_cost,
        "effective_cost": effective_cost,
        "effective_cost_usd": effective_cost_usd,
        "quota_consumption": quota_consumption,
        "quota_unit": safe_reference(quota_unit) if quota_unit is not None else None,
        "credit_consumption": credit_consumption,
        "components": components or {},
        "entry_source": safe_reference(entry.source) if entry is not None else None,
    }


def _unavailable(
    request: Mapping[str, Any] | object, entry: PricingEntry, reason: str
) -> dict[str, Any]:
    return _result(status="unavailable", reason=reason, request=request, entry=entry)


def _token_components(
    request: Mapping[str, Any] | object,
    entry: PricingEntry,
    *,
    require_input_output_rates: bool,
) -> tuple[dict[str, float] | None, str | None]:
    input_tokens = _token_field(request, "input_tokens")
    output_tokens = _token_field(request, "output_tokens")
    cached_tokens = _token_field(request, "cached_input_tokens")
    cache_write_tokens = _token_field(request, "cache_write_tokens")
    reasoning_tokens = _token_field(request, "reasoning_tokens")

    input_rate = entry.input_per_million
    output_rate = entry.output_per_million

    if require_input_output_rates and (input_rate is None or output_rate is None):
        return None, "rate_unavailable"

    if entry.reasoning_billed_separately and (
        entry.reasoning_per_million is None or output_rate is None
    ):
        return None, "rate_unavailable"

    if entry.cached_input_per_million is not None and input_rate is None:
        return None, "rate_unavailable"

    if (
        entry.cache_write_per_million is None
        and cache_write_tokens is not None
        and cache_write_tokens > 0
    ):
        return None, "cache_write_rate_unavailable"

    has_any_rate = any(
        rate is not None
        for rate in (
            input_rate,
            entry.cached_input_per_million,
            entry.cache_write_per_million,
            output_rate,
            entry.reasoning_per_million,
        )
    )
    if not has_any_rate:
        return {}, None

    if input_rate is not None and input_tokens is None:
        return None, "usage_unavailable"
    if output_rate is not None and output_tokens is None:
        return None, "usage_unavailable"

    if entry.reasoning_billed_separately and (
        reasoning_tokens is None or output_tokens is None or reasoning_tokens > output_tokens
    ):
        return None, "reasoning_tokens_unavailable"

    if entry.cached_input_per_million is not None:
        if input_tokens is None:
            return None, "usage_unavailable"
        if cached_tokens is None or cached_tokens > input_tokens:
            return None, "cached_tokens_unavailable"

    if entry.cache_write_per_million is not None and cache_write_tokens is None:
        return None, "cache_write_tokens_unavailable"

    components: dict[str, float] = {}
    if input_rate is not None and input_tokens is not None:
        if entry.cached_input_per_million is not None:
            cached_value = cached_tokens if cached_tokens is not None else 0
            components["input"] = (input_tokens - cached_value) * input_rate / _MILLION
            components["cached_input"] = cached_value * entry.cached_input_per_million / _MILLION
        else:
            components["input"] = input_tokens * input_rate / _MILLION
    if entry.cache_write_per_million is not None and cache_write_tokens is not None:
        components["cache_write"] = cache_write_tokens * entry.cache_write_per_million / _MILLION
    if output_rate is not None and output_tokens is not None:
        if entry.reasoning_billed_separately:
            reasoning_value = reasoning_tokens if reasoning_tokens is not None else 0
            components["output"] = (output_tokens - reasoning_value) * output_rate / _MILLION
            if entry.reasoning_per_million is not None:
                components["reasoning"] = reasoning_value * entry.reasoning_per_million / _MILLION
        else:
            components["output"] = output_tokens * output_rate / _MILLION
    if any(not math.isfinite(value) for value in components.values()):
        return None, "cost_overflow"
    return components, None


def estimate_request_cost(
    request: Mapping[str, Any] | object, entry: PricingEntry
) -> dict[str, Any]:
    """Estimates one request's cost from measured usage and one pricing entry."""

    mode = entry.billing_mode
    if mode in ("free", "local"):
        total_tokens = _measured_total_tokens(request)
        quota_unit = "tokens" if total_tokens is not None else None
        return _result(
            status="zero_marginal",
            reason=None,
            request=request,
            entry=entry,
            estimated_cost=0.0,
            estimated_cost_usd=0.0,
            marginal_cost=0.0,
            allocated_cost=0.0,
            effective_cost=0.0,
            effective_cost_usd=0.0,
            quota_consumption=total_tokens,
            quota_unit=quota_unit,
            components={},
        )

    if mode == "subscription":
        marginal = entry.per_request
        allocated = entry.allocated_per_request
        effective = allocated if allocated is not None else marginal
        total_tokens = _measured_total_tokens(request)
        if entry.quota_per_request is not None:
            quota_consumption: float | int | None = entry.quota_per_request
            quota_unit: str | None = entry.quota_unit or "quota_units"
        elif total_tokens is not None:
            quota_consumption = total_tokens
            quota_unit = "tokens"
        else:
            quota_consumption = None
            quota_unit = None
        if effective is None:
            return _result(
                status="unavailable",
                reason="subscription_price_unavailable",
                request=request,
                entry=entry,
                quota_consumption=quota_consumption,
                quota_unit=quota_unit,
            )
        estimated_cost_usd = _to_usd(effective, entry)
        components: dict[str, float] = {}
        if marginal is not None:
            components["marginal"] = marginal
        if allocated is not None:
            components["allocated"] = allocated
        status = (
            "zero_marginal"
            if marginal == 0 and (allocated is None or allocated == 0)
            else "estimated"
        )
        return _result(
            status=status,
            reason=None,
            request=request,
            entry=entry,
            estimated_cost=effective,
            estimated_cost_usd=estimated_cost_usd,
            marginal_cost=marginal,
            allocated_cost=allocated,
            effective_cost=effective,
            effective_cost_usd=estimated_cost_usd,
            quota_consumption=quota_consumption,
            quota_unit=quota_unit,
            components=components,
        )

    if mode == "payg":
        components_or_none, error = _token_components(
            request, entry, require_input_output_rates=True
        )
        if error is not None or components_or_none is None:
            return _unavailable(request, entry, error or "rate_unavailable")
        components = dict(components_or_none)
        if entry.per_request is not None:
            components["per_request"] = entry.per_request
        estimated_cost = sum(components.values())
        if not math.isfinite(estimated_cost):
            return _unavailable(request, entry, "cost_overflow")
        estimated_cost_usd = _to_usd(estimated_cost, entry)
        return _result(
            status="estimated",
            reason=None,
            request=request,
            entry=entry,
            estimated_cost=estimated_cost,
            estimated_cost_usd=estimated_cost_usd,
            marginal_cost=estimated_cost,
            allocated_cost=None,
            effective_cost=estimated_cost,
            effective_cost_usd=estimated_cost_usd,
            components=components,
        )

    # mode == "credit"
    components_or_none, error = _token_components(request, entry, require_input_output_rates=False)
    if error is not None or components_or_none is None:
        return _unavailable(request, entry, error or "rate_unavailable")
    components = dict(components_or_none)
    if entry.per_request is not None:
        components["per_request"] = entry.per_request
    if not components:
        return _unavailable(request, entry, "rate_unavailable")
    amount = sum(components.values())
    if not math.isfinite(amount):
        return _unavailable(request, entry, "cost_overflow")
    estimated_cost_usd = _to_usd(amount, entry)
    return _result(
        status="estimated",
        reason=None,
        request=request,
        entry=entry,
        estimated_cost=amount,
        estimated_cost_usd=estimated_cost_usd,
        marginal_cost=amount,
        allocated_cost=None,
        effective_cost=amount,
        effective_cost_usd=estimated_cost_usd,
        credit_consumption=amount,
        components=components,
    )


def evaluate_request_costs(
    requests: Sequence[Mapping[str, Any] | object], catalog: PricingCatalog | None
) -> list[dict[str, Any]]:
    """Evaluates a sequence of requests against a catalog, matching provider/model."""

    entries: dict[tuple[str, str], PricingEntry] = {}
    if catalog is not None:
        entries = {(entry.provider, entry.model_id): entry for entry in catalog.entries}

    results: list[dict[str, Any]] = []
    for request in requests:
        provider = _field(request, "provider")
        model_id = _field(request, "model_id")
        entry = None
        if isinstance(provider, str) and isinstance(model_id, str):
            entry = entries.get((provider, model_id))

        if entry is None:
            reason = "no_pricing_catalog" if catalog is None else "no_pricing_entry"
            result = _result(status="unavailable", reason=reason, request=request, entry=None)
            result["pricing_version"] = (
                safe_reference(catalog.pricing_version) if catalog is not None else None
            )
            result["pricing_source"] = (
                safe_reference(catalog.source) if catalog is not None else None
            )
        else:
            result = estimate_request_cost(request, entry)
            result["pricing_version"] = (
                safe_reference(catalog.pricing_version) if catalog is not None else None
            )
            result["pricing_source"] = (
                safe_reference(entry.source or catalog.source) if catalog is not None else None
            )
        results.append(result)
    return results


__all__ = [
    "BillingMode",
    "PricingCatalog",
    "PricingEntry",
    "estimate_request_cost",
    "evaluate_request_costs",
    "load_pricing_catalog",
]
