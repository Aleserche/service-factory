"""Deterministic per-run economic aggregation from the durable ledger and legacy state."""

from __future__ import annotations

import json
import math
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from factory_harness.economics.pricing import PricingCatalog, evaluate_request_costs
from factory_harness.economics.provenance import safe_reference

CANONICAL_STAGES: tuple[str, ...] = (
    "spec_gate",
    "planner",
    "human_gate",
    "builder",
    "verifier_repair",
    "release_verify",
    "dod_report",
)
STAGE_LABELS = (*CANONICAL_STAGES, "other")
RETRY_REASONS = frozenset({"schema_retry", "unavailable_retry", "resume_recovery"})
REQUIRED_GATE_IDS = ("G1", "G2", "G3", "G4", "G5", "G6", "G7", "G8", "G9")
CONTEXT_ESTIMATOR = "char_div_4_v1"
COMPLETE_COST_STATUSES = frozenset({"measured", "estimated", "zero_marginal"})
COMPLETE_TOKEN_STATUSES = frozenset({"measured", "estimated", "fixture"})


def _mv(
    value: float | None,
    status: str,
    reason: str | None = None,
    **extra: Any,
) -> dict[str, Any]:
    result: dict[str, Any] = {"value": value, "status": status, "reason": reason}
    result.update(extra)
    return result


def _seconds(ms: int | None) -> float | None:
    if ms is None:
        return None
    return round(float(ms) / 1000.0, 6)


def _safe_float(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        return number if math.isfinite(number) else None
    return None


def _read_metrics_document(store: Any) -> dict[str, Any]:
    path = store.path.parent / "metrics.json"
    if not path.is_file():
        return {}
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
    except OSError, UnicodeDecodeError, json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _metrics_stage_wall(metrics_doc: Mapping[str, Any], stage: str) -> float | None:
    families = metrics_doc.get("harness_metrics")
    if not isinstance(families, dict):
        return None
    family = families.get("factory_harness_stage_duration_seconds")
    if not isinstance(family, dict):
        return None
    total = 0.0
    found = False
    for sample in family.get("samples") or []:
        if not isinstance(sample, dict):
            continue
        if not str(sample.get("name", "")).endswith("_sum"):
            continue
        labels = sample.get("labels") or {}
        if labels.get("stage") != stage:
            continue
        value = _safe_float(sample.get("value"))
        if value is not None:
            total += value
            found = True
    return total if found else None


def _metrics_wall_clock(metrics_doc: Mapping[str, Any]) -> float | None:
    return _safe_float(metrics_doc.get("wall_clock_s"))


def _normalize_request(row: Mapping[str, Any]) -> dict[str, Any]:
    normalized = dict(row)
    status = str(normalized.get("status") or "unknown")
    if status == "pending":
        normalized["status"] = "interrupted"
        normalized["outcome"] = "interrupted"
        normalized["error_code"] = "interrupted_unknown"
        normalized["billing_status"] = "unknown"
    elif status == "completed":
        normalized.setdefault("outcome", "success")
    elif status == "failed":
        normalized.setdefault("outcome", "error")
    normalized.setdefault("reason", "initial")
    normalized["fallback_index"] = int(normalized.get("fallback_index") or 0)
    normalized.setdefault("billing_status", "unknown")
    normalized.setdefault("usage_source", "unavailable")
    normalized.setdefault("usage_semantics", "unknown")
    normalized.setdefault("total_tokens_source", "unavailable")
    normalized.setdefault("record_origin", "ledger")
    return normalized


def _legacy_requests(
    store: Any,
    run_id: str,
    run: Mapping[str, Any],
    legacy_overrides: Mapping[str, Any] | None,
) -> list[dict[str, Any]]:
    overrides = dict(legacy_overrides or {})
    config: dict[str, Any] = {}
    raw_config = run.get("config_json")
    if isinstance(raw_config, str):
        try:
            parsed = json.loads(raw_config)
        except json.JSONDecodeError:
            parsed = {}
        if isinstance(parsed, dict):
            config = parsed
    default_model = overrides.get("model_id")
    if not isinstance(default_model, str) or not default_model:
        for key in ("model_alias",):
            candidate = config.get(key)
            if isinstance(candidate, str) and candidate:
                default_model = candidate
                break
    default_provider = overrides.get("provider")
    if not isinstance(default_provider, str) or not default_provider:
        candidate = config.get("model_provider")
        if isinstance(candidate, str) and candidate:
            default_provider = candidate

    boundary = store.legacy_model_call_boundary(run_id)
    if boundary is not None:
        legacy_calls = store.list_legacy_model_calls(run_id)
        legacy_calls = [
            call
            for call in legacy_calls
            if isinstance(call.get("id"), int) and int(call["id"]) <= boundary
        ]
    else:
        legacy_calls = store.list_model_calls(run_id)

    rows: list[dict[str, Any]] = []
    for call in legacy_calls:
        stage = str(call.get("stage") or "other")
        adapter = str(call.get("adapter") or "unknown")
        status_raw = str(call.get("status") or "unknown")
        if status_raw == "committed":
            status = "completed"
            outcome = "success"
        elif status_raw == "pending":
            status = "interrupted"
            outcome = "interrupted"
        else:
            status = "failed"
            outcome = "error"
        raw_tokens_in = call.get("tokens_in")
        raw_tokens_out = call.get("tokens_out")
        # Legacy adapters coerced omitted provider usage to zero, so a v1 zero
        # cannot be distinguished from an unobserved count and stays unavailable.
        input_tokens = (
            int(raw_tokens_in)
            if isinstance(raw_tokens_in, (int, float))
            and not isinstance(raw_tokens_in, bool)
            and raw_tokens_in > 0
            else None
        )
        output_tokens = (
            int(raw_tokens_out)
            if isinstance(raw_tokens_out, (int, float))
            and not isinstance(raw_tokens_out, bool)
            and raw_tokens_out > 0
            else None
        )
        usage_source = "unavailable"
        if input_tokens is not None or output_tokens is not None:
            usage_source = (
                "scripted_fixture"
                if adapter in {"scripted", "fault_injecting"}
                else "legacy_recorded"
            )
        if usage_source == "unavailable":
            input_tokens = None
            output_tokens = None
            total_tokens = None
            total_source = "unavailable"
        elif input_tokens is not None and output_tokens is not None:
            total_tokens = input_tokens + output_tokens
            total_source = "derived"
        else:
            total_tokens = None
            total_source = "unavailable"
        billing = (
            "fixture"
            if usage_source == "scripted_fixture"
            else "legacy_uncertain"
            if usage_source == "legacy_recorded"
            else "unknown"
        )
        model_id = default_model if isinstance(default_model, str) and default_model else "unknown"
        provider = (
            default_provider if isinstance(default_provider, str) and default_provider else adapter
        )
        rows.append(
            {
                "id": call.get("id"),
                "logical_call_id": call.get("id"),
                "stage": stage if stage in CANONICAL_STAGES else "other",
                "model_call_index": call.get("model_call_index"),
                "attempt": call.get("attempt"),
                "scenario": call.get("scenario"),
                "request_digest": call.get("request_digest"),
                "provider": provider,
                "adapter": adapter,
                "model_id": model_id,
                "reason": "unknown",
                "fallback_index": 0,
                "repair_cycle": 1 if stage == "verifier_repair" else None,
                "status": status,
                "outcome": outcome,
                "error_code": "interrupted_unknown"
                if status == "interrupted"
                else call.get("error_code"),
                "finish_reason": call.get("finish_reason"),
                "billing_status": billing,
                "started_at": call.get("created_at"),
                "finished_at": None,
                "duration_ms": call.get("duration_ms"),
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "cached_input_tokens": None,
                "cache_write_tokens": None,
                "reasoning_tokens": None,
                "total_tokens": total_tokens,
                "total_tokens_source": total_source,
                "provider_reported_cost": None,
                "provider_cost_currency": None,
                "usage_source": usage_source,
                "usage_semantics": "legacy_model_calls_v1",
                "record_origin": "legacy_reconstruction",
                "created_at": call.get("created_at"),
            }
        )
    return rows


def _unrecoverable_legacy_requests(
    store: Any,
    run_id: str,
    ledger_rows: Sequence[Mapping[str, Any]],
    run: Mapping[str, Any],
) -> list[dict[str, Any]]:
    count = int(getattr(store, "legacy_unrecoverable_attempts", lambda _rid: 0)(run_id) or 0)
    if count <= 0:
        return []
    sources: list[Mapping[str, Any]] = []
    seen_logical: set[int] = set()
    for row in ledger_rows:
        logical = row.get("logical_call_id")
        logical_id = (
            int(logical)
            if isinstance(logical, (int, float)) and not isinstance(logical, bool)
            else None
        )
        if (
            row.get("reason") == "resume_recovery"
            and logical_id is not None
            and logical_id not in seen_logical
        ):
            sources.append(row)
        if logical_id is not None:
            seen_logical.add(logical_id)
    rows: list[dict[str, Any]] = []
    for index in range(count):
        source = sources[index] if index < len(sources) else {}
        stage = _normalize_stage(source.get("stage"))
        provider = source.get("provider")
        model_id = source.get("model_id")
        adapter = source.get("adapter")
        rows.append(
            {
                "id": f"unrecoverable-legacy-{index + 1}",
                "logical_call_id": source.get("logical_call_id"),
                "stage": stage,
                "model_call_index": source.get("model_call_index"),
                "attempt": source.get("attempt"),
                "scenario": source.get("scenario"),
                "request_digest": source.get("request_digest"),
                "provider": provider if isinstance(provider, str) and provider else "unknown",
                "adapter": adapter if isinstance(adapter, str) and adapter else "unknown",
                "model_id": model_id if isinstance(model_id, str) and model_id else "unknown",
                "reason": "unknown",
                "fallback_index": 0,
                "repair_cycle": source.get("repair_cycle"),
                "status": "interrupted",
                "outcome": "interrupted",
                "error_code": "interrupted_pre_upgrade_unrecoverable",
                "finish_reason": None,
                "billing_status": "unknown",
                "started_at": run.get("created_at"),
                "finished_at": None,
                "duration_ms": None,
                "input_tokens": None,
                "output_tokens": None,
                "cached_input_tokens": None,
                "cache_write_tokens": None,
                "reasoning_tokens": None,
                "total_tokens": None,
                "total_tokens_source": "unavailable",
                "provider_reported_cost": None,
                "provider_cost_currency": None,
                "usage_source": "unavailable",
                "usage_semantics": "legacy_unrecoverable_v1",
                "record_origin": "legacy_reconstruction",
                "created_at": run.get("created_at"),
            }
        )
    return rows


def _no_pricing_results(requests: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for row in requests:
        results.append(
            {
                "status": "unavailable",
                "reason": "no_pricing_catalog",
                "billing_mode": None,
                "currency": None,
                "estimated_cost": None,
                "estimated_cost_usd": None,
                "provider_reported_cost": row.get("provider_reported_cost"),
                "provider_reported_currency": safe_reference(row.get("provider_cost_currency")),
                "marginal_cost": None,
                "allocated_cost": None,
                "effective_cost": None,
                "effective_cost_usd": None,
                "quota_consumption": None,
                "quota_unit": None,
                "credit_consumption": None,
                "components": {},
                "entry_source": None,
                "pricing_version": None,
                "pricing_source": None,
            }
        )
    return results


def _aggregate_optional_cost(
    values: Sequence[float | None],
    *,
    statuses: Sequence[str] | None = None,
    unavailable_reason: str = "cost_unavailable",
) -> dict[str, Any]:
    if not values:
        return _mv(None, "unavailable", "no_requests")
    present = [value for value in values if value is not None]
    missing = len(values) - len(present)
    if missing == len(values):
        return _mv(None, "unavailable", unavailable_reason)
    total = float(sum(present))
    if missing > 0:
        return _mv(
            total,
            "partial",
            "some_requests_cost_unavailable",
            missing_requests=missing,
        )
    if statuses is not None and all(status == "zero_marginal" for status in statuses):
        return _mv(0.0, "zero_marginal", None)
    return _mv(total, "estimated", None)


def _grouped_estimated(
    evaluated: Sequence[Mapping[str, Any]],
    field: str,
    unit_field: str,
) -> dict[str, dict[str, Any]]:
    groups: dict[str, list[float]] = defaultdict(list)
    for item in evaluated:
        value = _safe_float(item.get(field))
        if value is None:
            continue
        unit = item.get(unit_field)
        unit_key = unit if isinstance(unit, str) and unit else "unknown"
        groups[unit_key].append(value)
    return {
        unit: _mv(float(sum(values)), "estimated", None) for unit, values in sorted(groups.items())
    }


def _unavailable_cost(reason: str) -> dict[str, Any]:
    return {
        "status": "unavailable",
        "value": None,
        "reason": reason,
        "accounted": _mv(None, "unavailable", reason),
        "provider_reported": _mv(None, "unavailable", reason),
        "estimated": _mv(None, "unavailable", reason),
        "marginal": _mv(None, "unavailable", reason),
        "allocated": _mv(None, "unavailable", reason),
        "effective": _mv(None, "unavailable", reason),
        "quota_consumption": _mv(None, "unavailable", reason),
        "quota_units": [],
        "quota_by_unit": {},
        "credit_consumption": _mv(None, "unavailable", reason),
        "credit_by_currency": {},
        "marginal_by_currency": {},
        "allocated_by_currency": {},
        "effective_by_currency": {},
        "coverage": {
            "requests": 0,
            "provider_reported": 0,
            "estimated": 0,
            "zero_marginal": 0,
            "unavailable": 0,
        },
        "pricing_versions": [],
        "pricing_sources": [],
        "provider_cost_currencies": [],
    }


def _aggregate_cost(
    requests: Sequence[Mapping[str, Any]],
    evaluated: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    if not requests:
        empty = {
            "status": "measured",
            "value": 0.0,
            "reason": None,
            "accounted": _mv(0.0, "measured", None),
            "provider_reported": _mv(None, "unavailable", "no_requests"),
            "estimated": _mv(None, "unavailable", "no_requests"),
            "marginal": _mv(None, "unavailable", "no_requests"),
            "allocated": _mv(None, "unavailable", "no_requests"),
            "effective": _mv(None, "unavailable", "no_requests"),
            "quota_consumption": _mv(None, "unavailable", "no_requests"),
            "quota_units": [],
            "quota_by_unit": {},
            "credit_consumption": _mv(None, "unavailable", "no_requests"),
            "credit_by_currency": {},
            "marginal_by_currency": {},
            "allocated_by_currency": {},
            "effective_by_currency": {},
            "coverage": {
                "requests": 0,
                "provider_reported": 0,
                "estimated": 0,
                "zero_marginal": 0,
                "unavailable": 0,
            },
            "pricing_versions": [],
            "pricing_sources": [],
            "provider_cost_currencies": [],
        }
        return empty

    n = len(requests)
    provider_usd: list[float | None] = []
    provider_currencies: set[str] = set()
    for row in requests:
        cost = _safe_float(row.get("provider_reported_cost"))
        currency = row.get("provider_cost_currency")
        if cost is not None and isinstance(currency, str) and currency:
            provider_currencies.add(safe_reference(currency) or "redacted_reference")
            provider_usd.append(cost if currency.upper() == "USD" else None)
        else:
            provider_usd.append(None)
    provider_values = [value for value in provider_usd if value is not None]
    if len(provider_values) == n:
        provider_mv = _mv(float(sum(provider_values)), "measured", None)
    elif provider_values:
        provider_mv = _mv(
            float(sum(provider_values)),
            "partial",
            "some_requests_missing_provider_cost",
            missing_requests=n - len(provider_values),
        )
    else:
        provider_mv = _mv(
            None,
            "unavailable",
            "non_usd_provider_cost"
            if provider_currencies and "USD" not in {c.upper() for c in provider_currencies}
            else "no_provider_reported_cost",
        )

    estimated_values = [
        _safe_float(item.get("estimated_cost_usd")) if item.get("status") != "unavailable" else None
        for item in evaluated
    ]
    estimated_reasons = [
        str(item.get("reason") or "cost_unavailable")
        for item in evaluated
        if item.get("estimated_cost_usd") is None
    ]
    estimated_mv = _aggregate_optional_cost(
        estimated_values,
        statuses=[str(item.get("status") or "") for item in evaluated],
        unavailable_reason=estimated_reasons[0] if estimated_reasons else "cost_unavailable",
    )

    marginal_by_currency = _grouped_estimated(evaluated, "marginal_cost", "currency")
    marginal_values = [
        _safe_float(item.get("marginal_cost"))
        if isinstance(item.get("currency"), str) and str(item.get("currency")).upper() == "USD"
        else None
        for item in evaluated
    ]
    marginal_mv = _aggregate_optional_cost(
        marginal_values,
        statuses=[
            "zero_marginal" if value == 0.0 else "estimated" if value is not None else "unavailable"
            for value in marginal_values
        ],
        unavailable_reason="marginal_cost_unavailable",
    )
    allocated_by_currency = _grouped_estimated(evaluated, "allocated_cost", "currency")
    allocated_values = [
        _safe_float(item.get("allocated_cost"))
        if isinstance(item.get("currency"), str) and str(item.get("currency")).upper() == "USD"
        else None
        for item in evaluated
    ]
    allocated_mv = _aggregate_optional_cost(
        allocated_values,
        statuses=[
            "zero_marginal"
            if value == 0.0 and item.get("billing_mode") in {"free", "local"}
            else "estimated"
            if value is not None
            else "unavailable"
            for item, value in zip(evaluated, allocated_values, strict=True)
        ],
        unavailable_reason="allocated_cost_unavailable",
    )
    effective_by_currency = _grouped_estimated(evaluated, "effective_cost", "currency")
    effective_mv = _aggregate_optional_cost(
        [
            _safe_float(item.get("effective_cost_usd"))
            if _safe_float(item.get("effective_cost_usd")) is not None
            else (
                _safe_float(item.get("effective_cost"))
                if isinstance(item.get("currency"), str)
                and str(item.get("currency")).upper() == "USD"
                else None
            )
            for item in evaluated
        ],
        statuses=[str(item.get("status") or "") for item in evaluated],
        unavailable_reason="effective_cost_unavailable",
    )
    quota_by_unit = _grouped_estimated(evaluated, "quota_consumption", "quota_unit")
    quota_units = sorted(quota_by_unit)
    quota_present = [
        (_safe_float(item.get("quota_consumption")), item.get("quota_unit"))
        for item in evaluated
        if _safe_float(item.get("quota_consumption")) is not None
    ]
    if len(quota_by_unit) == 1:
        unit, group = next(iter(quota_by_unit.items()))
        quota_status = "estimated" if len(quota_present) == len(evaluated) else "partial"
        quota_mv = _mv(
            group["value"],
            quota_status,
            None if quota_status == "estimated" else "some_requests_missing_quota",
            unit=unit,
        )
    elif len(quota_by_unit) > 1:
        quota_mv = _mv(None, "unavailable", "mixed_quota_units")
    else:
        quota_mv = _aggregate_optional_cost(
            [_safe_float(item.get("quota_consumption")) for item in evaluated],
            unavailable_reason="quota_consumption_unavailable",
        )
    credit_by_currency = _grouped_estimated(evaluated, "credit_consumption", "currency")
    if len(credit_by_currency) == 1:
        unit, group = next(iter(credit_by_currency.items()))
        credit_mv = _mv(group["value"], "estimated", None, unit=unit)
    elif len(credit_by_currency) > 1:
        credit_mv = _mv(None, "unavailable", "mixed_credit_currencies")
    else:
        credit_mv = _aggregate_optional_cost(
            [_safe_float(item.get("credit_consumption")) for item in evaluated],
            unavailable_reason="credit_consumption_unavailable",
        )

    used_values: list[float | None] = []
    kinds: list[str] = []
    unavailable_reasons: list[str] = []
    for row, item in zip(requests, evaluated, strict=True):
        provider_cost = _safe_float(row.get("provider_reported_cost"))
        currency = row.get("provider_cost_currency")
        if provider_cost is not None and isinstance(currency, str) and currency.upper() == "USD":
            used_values.append(provider_cost)
            kinds.append("provider_reported")
            continue
        billing_uncertain = str(row.get("billing_status") or "unknown") == "unknown"
        legacy_unverified = (
            row.get("record_origin") == "legacy_reconstruction"
            or row.get("usage_source") == "legacy_recorded"
        )
        explicit_zero = item.get("status") == "zero_marginal"
        if billing_uncertain and not explicit_zero:
            used_values.append(None)
            kinds.append("unavailable")
            unavailable_reasons.append("billing_uncertainty_unresolved")
            continue
        if legacy_unverified:
            used_values.append(None)
            kinds.append("unavailable")
            unavailable_reasons.append("legacy_cost_coverage_unverified")
            continue
        estimated_usd = _safe_float(item.get("estimated_cost_usd"))
        effective_usd = _safe_float(item.get("effective_cost_usd"))
        effective_native = _safe_float(item.get("effective_cost"))
        if explicit_zero:
            used_values.append(0.0)
            kinds.append("zero_marginal")
        elif item.get("status") != "unavailable" and estimated_usd is not None:
            used_values.append(estimated_usd)
            kinds.append("estimated")
        elif effective_usd is not None:
            used_values.append(effective_usd)
            kinds.append("estimated")
        elif (
            isinstance(item.get("currency"), str)
            and str(item.get("currency")).upper() == "USD"
            and effective_native is not None
        ):
            used_values.append(effective_native)
            kinds.append("estimated")
        else:
            used_values.append(None)
            kinds.append("unavailable")
            if item.get("reason"):
                unavailable_reasons.append(str(item.get("reason")))

    coverage = {
        "requests": n,
        "provider_reported": sum(1 for kind in kinds if kind == "provider_reported"),
        "estimated": sum(1 for kind in kinds if kind == "estimated"),
        "zero_marginal": sum(1 for kind in kinds if kind == "zero_marginal"),
        "unavailable": sum(1 for kind in kinds if kind == "unavailable"),
    }
    known = [value for value in used_values if value is not None]
    if coverage["unavailable"] == 0:
        if coverage["provider_reported"] == n:
            accounted_status = "measured"
        elif coverage["zero_marginal"] == n:
            accounted_status = "zero_marginal"
        else:
            accounted_status = "estimated"
        accounted = _mv(float(sum(known)), accounted_status, None)
        top_status = accounted_status
        top_reason = None
        top_value: float | None = float(sum(known))
    elif known:
        accounted = _mv(
            float(sum(known)),
            "partial",
            "incomplete_cost_coverage",
            missing_requests=coverage["unavailable"],
        )
        top_status = "partial"
        top_reason = "incomplete_cost_coverage"
        top_value = float(sum(known))
    else:
        reason = (
            unavailable_reasons[0]
            if unavailable_reasons
            else estimated_reasons[0]
            if estimated_reasons
            else "cost_unavailable"
        )
        accounted = _mv(None, "unavailable", reason)
        top_status = "unavailable"
        top_reason = reason
        top_value = None

    pricing_versions = sorted(
        {
            str(item.get("pricing_version"))
            for item in evaluated
            if isinstance(item.get("pricing_version"), str) and item.get("pricing_version")
        }
    )
    pricing_sources = sorted(
        {
            str(item.get("pricing_source"))
            for item in evaluated
            if isinstance(item.get("pricing_source"), str) and item.get("pricing_source")
        }
    )
    return {
        "status": top_status,
        "value": top_value,
        "reason": top_reason,
        "accounted": accounted,
        "provider_reported": provider_mv,
        "estimated": estimated_mv,
        "marginal": marginal_mv,
        "allocated": allocated_mv,
        "effective": effective_mv,
        "quota_consumption": quota_mv,
        "quota_units": quota_units,
        "quota_by_unit": quota_by_unit,
        "credit_consumption": credit_mv,
        "credit_by_currency": credit_by_currency,
        "marginal_by_currency": marginal_by_currency,
        "allocated_by_currency": allocated_by_currency,
        "effective_by_currency": effective_by_currency,
        "coverage": coverage,
        "pricing_versions": pricing_versions,
        "pricing_sources": pricing_sources,
        "provider_cost_currencies": sorted(provider_currencies),
    }


def _request_audit(
    requests: Sequence[Mapping[str, Any]],
    evaluated: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    audit: list[dict[str, Any]] = []
    for row, item in zip(requests, evaluated, strict=True):
        audit.append(
            {
                "request_id": row.get("id"),
                "logical_call_id": row.get("logical_call_id"),
                "stage": _normalize_stage(row.get("stage")),
                "model_call_index": row.get("model_call_index"),
                "attempt": row.get("attempt"),
                "provider": safe_reference(row.get("provider")),
                "model_id": safe_reference(row.get("model_id")),
                "status": row.get("status"),
                "outcome": row.get("outcome"),
                "error_code": row.get("error_code"),
                "reason": row.get("reason"),
                "fallback_index": row.get("fallback_index"),
                "repair_cycle": row.get("repair_cycle"),
                "billing_status": row.get("billing_status"),
                "record_origin": row.get("record_origin", "ledger"),
                "duration_ms": row.get("duration_ms"),
                "usage": {
                    "input_tokens": row.get("input_tokens"),
                    "output_tokens": row.get("output_tokens"),
                    "cached_input_tokens": row.get("cached_input_tokens"),
                    "cache_write_tokens": row.get("cache_write_tokens"),
                    "reasoning_tokens": row.get("reasoning_tokens"),
                    "total_tokens": row.get("total_tokens"),
                    "total_tokens_source": row.get("total_tokens_source"),
                    "provider_reported_cost": row.get("provider_reported_cost"),
                    "provider_cost_currency": safe_reference(row.get("provider_cost_currency")),
                    "source": row.get("usage_source"),
                    "semantics": row.get("usage_semantics"),
                },
                "pricing": {
                    "status": item.get("status"),
                    "reason": item.get("reason"),
                    "billing_mode": item.get("billing_mode"),
                    "currency": item.get("currency"),
                    "pricing_version": item.get("pricing_version"),
                    "pricing_source": item.get("pricing_source"),
                    "entry_source": item.get("entry_source"),
                    "estimated_cost": item.get("estimated_cost"),
                    "estimated_cost_usd": item.get("estimated_cost_usd"),
                    "marginal_cost": item.get("marginal_cost"),
                    "allocated_cost": item.get("allocated_cost"),
                    "effective_cost": item.get("effective_cost"),
                    "effective_cost_usd": item.get("effective_cost_usd"),
                    "quota_consumption": item.get("quota_consumption"),
                    "quota_unit": item.get("quota_unit"),
                    "credit_consumption": item.get("credit_consumption"),
                },
            }
        )
    return audit


def _aggregate_tokens(
    requests: Sequence[Mapping[str, Any]],
    key: str,
) -> dict[str, Any]:
    if not requests:
        return _mv(0.0, "measured", None)
    values: list[tuple[float, str]] = []
    missing = 0
    for row in requests:
        value = _safe_float(row.get(key))
        if value is None:
            missing += 1
            continue
        source = str(row.get("usage_source") or "unavailable")
        values.append((value, source))
    if not values:
        return _mv(None, "unavailable", "usage_field_unavailable")
    total = float(sum(value for value, _ in values))
    if missing > 0:
        return _mv(
            total,
            "partial",
            "some_requests_missing_usage_field",
            missing_requests=missing,
        )
    sources = {source for _, source in values}
    if sources == {"provider_reported"}:
        status = "measured"
    elif sources == {"scripted_fixture"}:
        status = "fixture"
    else:
        status = "estimated"
    return _mv(total, status, None)


def _usage_bundle(requests: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    return {
        "input_tokens": _aggregate_tokens(requests, "input_tokens"),
        "output_tokens": _aggregate_tokens(requests, "output_tokens"),
        "cached_input_tokens": _aggregate_tokens(requests, "cached_input_tokens"),
        "cache_write_tokens": _aggregate_tokens(requests, "cache_write_tokens"),
        "reasoning_tokens": _aggregate_tokens(requests, "reasoning_tokens"),
        "total_tokens": _aggregate_tokens(requests, "total_tokens"),
    }


def _duration_from_spans(spans: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    if not spans:
        return _mv(None, "unavailable", "no_operation_spans")
    known = [item for item in spans if item.get("duration_ms") is not None]
    if not known:
        return _mv(None, "unavailable", "duration_unavailable")
    total = sum(int(item["duration_ms"]) for item in known) / 1000.0
    rounded = round(total, 6)
    missing = len(spans) - len(known)
    if missing:
        return _mv(
            rounded,
            "partial",
            "some_spans_unfinished",
            missing_spans=missing,
        )
    return _mv(rounded, "measured", None)


def _stage_wall_clock(
    stage: str,
    *,
    spans: Sequence[Mapping[str, Any]],
    metrics_doc: Mapping[str, Any],
    trace: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    stage_spans = [
        item for item in spans if item.get("operation") == "stage" and item.get("name") == stage
    ]
    if stage_spans:
        return _duration_from_spans(stage_spans)
    metrics_value = _metrics_stage_wall(metrics_doc, stage)
    if metrics_value is not None:
        return _mv(round(metrics_value, 6), "measured", None)
    durations = [
        float(event["duration_ms"]) / 1000.0
        for event in trace
        if event.get("event") == "gate_result"
        and event.get("stage") == stage
        and event.get("duration_ms") is not None
    ]
    if durations:
        return _mv(round(sum(durations), 6), "measured", None)
    return _mv(None, "unavailable", "no_stage_duration")


def _model_duration(requests: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    if not requests:
        return _mv(0.0, "measured", None)
    durations = [item.get("duration_ms") for item in requests]
    known = [int(value) for value in durations if value is not None]
    if not known:
        return _mv(None, "unavailable", "model_duration_unavailable")
    value = round(sum(known) / 1000.0, 6)
    missing = len(durations) - len(known)
    if missing:
        return _mv(
            value,
            "partial",
            "some_requests_missing_duration",
            missing_requests=missing,
        )
    return _mv(value, "measured", None)


def _tool_duration(stage: str, trace: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    events = [
        event
        for event in trace
        if event.get("event") == "tool_result" and event.get("stage") == stage
    ]
    if not events:
        return _mv(0.0, "measured", None)
    known = [int(event["duration_ms"]) for event in events if event.get("duration_ms") is not None]
    if not known:
        return _mv(None, "unavailable", "tool_duration_unavailable")
    value = round(sum(known) / 1000.0, 6)
    missing = len(events) - len(known)
    if missing:
        return _mv(
            value,
            "partial",
            "some_tool_results_missing_duration",
            missing_events=missing,
        )
    return _mv(value, "measured", None)


def _gate_timings(
    stage: str, spans: Sequence[Mapping[str, Any]]
) -> tuple[dict[str, Any], dict[str, Any]]:
    if stage == "release_verify":
        release_spans = [
            item
            for item in spans
            if item.get("stage") == stage and item.get("operation") == "release"
        ]
        if not release_spans:
            unavailable = _mv(None, "unavailable", "release_spans_unavailable")
            return unavailable, _mv(None, "unavailable", "release_spans_unavailable")
        return _duration_from_spans(release_spans), _mv(0.0, "measured", None)
    gate_spans = [
        item for item in spans if item.get("stage") == stage and item.get("operation") == "gate"
    ]
    if not gate_spans:
        if stage == "verifier_repair":
            unavailable = _mv(None, "unavailable", "gate_spans_unavailable")
            return unavailable, _mv(None, "unavailable", "gate_spans_unavailable")
        return _mv(0.0, "measured", None), _mv(0.0, "measured", None)
    gate_duration = _duration_from_spans(gate_spans)
    groups: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for span in gate_spans:
        group = span.get("parallel_group")
        if isinstance(group, str) and group:
            groups[group].append(span)
    if not groups:
        return gate_duration, _mv(0.0, "measured", None)
    group_spans = {
        str(item.get("parallel_group")): item
        for item in spans
        if item.get("stage") == stage
        and item.get("operation") == "gate_group"
        and item.get("duration_ms") is not None
    }
    total_overlap = 0.0
    complete = True
    for group, members in groups.items():
        group_span = group_spans.get(group)
        if group_span is None:
            complete = False
            continue
        member_ms = [item.get("duration_ms") for item in members]
        if any(value is None for value in member_ms):
            complete = False
            continue
        known_member_ms = [int(value) for value in member_ms if value is not None]
        overlap_ms = max(0, sum(known_member_ms) - int(group_span["duration_ms"]))
        total_overlap += overlap_ms / 1000.0
    if not group_spans:
        return gate_duration, _mv(None, "unavailable", "gate_group_span_unavailable")
    rounded = round(total_overlap, 6)
    if not complete:
        return gate_duration, _mv(rounded, "partial", "some_gate_spans_unfinished")
    return gate_duration, _mv(rounded, "measured", None)


def _operation_duration(parts: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    if any(part.get("status") == "unavailable" for part in parts):
        return _mv(None, "unavailable", "operation_component_unavailable")
    values = [_safe_float(part.get("value")) or 0.0 for part in parts]
    value = round(sum(values), 6)
    if any(part.get("status") == "partial" for part in parts):
        return _mv(value, "partial", "operation_component_partial")
    return _mv(value, "measured", None)


def _ratio_status(requests: Sequence[Mapping[str, Any]]) -> str:
    sources = {str(row.get("usage_source") or "unavailable") for row in requests}
    if sources == {"provider_reported"}:
        return "measured"
    if sources == {"scripted_fixture"}:
        return "fixture"
    return "estimated"


def _context_bundle(
    *,
    requests: Sequence[Mapping[str, Any]],
    contexts: Sequence[Mapping[str, Any]],
    units: Sequence[Mapping[str, Any]],
    compactions: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    instrumented = bool(contexts)
    if instrumented:
        estimated = float(sum(int(item["estimated_request_tokens"]) for item in contexts))
        system = float(sum(int(item["system_instruction_tokens"]) for item in contexts))
        tools = float(sum(int(item["tool_definition_tokens"]) for item in contexts))
        history = float(sum(int(item["conversation_history_tokens"]) for item in contexts))
        tool_results = float(sum(int(item["tool_result_tokens"]) for item in contexts))
        selected = float(sum(int(item["selected_context_tokens"]) for item in contexts))
        introduced = float(sum(int(item["introduced_tokens"]) for item in contexts))
        repeated = float(sum(int(item["repeated_tokens"]) for item in contexts))
        unique = float(sum(int(item["token_estimate"]) for item in units))
        saved = float(sum(int(item["saved_tokens"]) for item in compactions))
        estimated_mv = _mv(estimated, "estimated", None)
        system_mv = _mv(system, "estimated", None)
        tools_mv = _mv(tools, "estimated", None)
        history_mv = _mv(history, "estimated", None)
        tool_results_mv = _mv(tool_results, "estimated", None)
        selected_mv = _mv(selected, "estimated", None)
        introduced_mv = _mv(introduced, "estimated", None)
        repeated_mv = _mv(repeated, "estimated", None)
        unique_mv = _mv(unique, "estimated", None)
        saved_mv = _mv(saved, "estimated", None)
    else:
        estimated_mv = _mv(None, "unavailable", "context_not_instrumented")
        system_mv = _mv(None, "unavailable", "context_not_instrumented")
        tools_mv = _mv(None, "unavailable", "context_not_instrumented")
        history_mv = _mv(None, "unavailable", "context_not_instrumented")
        tool_results_mv = _mv(None, "unavailable", "context_not_instrumented")
        selected_mv = _mv(None, "unavailable", "context_not_instrumented")
        introduced_mv = _mv(None, "unavailable", "context_not_instrumented")
        repeated_mv = _mv(None, "unavailable", "context_not_instrumented")
        unique_mv = _mv(None, "unavailable", "context_not_instrumented")
        saved_mv = _mv(None, "unavailable", "context_not_instrumented")

    # Cache hit ratio
    if not requests:
        cache_ratio = _mv(None, "unavailable", "no_requests")
    else:
        pairs = [
            (_safe_float(row.get("cached_input_tokens")), _safe_float(row.get("input_tokens")))
            for row in requests
        ]
        if any(cached is None or inp is None for cached, inp in pairs):
            cache_ratio = _mv(None, "unavailable", "cached_or_input_tokens_unavailable")
        elif any(str(row.get("usage_source") or "") != "provider_reported" for row in requests):
            cache_ratio = _mv(None, "unavailable", "cache_tokens_not_provider_measured")
        else:
            known_pairs = [
                (float(cached), float(inp))
                for cached, inp in pairs
                if cached is not None and inp is not None
            ]
            total_input = sum(inp for _, inp in known_pairs)
            if total_input <= 0:
                cache_ratio = _mv(None, "unavailable", "zero_denominator")
            else:
                total_cached = sum(cached for cached, _ in known_pairs)
                cache_ratio = _mv(total_cached / total_input, "measured", None)

    # Input/output ratio
    if not requests:
        io_ratio = _mv(None, "unavailable", "no_requests")
    else:
        values = [
            (_safe_float(row.get("input_tokens")), _safe_float(row.get("output_tokens")))
            for row in requests
        ]
        if any(inp is None or out is None for inp, out in values):
            io_ratio = _mv(None, "unavailable", "input_or_output_tokens_unavailable")
        else:
            known_values = [
                (float(inp), float(out))
                for inp, out in values
                if inp is not None and out is not None
            ]
            total_out = sum(out for _, out in known_values)
            if total_out <= 0:
                io_ratio = _mv(None, "unavailable", "zero_denominator")
            else:
                total_in = sum(inp for inp, _ in known_values)
                io_ratio = _mv(total_in / total_out, _ratio_status(requests), None)

    input_mv = _aggregate_tokens(requests, "input_tokens")
    if (
        unique_mv["value"] is not None
        and unique_mv["value"] > 0
        and input_mv["value"] is not None
        and input_mv["status"] in {"measured", "fixture"}
    ):
        caf_status = "estimated" if input_mv["status"] == "measured" else "fixture"
        caf = _mv(float(input_mv["value"]) / float(unique_mv["value"]), caf_status, None)
    else:
        reason = (
            "zero_denominator"
            if unique_mv["value"] == 0
            else "unique_context_unavailable"
            if unique_mv["value"] is None
            else "input_tokens_unavailable"
        )
        caf = _mv(None, "unavailable", reason)

    if (
        estimated_mv["value"] is not None
        and unique_mv["value"] is not None
        and unique_mv["value"] > 0
    ):
        caf_proxy = _mv(
            float(estimated_mv["value"]) / float(unique_mv["value"]),
            "estimated",
            None,
        )
    else:
        reason = (
            "zero_denominator"
            if unique_mv["value"] == 0
            else "unique_context_unavailable"
            if unique_mv["value"] is None
            else "context_not_instrumented"
        )
        caf_proxy = _mv(None, "unavailable", reason)

    return {
        "instrumented": instrumented,
        "context_requests": len(contexts),
        "estimated_request_tokens": estimated_mv,
        "system_instruction_tokens": system_mv,
        "tool_definition_tokens": tools_mv,
        "conversation_history_tokens": history_mv,
        "tool_result_tokens": tool_results_mv,
        "selected_context_tokens": selected_mv,
        "unique_introduced_tokens": unique_mv,
        "introduced_tokens": introduced_mv,
        "repeated_tokens": repeated_mv,
        "compaction_saved_tokens": saved_mv,
        "cache_hit_ratio": cache_ratio,
        "input_output_ratio": io_ratio,
        "caf": caf,
        "caf_proxy": caf_proxy,
    }


def _latest_gates(store: Any, run_id: str) -> dict[str, str]:
    gates: dict[str, str] = {}
    for row in store.list_gate_evidence(run_id):
        gate_id = str(row.get("gate_id") or "")
        if gate_id:
            gates[gate_id] = str(row.get("status") or "")
    return dict(sorted(gates.items()))


def _counter_values(store: Any, run_id: str) -> dict[str, int]:
    event_counts = store.counter_event_counts(run_id)
    return {
        "repair_attempts": max(
            store.max_checkpoint_counter(run_id, "repair_attempts"),
            int(event_counts.get("repair_attempt", 0)),
        ),
        "schema_retries": max(
            store.max_checkpoint_counter(run_id, "schema_retries"),
            int(event_counts.get("schema_retry", 0)),
        ),
    }


def _failure_details(
    run: Mapping[str, Any],
    *,
    success: bool,
    gates: Mapping[str, str],
    trace: Sequence[Mapping[str, Any]],
    observed_stages: Sequence[str],
) -> tuple[str | None, str | None]:
    if success:
        return None, None
    status = str(run.get("status") or "unknown")
    error_code = run.get("error_code")
    observed = list(observed_stages)

    def last_trace_stage(predicate: Any) -> str | None:
        for event in reversed(trace):
            if predicate(event):
                stage = event.get("stage")
                if isinstance(stage, str) and stage:
                    return stage if stage in CANONICAL_STAGES else "other"
        return None

    if status == "running":
        return (
            last_trace_stage(lambda event: event.get("status") == "resumed" or True)
            or (observed[-1] if observed else str(run.get("next_stage") or "unknown")),
            "interrupted",
        )
    if status == "rejected_spec":
        return "spec_gate", str(error_code or "rejected_spec")
    if status == "plan_failed":
        return "planner", str(error_code or "plan_failed")
    if status == "rejected_by_human":
        return "human_gate", str(error_code or "rejected_by_human")
    if status == "limit_exceeded":
        stage = last_trace_stage(lambda event: event.get("event") == "limit")
        return stage or (observed[-1] if observed else "unknown"), "limit_exceeded"
    if status in {"paused_for_approval", "approved_pending_builder"}:
        stage = "human_gate" if status == "paused_for_approval" else "builder"
        return stage, status
    if status == "failed":
        stage = last_trace_stage(
            lambda event: (
                event.get("event") in {"gate_result", "transition", "model_response"}
                and (
                    event.get("status") in {"fail", "error"} or event.get("error_code") is not None
                )
            )
        )
        if stage is None:
            if any(gates.get(gate_id) == "fail" for gate_id in ("G3", "G4", "G5")):
                stage = "verifier_repair"
            elif gates.get("G1") == "fail":
                stage = "spec_gate"
            elif gates.get("G2") == "fail":
                stage = "planner"
            elif observed:
                stage = observed[-1]
            else:
                stage = str(run.get("next_stage") or "unknown")
        return stage, str(error_code or "failed")
    return (
        last_trace_stage(lambda event: event.get("error_code") is not None)
        or (observed[-1] if observed else "unknown"),
        str(error_code or status),
    )


def _model_metadata(
    requests: Sequence[Mapping[str, Any]],
    run: Mapping[str, Any],
    legacy_overrides: Mapping[str, Any] | None,
    *,
    used_legacy: bool,
) -> dict[str, Any]:
    ids = sorted(
        {
            safe_reference(row.get("model_id")) or "redacted_reference"
            for row in requests
            if isinstance(row.get("model_id"), str) and row.get("model_id")
        }
    )
    providers = sorted(
        {
            safe_reference(row.get("provider")) or "redacted_reference"
            for row in requests
            if isinstance(row.get("provider"), str) and row.get("provider")
        }
    )
    if legacy_overrides and legacy_overrides.get("model_id"):
        source = safe_reference(legacy_overrides.get("source")) or "documented"
    elif used_legacy and not ids:
        source = "unknown"
    elif used_legacy:
        source = "run_config"
    elif ids:
        source = "ledger"
    else:
        source = "unknown"
    if not ids:
        config = {}
        raw = run.get("config_json")
        if isinstance(raw, str):
            try:
                parsed = json.loads(raw)
            except json.JSONDecodeError:
                parsed = {}
            if isinstance(parsed, dict):
                config = parsed
        alias = config.get("model_alias")
        if isinstance(alias, str) and alias:
            ids = [safe_reference(alias) or "redacted_reference"]
            source = "run_config"
    return {
        "ids": ids,
        "providers": providers,
        "attribution_source": safe_reference(source),
        "identifiers_sanitized": True,
    }


def _normalize_stage(stage: Any) -> str:
    value = str(stage or "other")
    return value if value in CANONICAL_STAGES else "other"


def _bundle_for_subset(
    *,
    stage: str | None,
    requests: Sequence[Mapping[str, Any]],
    evaluated: Sequence[Mapping[str, Any]],
    model_calls: Sequence[Mapping[str, Any]],
    trace: Sequence[Mapping[str, Any]],
    spans: Sequence[Mapping[str, Any]],
    metrics_doc: Mapping[str, Any],
    contexts: Sequence[Mapping[str, Any]],
    units: Sequence[Mapping[str, Any]],
    compactions: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    elapsed = _stage_wall_clock(
        stage if stage is not None else "unknown",
        spans=spans,
        metrics_doc=metrics_doc,
        trace=trace,
    )
    if stage is None:
        elapsed = _total_wall_clock(
            spans=spans, metrics_doc=metrics_doc, trace=trace, stages=STAGE_LABELS
        )
    model_duration = _model_duration(requests)
    if stage is None:
        tool_duration = _sum_stage_metric_values(
            [
                _tool_duration(item, trace)
                for item in sorted(
                    {
                        _normalize_stage(event.get("stage"))
                        for event in trace
                        if event.get("event") == "tool_result"
                    }
                    | set(m for m in CANONICAL_STAGES if any(s.get("stage") == m for s in spans))
                )
            ]
        )
        gate_stages = {
            str(s.get("stage")) for s in spans if s.get("operation") in {"gate", "release"}
        }
        if any(_normalize_stage(row.get("stage")) == "verifier_repair" for row in requests):
            gate_stages.add("verifier_repair")
        release_present = any(
            s.get("operation") == "stage" and s.get("name") == "release_verify" for s in spans
        ) or any(_normalize_stage(event.get("stage")) == "release_verify" for event in trace)
        if release_present:
            gate_stages.add("release_verify")
        gate_duration = _sum_stage_metric_values(
            [_gate_timings(item, spans)[0] for item in sorted(gate_stages)]
        )
        overlap = _sum_stage_metric_values(
            [_gate_timings(item, spans)[1] for item in sorted(gate_stages)]
        )
    else:
        tool_duration = _tool_duration(stage, trace)
        gate_duration, overlap = _gate_timings(stage, spans)

    operation_duration = _operation_duration([model_duration, tool_duration, gate_duration])
    outcomes = Counter(
        "interrupted"
        if row.get("status") == "interrupted"
        else str(row.get("outcome") or ("success" if row.get("status") == "completed" else "error"))
        for row in requests
    )
    cost = _aggregate_cost(requests, evaluated)
    retry_pairs = [
        (row, item)
        for row, item in zip(requests, evaluated, strict=True)
        if row.get("reason") in RETRY_REASONS
    ]
    repair_pairs = [
        (row, item)
        for row, item in zip(requests, evaluated, strict=True)
        if row.get("repair_cycle") is not None
    ]
    fallback_pairs = [
        (row, item)
        for row, item in zip(requests, evaluated, strict=True)
        if int(row.get("fallback_index") or 0) > 0
    ]
    context = _context_bundle(
        requests=requests,
        contexts=contexts,
        units=units,
        compactions=compactions,
    )
    if any(str(row.get("reason") or "") == "unknown" for row in requests):
        retry_cost = _unavailable_cost("retry_reason_unavailable")
    else:
        retry_cost = _aggregate_cost(
            [row for row, _ in retry_pairs],
            [item for _, item in retry_pairs],
        )
    return {
        "logical_calls": sum(
            1
            for call in model_calls
            if stage is None or _normalize_stage(call.get("stage")) == stage
        ),
        "api_requests": len(requests),
        "requests_by_outcome": dict(sorted(outcomes.items())),
        "wall_clock": elapsed,
        "model_api_duration": model_duration,
        "tool_duration": tool_duration,
        "gate_duration": gate_duration,
        "parallel_overlap": overlap,
        "operation_duration": operation_duration,
        "usage": _usage_bundle(requests),
        "cost": cost,
        "retry_cost": retry_cost,
        "repair_cost": _aggregate_cost(
            [row for row, _ in repair_pairs],
            [item for _, item in repair_pairs],
        ),
        "fallback_cost": _aggregate_cost(
            [row for row, _ in fallback_pairs],
            [item for _, item in fallback_pairs],
        ),
        "context": context,
    }


def _sum_stage_metric_values(metrics: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    if not metrics:
        return _mv(0.0, "measured", None)
    if any(metric.get("status") == "unavailable" for metric in metrics):
        return _mv(None, "unavailable", "some_component_unavailable")
    total = sum(float(metric.get("value") or 0.0) for metric in metrics)
    if any(metric.get("status") == "partial" for metric in metrics):
        return _mv(round(total, 6), "partial", "some_component_partial")
    return _mv(round(total, 6), "measured", None)


def _total_wall_clock(
    *,
    spans: Sequence[Mapping[str, Any]],
    metrics_doc: Mapping[str, Any],
    trace: Sequence[Mapping[str, Any]],
    stages: Sequence[str],
) -> dict[str, Any]:
    unfinished_stage = any(
        span.get("operation") == "stage"
        and (span.get("duration_ms") is None or span.get("status") == "running")
        for span in spans
    )
    metrics_value = _metrics_wall_clock(metrics_doc)
    has_stage_spans = any(span.get("operation") == "stage" for span in spans)
    if metrics_value is not None and not has_stage_spans:
        return _mv(round(metrics_value, 6), "measured", None)
    stage_values = [
        _stage_wall_clock(stage, spans=spans, metrics_doc={}, trace=trace) for stage in stages
    ]
    known = [item for item in stage_values if item.get("value") is not None]
    incomplete = unfinished_stage or any(
        item.get("status") in {"partial", "unavailable"} for item in stage_values
    )
    spans_total = float(sum(float(item["value"]) for item in known))
    if metrics_value is not None:
        combined = max(metrics_value, spans_total)
        if incomplete:
            return _mv(round(combined, 6), "partial", "unfinished_stage_span")
        return _mv(round(combined, 6), "measured", None)
    if not known:
        reason = "unfinished_stage_span" if unfinished_stage else "no_wall_clock"
        return _mv(None, "unavailable", reason)
    return _mv(
        round(spans_total, 6),
        "partial" if incomplete else "measured",
        "some_stage_durations_unavailable" if incomplete else None,
    )


def load_acceptance_file(path: str | Path) -> dict[str, dict[str, Any]]:
    """Loads optional explicit independent acceptance records keyed by run_id."""
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"acceptance_file_invalid: {type(exc).__name__}") from exc
    if not isinstance(raw, dict) or raw.get("schema_version") != "1":
        raise ValueError("acceptance_file_invalid: schema_version must be '1'")
    records = raw.get("records")
    if not isinstance(records, list):
        raise ValueError("acceptance_file_invalid: records must be a list")
    result: dict[str, dict[str, Any]] = {}
    for index, item in enumerate(records):
        if not isinstance(item, dict):
            raise ValueError(f"acceptance_file_invalid: record {index} must be an object")
        run_id = item.get("run_id")
        if not isinstance(run_id, str) or not run_id.strip():
            raise ValueError(f"acceptance_file_invalid: record {index} requires run_id")
        accepted = item.get("accepted")
        if not isinstance(accepted, bool):
            raise ValueError(f"acceptance_file_invalid: record {index} accepted must be boolean")
        if run_id in result:
            raise ValueError(f"acceptance_file_invalid: duplicate run_id {run_id}")
        record = dict(item)
        for key in ("quality_score", "quality_threshold"):
            if (
                key in record
                and record[key] is not None
                and not isinstance(record[key], (int, float))
            ):
                raise ValueError(f"acceptance_file_invalid: record {index} {key} must be numeric")
        result[run_id] = record
    return result


def _acceptance_for_run(
    run_id: str,
    acceptance: Mapping[str, Mapping[str, Any]] | None,
) -> dict[str, Any]:
    if not acceptance or run_id not in acceptance:
        return {
            "status": "unavailable",
            "reason": "independent_acceptance_unavailable",
        }
    record = acceptance[run_id]
    accepted = bool(record.get("accepted"))
    score = _safe_float(record.get("quality_score"))
    threshold = _safe_float(record.get("quality_threshold"))
    meets = score >= threshold if score is not None and threshold is not None else None
    return {
        "status": "accepted" if accepted else "rejected",
        "reason": None,
        "quality_score": score,
        "quality_threshold": threshold,
        "meets_quality_threshold": meets,
        "reviewer": safe_reference(record.get("reviewer")),
    }


def build_run_economics(
    store: Any,
    run_id: str,
    *,
    pricing: PricingCatalog | None = None,
    acceptance: Mapping[str, Mapping[str, Any]] | None = None,
    legacy_overrides: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Builds a deterministic per-run economic report for any run outcome."""

    run = store.get_run(run_id)
    ledger_rows = store.list_model_api_requests(run_id)
    ledger_requests = [_normalize_request(row) for row in ledger_rows]
    legacy_candidates = _legacy_requests(store, run_id, run, legacy_overrides)
    if ledger_requests:
        boundary = store.legacy_model_call_boundary(run_id)
        cutoff = boundary if boundary is not None else 0
        legacy_only = [
            row
            for row in legacy_candidates
            if isinstance(row.get("logical_call_id"), int) and row["logical_call_id"] <= cutoff
        ]
    else:
        legacy_only = legacy_candidates
    unrecoverable = _unrecoverable_legacy_requests(store, run_id, ledger_rows, run)
    if unrecoverable:
        legacy_only = [*legacy_only, *unrecoverable]
    used_legacy = bool(legacy_only)
    if ledger_requests and legacy_only:
        requests = sorted(
            [*ledger_requests, *legacy_only],
            key=lambda row: (
                str(row.get("started_at") or row.get("created_at") or ""),
                str(row.get("id") or ""),
            ),
        )
        request_source = "mixed_ledger_and_legacy"
    elif legacy_only:
        requests = legacy_only
        request_source = "legacy_reconstruction"
    else:
        requests = ledger_requests
        request_source = "ledger"
    model_calls = store.list_model_calls(run_id)
    trace = store.list_trace_events(run_id)
    spans = store.list_operation_spans(run_id)
    contexts = store.list_model_contexts(run_id)
    units = store.list_context_units(run_id)
    compactions = store.list_context_compaction_events(run_id)
    metrics_doc = _read_metrics_document(store)

    if pricing is not None and requests:
        evaluated = evaluate_request_costs(requests, pricing)
    else:
        evaluated = _no_pricing_results(requests)

    gates = _latest_gates(store, run_id)
    status = str(run.get("status") or "unknown")
    success = status == "completed" and all(
        gates.get(gate_id) == "pass" for gate_id in REQUIRED_GATE_IDS
    )
    observed_stages: list[str] = []
    for row in requests:
        stage = _normalize_stage(row.get("stage"))
        if stage not in observed_stages:
            observed_stages.append(stage)
    for event in trace:
        stage = event.get("stage")
        if isinstance(stage, str) and stage:
            normalized = _normalize_stage(stage)
            if normalized not in observed_stages:
                observed_stages.append(normalized)
    for span in spans:
        stage = span.get("stage")
        if isinstance(stage, str) and stage:
            normalized = _normalize_stage(stage)
            if normalized not in observed_stages:
                observed_stages.append(normalized)
    ordered_stages = [stage for stage in STAGE_LABELS if stage in observed_stages]

    failure_stage, failure_classification = _failure_details(
        run,
        success=success,
        gates=gates,
        trace=trace,
        observed_stages=ordered_stages,
    )
    counters = _counter_values(store, run_id)
    approvals = store.list_approvals(run_id)
    resumes = sum(1 for event in trace if event.get("event") == "resume")
    manual = {
        "total": len(approvals) + resumes,
        "human_decisions": len(approvals),
        "resumes": resumes,
    }

    stages: dict[str, dict[str, Any]] = {}
    for stage in ordered_stages:
        stage_pairs = [
            (row, item)
            for row, item in zip(requests, evaluated, strict=True)
            if _normalize_stage(row.get("stage")) == stage
        ]
        stage_requests = [row for row, _ in stage_pairs]
        stage_evaluated = [item for _, item in stage_pairs]
        stage_contexts = [item for item in contexts if _normalize_stage(item.get("stage")) == stage]
        stage_units = [item for item in units if _normalize_stage(item.get("first_stage")) == stage]
        stage_compactions = [
            item for item in compactions if _normalize_stage(item.get("stage")) == stage
        ]
        stages[stage] = _bundle_for_subset(
            stage=stage,
            requests=stage_requests,
            evaluated=stage_evaluated,
            model_calls=model_calls,
            trace=trace,
            spans=spans,
            metrics_doc=metrics_doc,
            contexts=stage_contexts,
            units=stage_units,
            compactions=stage_compactions,
        )

    totals = _bundle_for_subset(
        stage=None,
        requests=requests,
        evaluated=evaluated,
        model_calls=model_calls,
        trace=trace,
        spans=spans,
        metrics_doc=metrics_doc,
        contexts=contexts,
        units=units,
        compactions=compactions,
    )
    totals["wall_clock"] = _total_wall_clock(
        spans=spans,
        metrics_doc=metrics_doc,
        trace=trace,
        stages=ordered_stages,
    )

    total_tokens = totals["usage"]["total_tokens"]
    total_cost = totals["cost"]["accounted"]
    for _stage_name, bundle in stages.items():
        stage_tokens = bundle["usage"]["total_tokens"]
        if (
            stage_tokens["value"] is not None
            and total_tokens["value"] is not None
            and total_tokens["value"] > 0
            and stage_tokens["status"] in COMPLETE_TOKEN_STATUSES
            and total_tokens["status"] in COMPLETE_TOKEN_STATUSES
        ):
            bundle["share_of_total_tokens"] = _mv(
                float(stage_tokens["value"]) / float(total_tokens["value"]),
                "estimated",
                None,
            )
        else:
            bundle["share_of_total_tokens"] = _mv(None, "unavailable", "total_tokens_unavailable")
        stage_cost = bundle["cost"]["accounted"]
        if (
            stage_cost["value"] is not None
            and total_cost["value"] is not None
            and total_cost["value"] > 0
            and stage_cost["status"] in COMPLETE_COST_STATUSES
            and total_cost["status"] in COMPLETE_COST_STATUSES
        ):
            bundle["share_of_total_cost"] = _mv(
                float(stage_cost["value"]) / float(total_cost["value"]),
                "estimated",
                None,
            )
        else:
            bundle["share_of_total_cost"] = _mv(None, "unavailable", "total_cost_unavailable")

    warnings: list[str] = []
    if used_legacy:
        warnings.append("legacy_logical_rows_as_physical_proxy")
        warnings.append("legacy_physical_attempts_unverified")
    if ledger_requests and legacy_only:
        warnings.append("mixed_pre_v2_and_v2_accounting")
    if unrecoverable:
        warnings.append("legacy_pre_upgrade_attempt_unrecoverable")
    if any(row.get("status") == "interrupted" for row in requests):
        warnings.append("interrupted_provider_request_billing_unknown")
    if any(row.get("billing_status") == "unknown" for row in requests):
        warnings.append("billing_uncertainty_present")
    if requests and pricing is None:
        warnings.append("no_pricing_catalog")
    if totals["cost"]["status"] in {"partial", "unavailable"} and requests:
        warnings.append("incomplete_cost_coverage")
    if requests and not contexts:
        warnings.append("context_metrics_unavailable")

    usage_sources = Counter(str(row.get("usage_source") or "unavailable") for row in requests)
    model_metadata = _model_metadata(requests, run, legacy_overrides, used_legacy=used_legacy)
    return {
        "schema_version": "1",
        "run_id": run_id,
        "mode": run.get("mode"),
        "factory_version": run.get("factory_version"),
        "service_name": run.get("service_name"),
        "spec_digest": run.get("spec_digest"),
        "created_at": run.get("created_at"),
        "status": status,
        "model": model_metadata,
        "outcome": {
            "success": success,
            "final_status": status,
            "failure_stage": failure_stage,
            "failure_classification": failure_classification,
            "repair_attempts": int(counters.get("repair_attempts") or 0),
            "schema_retries": int(counters.get("schema_retries") or 0),
            "manual_interventions": manual,
            "gates": gates,
        },
        "measurement": {
            "request_source": request_source,
            "legacy_proxy_requests": len(legacy_only),
            "physical_request_count_status": ("unverified" if legacy_only else "verified"),
            "usage_sources": dict(sorted(usage_sources.items())),
            "context_estimator": CONTEXT_ESTIMATOR,
            "pricing_version": (
                safe_reference(pricing.pricing_version) if pricing is not None else None
            ),
            "pricing_source": safe_reference(pricing.source) if pricing is not None else None,
            "warnings": warnings,
        },
        "wall_clock": totals["wall_clock"],
        "totals": totals,
        "stages": stages,
        "context": totals["context"],
        "cost": totals["cost"],
        "requests": _request_audit(requests, evaluated),
        "acceptance": _acceptance_for_run(run_id, acceptance),
    }


__all__ = [
    "CANONICAL_STAGES",
    "build_run_economics",
    "load_acceptance_file",
]
