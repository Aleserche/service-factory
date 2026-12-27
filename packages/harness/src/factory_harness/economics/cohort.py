"""Deterministic cohort KPI aggregation over per-run economic reports."""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from collections.abc import Callable, Hashable, Mapping, Sequence
from copy import deepcopy
from pathlib import Path
from typing import Any

from factory_harness.economics.aggregation import build_run_economics
from factory_harness.economics.pricing import PricingCatalog
from factory_harness.economics.provenance import SAFE_REFERENCE_PATTERN, safe_reference
from factory_harness.state.store import RunStore

COMPLETE_COST_STATUSES = frozenset({"measured", "estimated", "zero_marginal"})
COMPLETE_TOKEN_STATUSES = frozenset({"measured", "estimated", "fixture"})
KPI_TOKEN_STATUSES = frozenset({"measured", "fixture"})


def _physical_status(doc: Mapping[str, Any]) -> str:
    measurement = _as_dict(doc.get("measurement"))
    status = measurement.get("physical_request_count_status")
    return str(status) if isinstance(status, str) and status else "verified"


KPI_NAMES: tuple[tuple[str, str], ...] = (
    ("cost_per_attempt", "Cost per Attempt"),
    ("cost_per_successful_service", "Cost per Successful Service"),
    ("cost_per_accepted_service", "Cost per Accepted Service"),
    ("cost_per_quality_level", "Cost per Quality Level"),
    ("first_pass_success_rate", "First-pass Success Rate"),
    ("overall_attempt_success_rate", "Overall Attempt Success Rate"),
    ("repair_cost_ratio", "Repair Cost Ratio"),
    ("failure_waste_ratio", "Failure Waste Ratio"),
    ("retry_overhead_ratio", "Retry Overhead Ratio"),
    ("tokens_per_successful_service", "Tokens per Successful Service"),
    ("time_per_successful_service", "Time per Successful Service"),
)


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    return None


def _mv(value: float | None, status: str, reason: str | None = None) -> dict[str, Any]:
    return {"value": value, "status": status, "reason": reason}


def load_model_attribution(path: str | Path) -> dict[str, dict[str, Any]]:
    """Loads explicit historical model attribution with provenance."""
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"model_attribution_invalid: {type(exc).__name__}") from exc
    if not isinstance(raw, dict) or raw.get("schema_version") != "1":
        raise ValueError("model_attribution_invalid: schema_version must be '1'")
    runs = raw.get("runs")
    if not isinstance(runs, dict):
        raise ValueError("model_attribution_invalid: runs must be an object")
    result: dict[str, dict[str, Any]] = {}
    for run_id, record in runs.items():
        if not isinstance(run_id, str) or not run_id.strip():
            raise ValueError("model_attribution_invalid: run_id must be non-blank")
        if not isinstance(record, dict):
            raise ValueError(f"model_attribution_invalid: {run_id} must be an object")
        model_id = record.get("model_id")
        if not isinstance(model_id, str) or not model_id.strip():
            raise ValueError(f"model_attribution_invalid: {run_id} requires model_id")
        provider = record.get("provider")
        if provider is not None and (not isinstance(provider, str) or not provider.strip()):
            raise ValueError(f"model_attribution_invalid: {run_id} provider must be non-blank")
        source = record.get("source", "documented")
        if not isinstance(source, str) or not source.strip():
            raise ValueError(f"model_attribution_invalid: {run_id} source must be non-blank")
        result[run_id] = {
            "model_id": model_id.strip(),
            "provider": provider.strip() if isinstance(provider, str) else None,
            "source": source.strip(),
        }
    return result


def _safe_model_refs(values: Any, *, already_sanitized: bool = False) -> list[str]:
    if not isinstance(values, list):
        return []
    result: list[str] = []
    for item in values:
        if not isinstance(item, str) or not item:
            continue
        if already_sanitized and SAFE_REFERENCE_PATTERN.fullmatch(item):
            result.append(item)
        else:
            result.append(safe_reference(item) or "redacted_reference")
    return result


def _safe_scalar(value: Any, *, already_sanitized: bool = False) -> str | None:
    if already_sanitized and isinstance(value, str) and SAFE_REFERENCE_PATTERN.fullmatch(value):
        return value
    return safe_reference(value)


def _apply_attribution(
    document: Mapping[str, Any],
    attribution: Mapping[str, Mapping[str, Any]] | None,
) -> dict[str, Any]:
    doc = deepcopy(dict(document))
    run_id = doc.get("run_id")
    existing_model = _as_dict(doc.get("model"))
    existing_sanitized = existing_model.get("identifiers_sanitized") is True
    ids = _safe_model_refs(existing_model.get("ids"), already_sanitized=existing_sanitized)
    providers = _safe_model_refs(
        existing_model.get("providers"), already_sanitized=existing_sanitized
    )
    attribution_source = _safe_scalar(
        existing_model.get("attribution_source"), already_sanitized=existing_sanitized
    )
    if attribution and isinstance(run_id, str) and run_id in attribution:
        record = attribution[run_id]
        ids = _safe_model_refs([record.get("model_id")])
        if record.get("provider"):
            providers = _safe_model_refs([record.get("provider")])
        attribution_source = safe_reference(record.get("source")) or "documented"
    if existing_model or attribution:
        doc["model"] = {
            "ids": ids,
            "providers": providers,
            "attribution_source": attribution_source,
            "identifiers_sanitized": True,
        }
    return doc


def _acceptance_for(
    doc: Mapping[str, Any],
    acceptance: Mapping[str, Mapping[str, Any]] | None,
) -> dict[str, Any]:
    run_id = doc.get("run_id")
    if acceptance is not None:
        record = acceptance.get(run_id) if isinstance(run_id, str) else None
        if record is None:
            return {"status": "unavailable", "reason": "independent_acceptance_unavailable"}
        accepted = bool(record.get("accepted"))
        score = _number(record.get("quality_score"))
        threshold = _number(record.get("quality_threshold"))
        return {
            "status": "accepted" if accepted else "rejected",
            "reason": None,
            "quality_score": score,
            "quality_threshold": threshold,
            "meets_quality_threshold": (
                score >= threshold if score is not None and threshold is not None else None
            ),
        }
    raw = doc.get("acceptance")
    if isinstance(raw, dict) and raw.get("status") in {"accepted", "rejected"}:
        return {
            "status": raw.get("status"),
            "reason": None,
            "quality_score": _number(raw.get("quality_score")),
            "quality_threshold": _number(raw.get("quality_threshold")),
            "meets_quality_threshold": raw.get("meets_quality_threshold"),
        }
    return {"status": "unavailable", "reason": "independent_acceptance_unavailable"}


def _cost_accounted(doc: Mapping[str, Any], key: str = "cost") -> tuple[str, float | None]:
    totals = _as_dict(doc.get("totals"))
    if key == "cost":
        bundle = _as_dict(totals.get("cost"))
    else:
        bundle = _as_dict(totals.get(key))
    accounted = _as_dict(bundle.get("accounted"))
    status = str(accounted.get("status") or bundle.get("status") or "unavailable")
    value = _number(accounted.get("value"))
    if value is None:
        value = _number(bundle.get("value"))
    if status not in COMPLETE_COST_STATUSES:
        return status, None
    return status, value


def _sum_costs(
    docs: Sequence[Mapping[str, Any]],
    key: str = "cost",
    *,
    label: str = "cost",
) -> dict[str, Any]:
    if not docs:
        return {
            "status": "measured",
            "value": 0.0,
            "complete": True,
            "reason": None,
            "coverage": {"total": 0, "complete": 0},
        }
    statuses: list[str] = []
    values: list[float] = []
    incomplete = 0
    for doc in docs:
        status, value = _cost_accounted(doc, key)
        statuses.append(status)
        if value is None:
            incomplete += 1
        else:
            values.append(value)
    coverage = {"total": len(docs), "complete": len(values)}
    if incomplete == 0:
        if all(status == "measured" for status in statuses):
            status = "measured"
        elif all(status == "zero_marginal" for status in statuses):
            status = "zero_marginal"
        else:
            status = "estimated"
        return {
            "status": status,
            "value": float(sum(values)),
            "complete": True,
            "reason": None,
            "coverage": coverage,
        }
    if values:
        return {
            "status": "partial",
            "value": float(sum(values)),
            "complete": False,
            "reason": f"{label}_incomplete",
            "coverage": coverage,
        }
    return {
        "status": "unavailable",
        "value": None,
        "complete": False,
        "reason": f"{label}_unavailable",
        "coverage": coverage,
    }


def _sum_metric(
    docs: Sequence[Mapping[str, Any]],
    extractor: Callable[[Mapping[str, Any]], Mapping[str, Any] | None],
    *,
    allowed_statuses: frozenset[str],
    incomplete_reason: str,
) -> dict[str, Any]:
    if not docs:
        return {"status": "measured", "value": 0.0, "complete": True, "reason": None}
    statuses: list[str] = []
    values: list[float] = []
    for doc in docs:
        metric = extractor(doc) or {}
        status = str(metric.get("status") or "unavailable")
        value = _number(metric.get("value"))
        statuses.append(status)
        if value is not None and status in allowed_statuses:
            values.append(value)
    if len(values) != len(docs):
        return {
            "status": "partial" if values else "unavailable",
            "value": float(sum(values)) if values else None,
            "complete": False,
            "reason": incomplete_reason,
        }
    if all(status == "measured" for status in statuses):
        status = "measured"
    elif all(status == "zero_marginal" for status in statuses):
        status = "zero_marginal"
    elif all(status == "fixture" for status in statuses):
        status = "fixture"
    else:
        status = "estimated"
    return {"status": status, "value": float(sum(values)), "complete": True, "reason": None}


def _token_metric(doc: Mapping[str, Any], key: str) -> Mapping[str, Any]:
    totals = _as_dict(doc.get("totals"))
    usage = _as_dict(totals.get("usage"))
    return _as_dict(usage.get(key))


def _wall_metric(doc: Mapping[str, Any]) -> Mapping[str, Any]:
    return _as_dict(doc.get("wall_clock"))


def _kpi(
    value: float | None,
    status: str,
    reason: str | None,
    *,
    numerator: Any = None,
    denominator: Any = None,
    coverage: Any = None,
    pricing_versions: Sequence[str] | None = None,
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "value": value,
        "status": status,
        "reason": reason,
        "numerator": numerator,
        "denominator": denominator,
    }
    if coverage is not None:
        result["coverage"] = coverage
    if pricing_versions is not None:
        result["pricing_versions"] = list(pricing_versions)
    return result


def _ratio_kpis(
    value: float | None,
    reason: str | None,
    *,
    numerator: float | None,
    denominator: float | None,
    pricing_versions: Sequence[str],
    coverage: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    if value is not None:
        return _kpi(
            value,
            "estimated",
            None,
            numerator=numerator,
            denominator=denominator,
            coverage=coverage,
            pricing_versions=pricing_versions,
        )
    return _kpi(
        None,
        "unavailable",
        reason,
        numerator=numerator,
        denominator=denominator,
        coverage=coverage,
        pricing_versions=pricing_versions,
    )


def _model_key(doc: Mapping[str, Any]) -> str:
    model = _as_dict(doc.get("model"))
    cleaned = sorted(
        _safe_model_refs(
            model.get("ids"), already_sanitized=model.get("identifiers_sanitized") is True
        )
    )
    return ",".join(cleaned) if cleaned else "unknown"


def _first_attempt_flags(
    docs: Sequence[Mapping[str, Any]],
    cohort_key: Callable[[Mapping[str, Any]], Hashable] | None,
) -> dict[str, bool]:
    def default_key(doc: Mapping[str, Any]) -> tuple[str, ...]:
        return (
            str(doc.get("service_name") or ""),
            str(doc.get("spec_digest") or ""),
            _model_key(doc),
            str(doc.get("factory_version") or ""),
        )

    key_func = cohort_key or default_key
    ordered = sorted(
        docs, key=lambda doc: (str(doc.get("created_at") or ""), str(doc.get("run_id") or ""))
    )
    first_by_group: dict[Hashable, str] = {}
    flags: dict[str, bool] = {}
    for doc in ordered:
        run_id = str(doc.get("run_id") or "")
        key = key_func(doc)
        if key not in first_by_group:
            first_by_group[key] = run_id
            flags[run_id] = True
        else:
            flags[run_id] = False
    return flags


def _run_summary(
    doc: Mapping[str, Any],
    *,
    first_attempt: bool,
    acceptance: Mapping[str, Any],
) -> dict[str, Any]:
    totals = _as_dict(doc.get("totals"))
    outcome = _as_dict(doc.get("outcome"))
    cost_status, cost_value = _cost_accounted(doc, "cost")
    repair_status, repair_value = _cost_accounted(doc, "repair_cost")
    retry_status, retry_value = _cost_accounted(doc, "retry_cost")
    fallback_status, fallback_value = _cost_accounted(doc, "fallback_cost")
    model = _as_dict(doc.get("model"))
    context = _as_dict(doc.get("context"))
    token_metric = _token_metric(doc, "total_tokens")
    manual = _as_dict(outcome.get("manual_interventions"))
    return {
        "run_id": doc.get("run_id"),
        "created_at": doc.get("created_at"),
        "service_name": doc.get("service_name"),
        "spec_digest": doc.get("spec_digest"),
        "factory_version": doc.get("factory_version"),
        "model_ids": _safe_model_refs(
            model.get("ids"), already_sanitized=model.get("identifiers_sanitized") is True
        ),
        "model_attribution_source": _safe_scalar(
            model.get("attribution_source"),
            already_sanitized=model.get("identifiers_sanitized") is True,
        ),
        "physical_request_count_status": _physical_status(doc),
        "legacy_proxy_requests": int(
            _as_dict(doc.get("measurement")).get("legacy_proxy_requests") or 0
        ),
        "status": doc.get("status"),
        "success": bool(outcome.get("success")),
        "failure_stage": outcome.get("failure_stage"),
        "failure_classification": outcome.get("failure_classification"),
        "repair_attempts": int(outcome.get("repair_attempts") or 0),
        "schema_retries": int(outcome.get("schema_retries") or 0),
        "manual_interventions": int(manual.get("total") or 0),
        "first_attempt": first_attempt,
        "logical_calls": int(totals.get("logical_calls") or 0),
        "api_requests": int(totals.get("api_requests") or 0),
        "requests_by_outcome": dict(totals.get("requests_by_outcome") or {}),
        "wall_clock_s": _number(_wall_metric(doc).get("value")),
        "wall_clock_status": _wall_metric(doc).get("status"),
        "input_tokens": _number(_token_metric(doc, "input_tokens").get("value")),
        "output_tokens": _number(_token_metric(doc, "output_tokens").get("value")),
        "total_tokens": _number(token_metric.get("value")),
        "total_tokens_status": token_metric.get("status"),
        "cost": cost_value,
        "cost_status": cost_status,
        "repair_cost": repair_value,
        "repair_cost_status": repair_status,
        "retry_cost": retry_value,
        "retry_cost_status": retry_status,
        "fallback_cost": fallback_value,
        "fallback_cost_status": fallback_status,
        "caf": _number((context.get("caf") or {}).get("value"))
        if isinstance(context.get("caf"), dict)
        else None,
        "acceptance_status": acceptance.get("status"),
    }


def _sum_mv(
    docs: Sequence[Mapping[str, Any]],
    extractor: Callable[[Mapping[str, Any]], Mapping[str, Any] | None],
) -> dict[str, Any]:
    metric = _sum_metric(
        docs,
        extractor,
        allowed_statuses=COMPLETE_COST_STATUSES | COMPLETE_TOKEN_STATUSES,
        incomplete_reason="metric_incomplete",
    )
    return _mv(metric["value"], metric["status"], metric["reason"])


def _by_model(
    docs: Sequence[Mapping[str, Any]],
    *,
    first_flags: Mapping[str, bool],
    acceptances: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    groups: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for doc in docs:
        groups[_model_key(doc)].append(doc)
    result: dict[str, Any] = {}
    for key in sorted(groups):
        group = groups[key]
        successful = [doc for doc in group if bool((doc.get("outcome") or {}).get("success"))]
        failed = len(group) - len(successful)
        cost = _sum_costs(group, "cost", label="cost")
        repair = _sum_costs(group, "repair_cost", label="repair_cost")
        retry = _sum_costs(group, "retry_cost", label="retry_cost")
        fallback = _sum_costs(group, "fallback_cost", label="fallback_cost")
        input_sum = _sum_mv(group, lambda doc: _token_metric(doc, "input_tokens"))
        output_sum = _sum_mv(group, lambda doc: _token_metric(doc, "output_tokens"))
        total_sum = _sum_mv(group, lambda doc: _token_metric(doc, "total_tokens"))
        wall_sum = _sum_mv(group, _wall_metric)
        unique_sum = _sum_mv(
            group,
            lambda doc: _as_dict(doc.get("context")).get("unique_introduced_tokens"),
        )
        if (
            input_sum["status"] in COMPLETE_TOKEN_STATUSES
            and unique_sum["status"] in COMPLETE_TOKEN_STATUSES
            and input_sum["value"] is not None
            and unique_sum["value"] is not None
            and unique_sum["value"] > 0
        ):
            caf = _mv(float(input_sum["value"]) / float(unique_sum["value"]), "estimated", None)
        else:
            caf = _mv(None, "unavailable", "unique_context_unavailable")

        stages: dict[str, dict[str, Any]] = {}
        stage_names = sorted(
            {
                str(stage)
                for doc in group
                for stage in (
                    (doc.get("stages") or {}).keys() if isinstance(doc.get("stages"), dict) else []
                )
            }
        )
        for stage in stage_names:
            stage_docs = [
                doc
                for doc in group
                if isinstance(doc.get("stages"), dict) and stage in doc["stages"]
            ]
            stage_bundles = [
                doc["stages"][stage] for doc in stage_docs if isinstance(doc["stages"][stage], dict)
            ]
            stage_input = _sum_mv(
                stage_bundles,
                lambda bundle: (
                    (bundle.get("usage") or {}).get("input_tokens")
                    if isinstance(bundle.get("usage"), dict)
                    else None
                ),
            )
            stage_output = _sum_mv(
                stage_bundles,
                lambda bundle: (
                    (bundle.get("usage") or {}).get("output_tokens")
                    if isinstance(bundle.get("usage"), dict)
                    else None
                ),
            )
            stage_total = _sum_mv(
                stage_bundles,
                lambda bundle: (
                    (bundle.get("usage") or {}).get("total_tokens")
                    if isinstance(bundle.get("usage"), dict)
                    else None
                ),
            )
            stage_wall = _sum_mv(
                stage_bundles,
                lambda bundle: bundle.get("wall_clock") if isinstance(bundle, dict) else None,
            )
            stage_cost = _sum_mv(
                stage_bundles,
                lambda bundle: (
                    (bundle.get("cost") or {}).get("accounted")
                    if isinstance(bundle.get("cost"), dict)
                    else None
                ),
            )
            stages[stage] = {
                "logical_calls": sum(
                    int(bundle.get("logical_calls") or 0) for bundle in stage_bundles
                ),
                "api_requests": sum(
                    int(bundle.get("api_requests") or 0) for bundle in stage_bundles
                ),
                "input_tokens": stage_input,
                "output_tokens": stage_output,
                "total_tokens": stage_total,
                "wall_clock_s": stage_wall,
                "cost": stage_cost,
            }
        success_count = len(successful)
        physical_verified = all(_physical_status(doc) == "verified" for doc in group)
        total_complete = (
            total_sum["status"] in KPI_TOKEN_STATUSES and total_sum["value"] is not None
        )
        wall_complete = wall_sum["status"] == "measured" and wall_sum["value"] is not None
        if success_count == 0:
            cost_per_success = _mv(None, "unavailable", "zero_denominator")
            tokens_per_success = _mv(None, "unavailable", "zero_denominator")
            time_per_success = _mv(None, "unavailable", "zero_denominator")
        else:
            cost_per_success = (
                _mv(None, "unavailable", "cost_incomplete")
                if not cost["complete"]
                else _mv(float(cost["value"]) / success_count, "estimated", None)
            )
            if not physical_verified:
                tokens_per_success = _mv(None, "unavailable", "physical_coverage_unverified")
            elif total_complete:
                tokens_per_success = _mv(
                    float(total_sum["value"]) / success_count,
                    str(total_sum["status"]),
                    None,
                )
            else:
                tokens_per_success = _mv(None, "unavailable", "tokens_incomplete")
            time_per_success = (
                _mv(float(wall_sum["value"]) / success_count, "measured", None)
                if wall_complete
                else _mv(None, "unavailable", "time_incomplete")
            )

        def sub_ratio(subcost: Mapping[str, Any], cost: Mapping[str, Any] = cost) -> dict[str, Any]:
            if not cost["complete"] or not subcost["complete"]:
                return _mv(None, "unavailable", subcost["reason"] or "cost_incomplete")
            if cost["value"] is None or cost["value"] <= 0:
                return _mv(None, "unavailable", "zero_denominator")
            return _mv(float(subcost["value"]) / float(cost["value"]), "estimated", None)

        result[key] = {
            "attempts": len(group),
            "successful_attempts": len(successful),
            "failed_attempts": failed,
            "physical_request_count_status": ("verified" if physical_verified else "unverified"),
            "legacy_proxy_requests": sum(
                int(_as_dict(doc.get("measurement")).get("legacy_proxy_requests") or 0)
                for doc in group
            ),
            "first_attempts": sum(
                1 for doc in group if first_flags.get(str(doc.get("run_id")), False)
            ),
            "input_tokens": input_sum,
            "output_tokens": output_sum,
            "total_tokens": total_sum,
            "wall_clock_s": wall_sum,
            "cost": _mv(cost["value"], cost["status"], cost["reason"]),
            "cost_complete": cost["complete"],
            "cost_per_successful_service": cost_per_success,
            "tokens_per_successful_service": tokens_per_success,
            "time_per_successful_service": time_per_success,
            "repair_cost": _mv(repair["value"], repair["status"], repair["reason"]),
            "retry_cost": _mv(retry["value"], retry["status"], retry["reason"]),
            "fallback_cost": _mv(fallback["value"], fallback["status"], fallback["reason"]),
            "repair_cost_ratio": sub_ratio(repair),
            "retry_overhead_ratio": sub_ratio(retry),
            "fallback_cost_ratio": sub_ratio(fallback),
            "context_caf": caf,
            "unique_introduced_tokens": unique_sum,
            "stages": stages,
            "statuses": dict(
                sorted(Counter(str(doc.get("status") or "unknown") for doc in group).items())
            ),
            "accepted_services": sum(
                1
                for doc in group
                if (acceptances.get(str(doc.get("run_id")), {}).get("status") == "accepted")
            ),
        }
    return result


def aggregate_cohort(
    run_documents: Sequence[Mapping[str, Any]],
    *,
    acceptance: Mapping[str, Mapping[str, Any]] | None = None,
    quality_threshold: float | None = None,
    model_attribution: Mapping[str, Mapping[str, Any]] | None = None,
    cohort_key: Callable[[Mapping[str, Any]], Hashable] | None = None,
) -> dict[str, Any]:
    """Computes cohort KPIs with explicit unavailable/zero-denominator semantics."""
    if not run_documents:
        raise ValueError("at least one run document is required for cohort aggregation")
    run_ids = [str(doc.get("run_id") or "") for doc in run_documents]
    duplicates = sorted({run_id for run_id in run_ids if run_ids.count(run_id) > 1})
    if duplicates:
        raise ValueError(f"duplicate run_id in cohort: {', '.join(duplicates)}")
    docs = [_apply_attribution(doc, model_attribution) for doc in run_documents]
    docs.sort(key=lambda doc: (str(doc.get("created_at") or ""), str(doc.get("run_id") or "")))
    acceptances = {str(doc.get("run_id") or ""): _acceptance_for(doc, acceptance) for doc in docs}
    first_flags = _first_attempt_flags(docs, cohort_key)

    total_attempts = len(docs)
    successful_docs = [doc for doc in docs if bool((doc.get("outcome") or {}).get("success"))]
    failed_docs = [doc for doc in docs if doc not in successful_docs]
    total_successful = len(successful_docs)
    first_docs = [doc for doc in docs if first_flags.get(str(doc.get("run_id"))) is True]
    first_successful = sum(
        1 for doc in first_docs if bool((doc.get("outcome") or {}).get("success"))
    )
    accepted_docs = [
        doc for doc in docs if acceptances[str(doc.get("run_id") or "")].get("status") == "accepted"
    ]
    rejected_docs = [
        doc for doc in docs if acceptances[str(doc.get("run_id") or "")].get("status") == "rejected"
    ]
    acceptance_available = len(accepted_docs) + len(rejected_docs) > 0
    quality_scores = [
        _number(acceptances[str(doc.get("run_id") or "")].get("quality_score")) for doc in docs
    ]
    quality_evidence_available = any(score is not None for score in quality_scores)
    if quality_threshold is None:
        quality_docs: list[Mapping[str, Any]] = []
    else:
        quality_docs = [
            doc
            for doc, score in zip(docs, quality_scores, strict=True)
            if score is not None and score >= float(quality_threshold)
        ]

    total_cost = _sum_costs(docs, "cost", label="cost")
    repair_cost = _sum_costs(docs, "repair_cost", label="repair_cost")
    retry_cost = _sum_costs(docs, "retry_cost", label="retry_cost")
    fallback_cost = _sum_costs(docs, "fallback_cost", label="fallback_cost")
    failed_cost = _sum_costs(failed_docs, "cost", label="failure_cost")
    physical_verified = all(_physical_status(doc) == "verified" for doc in docs)
    tokens = _sum_metric(
        docs,
        lambda doc: _token_metric(doc, "total_tokens"),
        allowed_statuses=KPI_TOKEN_STATUSES,
        incomplete_reason="tokens_incomplete",
    )
    wall = _sum_metric(
        docs,
        _wall_metric,
        allowed_statuses=frozenset({"measured"}),
        incomplete_reason="time_incomplete",
    )
    pricing_versions = sorted(
        {
            str(version)
            for doc in docs
            for version in (_as_dict(doc.get("cost")).get("pricing_versions") or [])
        }
    )
    cost_complete = bool(total_cost["complete"])
    cost_value = total_cost["value"]

    # Cost per attempt
    if total_attempts == 0:
        cpa = _ratio_kpis(
            None,
            "zero_denominator",
            numerator=cost_value,
            denominator=0,
            pricing_versions=pricing_versions,
            coverage=total_cost["coverage"],
        )
    elif not cost_complete:
        cpa = _ratio_kpis(
            None,
            "cost_incomplete",
            numerator=cost_value,
            denominator=total_attempts,
            pricing_versions=pricing_versions,
            coverage=total_cost["coverage"],
        )
    else:
        cpa = _ratio_kpis(
            float(cost_value) / total_attempts,
            None,
            numerator=cost_value,
            denominator=total_attempts,
            pricing_versions=pricing_versions,
            coverage=total_cost["coverage"],
        )

    # Cost per successful service
    if total_successful == 0:
        cost_success = _ratio_kpis(
            None,
            "zero_denominator",
            numerator=cost_value,
            denominator=0,
            pricing_versions=pricing_versions,
            coverage=total_cost["coverage"],
        )
    elif not cost_complete:
        cost_success = _ratio_kpis(
            None,
            "cost_incomplete",
            numerator=cost_value,
            denominator=total_successful,
            pricing_versions=pricing_versions,
            coverage=total_cost["coverage"],
        )
    else:
        cost_success = _ratio_kpis(
            float(cost_value) / total_successful,
            None,
            numerator=cost_value,
            denominator=total_successful,
            pricing_versions=pricing_versions,
            coverage=total_cost["coverage"],
        )

    # Cost per accepted service
    if not acceptance_available:
        cost_accepted = _ratio_kpis(
            None,
            "independent_acceptance_unavailable",
            numerator=cost_value,
            denominator=len(accepted_docs),
            pricing_versions=pricing_versions,
            coverage=total_cost["coverage"],
        )
    elif not accepted_docs:
        cost_accepted = _ratio_kpis(
            None,
            "zero_denominator",
            numerator=cost_value,
            denominator=0,
            pricing_versions=pricing_versions,
            coverage=total_cost["coverage"],
        )
    elif not cost_complete:
        cost_accepted = _ratio_kpis(
            None,
            "cost_incomplete",
            numerator=cost_value,
            denominator=len(accepted_docs),
            pricing_versions=pricing_versions,
            coverage=total_cost["coverage"],
        )
    else:
        cost_accepted = _ratio_kpis(
            float(cost_value) / len(accepted_docs),
            None,
            numerator=cost_value,
            denominator=len(accepted_docs),
            pricing_versions=pricing_versions,
            coverage=total_cost["coverage"],
        )

    # Cost per quality level
    if quality_threshold is None:
        cost_quality = _ratio_kpis(
            None,
            "quality_threshold_unavailable",
            numerator=cost_value,
            denominator=None,
            pricing_versions=pricing_versions,
            coverage=total_cost["coverage"],
        )
    elif not quality_evidence_available:
        cost_quality = _ratio_kpis(
            None,
            "quality_evidence_unavailable",
            numerator=cost_value,
            denominator=None,
            pricing_versions=pricing_versions,
            coverage=total_cost["coverage"],
        )
    elif not quality_docs:
        cost_quality = _ratio_kpis(
            None,
            "zero_denominator",
            numerator=cost_value,
            denominator=0,
            pricing_versions=pricing_versions,
            coverage=total_cost["coverage"],
        )
    elif not cost_complete:
        cost_quality = _ratio_kpis(
            None,
            "cost_incomplete",
            numerator=cost_value,
            denominator=len(quality_docs),
            pricing_versions=pricing_versions,
            coverage=total_cost["coverage"],
        )
    else:
        cost_quality = _ratio_kpis(
            float(cost_value) / len(quality_docs),
            None,
            numerator=cost_value,
            denominator=len(quality_docs),
            pricing_versions=pricing_versions,
            coverage=total_cost["coverage"],
        )

    first_rate = (
        _kpi(
            first_successful / len(first_docs),
            "measured",
            None,
            numerator=first_successful,
            denominator=len(first_docs),
        )
        if first_docs
        else _kpi(None, "unavailable", "zero_denominator", numerator=0, denominator=0)
    )
    overall_rate = (
        _kpi(
            total_successful / total_attempts,
            "measured",
            None,
            numerator=total_successful,
            denominator=total_attempts,
        )
        if total_attempts
        else _kpi(None, "unavailable", "zero_denominator", numerator=0, denominator=0)
    )

    def cost_ratio(
        subcost: Mapping[str, Any],
        *,
        missing_reason: str,
    ) -> dict[str, Any]:
        if not subcost["complete"]:
            return _ratio_kpis(
                None,
                subcost["reason"] or missing_reason,
                numerator=subcost["value"],
                denominator=cost_value,
                pricing_versions=pricing_versions,
                coverage=total_cost["coverage"],
            )
        if not cost_complete:
            return _ratio_kpis(
                None,
                "cost_incomplete",
                numerator=subcost["value"],
                denominator=cost_value,
                pricing_versions=pricing_versions,
                coverage=total_cost["coverage"],
            )
        if cost_value is None or cost_value <= 0:
            return _ratio_kpis(
                None,
                "zero_denominator",
                numerator=subcost["value"],
                denominator=cost_value,
                pricing_versions=pricing_versions,
                coverage=total_cost["coverage"],
            )
        return _ratio_kpis(
            float(subcost["value"]) / float(cost_value),
            None,
            numerator=subcost["value"],
            denominator=cost_value,
            pricing_versions=pricing_versions,
            coverage=total_cost["coverage"],
        )

    repair_ratio = cost_ratio(repair_cost, missing_reason="repair_cost_incomplete")
    retry_ratio = cost_ratio(retry_cost, missing_reason="retry_cost_incomplete")
    failure_waste = cost_ratio(failed_cost, missing_reason="failure_cost_incomplete")

    if total_successful == 0:
        tokens_success = _ratio_kpis(
            None,
            "zero_denominator",
            numerator=tokens["value"],
            denominator=0,
            pricing_versions=pricing_versions,
        )
    elif not physical_verified:
        tokens_success = _ratio_kpis(
            None,
            "physical_coverage_unverified",
            numerator=tokens["value"],
            denominator=total_successful,
            pricing_versions=pricing_versions,
        )
    elif not tokens["complete"]:
        tokens_success = _ratio_kpis(
            None,
            tokens["reason"],
            numerator=tokens["value"],
            denominator=total_successful,
            pricing_versions=pricing_versions,
        )
    else:
        tokens_success = _ratio_kpis(
            float(tokens["value"]) / total_successful,
            None,
            numerator=tokens["value"],
            denominator=total_successful,
            pricing_versions=pricing_versions,
        )

    if total_successful == 0:
        time_success = _ratio_kpis(
            None,
            "zero_denominator",
            numerator=wall["value"],
            denominator=0,
            pricing_versions=pricing_versions,
        )
    elif not wall["complete"]:
        time_success = _ratio_kpis(
            None,
            wall["reason"],
            numerator=wall["value"],
            denominator=total_successful,
            pricing_versions=pricing_versions,
        )
    else:
        time_success = _ratio_kpis(
            float(wall["value"]) / total_successful,
            None,
            numerator=wall["value"],
            denominator=total_successful,
            pricing_versions=pricing_versions,
        )

    kpis = {
        "cost_per_attempt": cpa,
        "cost_per_successful_service": cost_success,
        "cost_per_accepted_service": cost_accepted,
        "cost_per_quality_level": cost_quality,
        "first_pass_success_rate": first_rate,
        "overall_attempt_success_rate": overall_rate,
        "repair_cost_ratio": repair_ratio,
        "failure_waste_ratio": failure_waste,
        "retry_overhead_ratio": retry_ratio,
        "tokens_per_successful_service": tokens_success,
        "time_per_successful_service": time_success,
    }

    runs = [
        _run_summary(
            doc,
            first_attempt=first_flags.get(str(doc.get("run_id")), False),
            acceptance=acceptances[str(doc.get("run_id") or "")],
        )
        for doc in docs
    ]
    by_model = _by_model(docs, first_flags=first_flags, acceptances=acceptances)
    statuses = dict(sorted(Counter(str(doc.get("status") or "unknown") for doc in docs).items()))
    pricing_sources = sorted(
        {
            str(source)
            for doc in docs
            for source in (_as_dict(doc.get("cost")).get("pricing_sources") or [])
        }
    )
    return {
        "schema_version": "1",
        "cohort": {
            "total_attempts": total_attempts,
            "successful_attempts": total_successful,
            "failed_attempts": len(failed_docs),
            "first_attempts": len(first_docs),
            "successful_first_attempts": first_successful,
            "accepted_services": len(accepted_docs),
            "rejected_services": len(rejected_docs),
            "acceptance_records_available": acceptance_available,
            "physical_request_count_status": ("verified" if physical_verified else "unverified"),
            "quality_threshold": quality_threshold,
            "quality_services": len(quality_docs) if quality_threshold is not None else None,
            "statuses": statuses,
            "pricing_versions": pricing_versions,
            "pricing_sources": pricing_sources,
            "total_cost": {
                "status": total_cost["status"],
                "value": total_cost["value"],
                "complete": total_cost["complete"],
                "reason": total_cost["reason"],
                "coverage": total_cost["coverage"],
            },
            "fallback_cost": _mv(
                fallback_cost["value"], fallback_cost["status"], fallback_cost["reason"]
            ),
        },
        "kpis": kpis,
        "runs": runs,
        "by_model": by_model,
    }


def aggregate_run_dirs(
    run_dirs: Sequence[str | Path],
    *,
    pricing: PricingCatalog | None = None,
    acceptance: Mapping[str, Mapping[str, Any]] | None = None,
    quality_threshold: float | None = None,
    model_attribution: Mapping[str, Mapping[str, Any]] | None = None,
    cohort_key: Callable[[Mapping[str, Any]], Hashable] | None = None,
) -> dict[str, Any]:
    """Builds current per-run economics from stores (with optional repricing) then aggregates."""
    documents: list[dict[str, Any]] = []
    for item in run_dirs:
        run_dir = Path(item)
        db_path = run_dir / "state.sqlite3"
        if not db_path.is_file():
            raise ValueError(f"missing state.sqlite3 for run directory: {run_dir.name}")
        run_id = run_dir.name
        store = RunStore(db_path)
        try:
            overrides = (
                model_attribution.get(run_id) if isinstance(model_attribution, dict) else None
            )
            document = build_run_economics(
                store,
                run_id,
                pricing=pricing,
                acceptance=acceptance,
                legacy_overrides=overrides,
            )
            documents.append(document)
        finally:
            store.close()
    return aggregate_cohort(
        documents,
        acceptance=acceptance,
        quality_threshold=quality_threshold,
        model_attribution=model_attribution,
        cohort_key=cohort_key,
    )


def render_cohort_markdown(document: Mapping[str, Any]) -> str:
    """Renders a deterministic cohort KPI and model-comparison report."""
    cohort = _as_dict(document.get("cohort"))
    versions = ", ".join(f"`{v}`" for v in cohort.get("pricing_versions") or []) or "unavailable"
    lines = [
        "# Economic cohort report",
        "",
        f"- Attempts: `{cohort.get('total_attempts', 0)}`",
        f"- Successful attempts: `{cohort.get('successful_attempts', 0)}`",
        f"- Failed attempts: `{cohort.get('failed_attempts', 0)}`",
        f"- First attempts: `{cohort.get('first_attempts', 0)}`",
        f"- Accepted services: `{cohort.get('accepted_services', 0)}`",
        f"- Pricing versions: {versions}",
        "",
        "## KPIs",
        "",
        "| Metric | Value | Status | Reason |",
        "| --- | ---: | --- | --- |",
    ]
    kpis = _as_dict(document.get("kpis"))
    for key, label in KPI_NAMES:
        metric = _as_dict(kpis.get(key))
        value = metric.get("value")
        rendered = "unavailable" if value is None else f"{float(value):.6g}"
        lines.append(
            f"| {label} | {rendered} | {metric.get('status', 'unavailable')} | "
            f"{metric.get('reason') or ''} |"
        )
    lines.extend(["", "## Models", ""])
    by_model = _as_dict(document.get("by_model"))
    if by_model:
        lines.extend(
            [
                "| Model | Attempts | Success | Failed | First | Input tokens "
                "| Output tokens | Wall s | Cost | Cost status | Repair cost "
                "| Retry cost | Fallback cost |",
                "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: "
                "| --- | ---: | ---: | ---: |",
            ]
        )
        for model, summary in by_model.items():
            if not isinstance(summary, dict):
                continue

            def val(item: Any) -> str:
                if isinstance(item, dict) and item.get("value") is not None:
                    status = str(item.get("status") or "")
                    rendered = f"{float(item['value']):.6g}"
                    if status not in {"measured", "estimated", "zero_marginal", "fixture"}:
                        return f"{rendered} [{status}]"
                    return rendered
                return "unavailable"

            cost_block = summary.get("cost")
            cost_status = (
                cost_block.get("status", "unavailable")
                if isinstance(cost_block, dict)
                else "unavailable"
            )
            lines.append(
                f"| {model} | {summary.get('attempts', 0)} | "
                f"{summary.get('successful_attempts', 0)} | "
                f"{summary.get('failed_attempts', 0)} | "
                f"{summary.get('first_attempts', 0)} | "
                f"{val(summary.get('input_tokens'))} | {val(summary.get('output_tokens'))} | "
                f"{val(summary.get('wall_clock_s'))} | {val(cost_block)} | "
                f"{cost_status} | "
                f"{val(summary.get('repair_cost'))} | {val(summary.get('retry_cost'))} | "
                f"{val(summary.get('fallback_cost'))} |"
            )
    else:
        lines.append("No model records.")
    if by_model:
        lines.extend(
            [
                "",
                "## Model economics",
                "",
                "| Model | CAF | Unique context | Tokens/success | Time/success s "
                "| Cost/success | Repair ratio | Retry ratio | Fallback ratio |",
                "| --- | --- | ---: | ---: | ---: | --- | --- | --- | --- |",
            ]
        )

        def metric_text(item: Any) -> str:
            if not isinstance(item, dict) or item.get("value") is None:
                return "unavailable"
            status = str(item.get("status") or "")
            rendered = f"{float(item['value']):.6g}"
            if status not in {"measured", "estimated", "zero_marginal", "fixture"}:
                return f"{rendered} [{status}]"
            return rendered

        for model, summary in by_model.items():
            if not isinstance(summary, dict):
                continue
            lines.append(
                f"| {model} | {metric_text(summary.get('context_caf'))} | "
                f"{metric_text(summary.get('unique_introduced_tokens'))} | "
                f"{metric_text(summary.get('tokens_per_successful_service'))} | "
                f"{metric_text(summary.get('time_per_successful_service'))} | "
                f"{metric_text(summary.get('cost_per_successful_service'))} | "
                f"{metric_text(summary.get('repair_cost_ratio'))} | "
                f"{metric_text(summary.get('retry_overhead_ratio'))} | "
                f"{metric_text(summary.get('fallback_cost_ratio'))} |"
            )
        lines.extend(
            [
                "",
                "## Model stage consumption",
                "",
                "| Model | Stage | Calls | API req | Input tokens | Output tokens "
                "| Total tokens | Wall s | Cost |",
                "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |",
            ]
        )
        for model, summary in by_model.items():
            if not isinstance(summary, dict):
                continue
            stages = _as_dict(summary.get("stages"))
            for stage, bundle in stages.items():
                if not isinstance(bundle, dict):
                    continue
                lines.append(
                    f"| {model} | {stage} | {bundle.get('logical_calls', 0)} | "
                    f"{bundle.get('api_requests', 0)} | "
                    f"{metric_text(bundle.get('input_tokens'))} | "
                    f"{metric_text(bundle.get('output_tokens'))} | "
                    f"{metric_text(bundle.get('total_tokens'))} | "
                    f"{metric_text(bundle.get('wall_clock_s'))} | "
                    f"{metric_text(bundle.get('cost'))} |"
                )
    lines.extend(["", "## Runs", ""])
    runs = document.get("runs") if isinstance(document.get("runs"), list) else []
    if runs:
        lines.extend(
            [
                "| Run | Created | Model | Status | Success | Failure | Repairs | Schema retries "
                "| Manual | First | Input | Output | Tokens | Wall s | Cost | Cost status "
                "| Acceptance |",
                "| --- | --- | --- | --- | --- | --- | ---: | ---: | ---: | --- | ---: | ---: "
                "| ---: | ---: | ---: | --- | --- |",
            ]
        )

        def run_value(run: Mapping[str, Any], key: str) -> str:
            raw = run.get(key)
            return "unavailable" if raw is None else str(raw)

        for run in runs:
            if not isinstance(run, dict):
                continue
            model_ids = ", ".join(str(item) for item in run.get("model_ids") or []) or "unknown"
            lines.append(
                f"| {run.get('run_id')} | {run.get('created_at') or ''} | {model_ids} | "
                f"{run.get('status')} | {run.get('success')} | "
                f"{run.get('failure_classification') or ''} | "
                f"{run.get('repair_attempts', 0)} | {run.get('schema_retries', 0)} | "
                f"{run.get('manual_interventions', 0)} | {run.get('first_attempt')} | "
                f"{run_value(run, 'input_tokens')} | "
                f"{run_value(run, 'output_tokens')} | "
                f"{run_value(run, 'total_tokens')} | "
                f"{run_value(run, 'wall_clock_s')} | "
                f"{run_value(run, 'cost')} | "
                f"{run.get('cost_status')} | {run.get('acceptance_status')} |"
            )
    else:
        lines.append("No run records.")
    return "\n".join(lines).rstrip() + "\n"


__all__ = [
    "KPI_NAMES",
    "aggregate_cohort",
    "aggregate_run_dirs",
    "load_model_attribution",
    "render_cohort_markdown",
]
