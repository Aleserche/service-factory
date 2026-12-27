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
from factory_harness.state.store import RunStore

COMPLETE_COST_STATUSES = frozenset({"measured", "estimated", "zero_marginal"})
COMPLETE_TOKEN_STATUSES = frozenset({"measured", "estimated", "fixture"})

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


def _apply_attribution(
    document: Mapping[str, Any],
    attribution: Mapping[str, Mapping[str, Any]] | None,
) -> dict[str, Any]:
    doc = deepcopy(dict(document))
    run_id = doc.get("run_id")
    if attribution and isinstance(run_id, str) and run_id in attribution:
        record = attribution[run_id]
        existing_model = doc.get("model") if isinstance(doc.get("model"), Mapping) else {}
        providers = existing_model.get("providers") or []
        if record.get("provider"):
            providers = [record["provider"]]
        doc["model"] = {
            "ids": [record["model_id"]],
            "providers": list(providers),
            "attribution_source": record.get("source") or "documented",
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
    if isinstance(raw, Mapping) and raw.get("status") in {"accepted", "rejected"}:
        return {
            "status": raw.get("status"),
            "reason": None,
            "quality_score": _number(raw.get("quality_score")),
            "quality_threshold": _number(raw.get("quality_threshold")),
            "meets_quality_threshold": raw.get("meets_quality_threshold"),
        }
    return {"status": "unavailable", "reason": "independent_acceptance_unavailable"}


def _cost_accounted(doc: Mapping[str, Any], key: str = "cost") -> tuple[str, float | None]:
    totals = doc.get("totals") if isinstance(doc.get("totals"), Mapping) else {}
    if key == "cost":
        bundle = totals.get("cost") if isinstance(totals.get("cost"), Mapping) else {}
    else:
        bundle = totals.get(key) if isinstance(totals.get(key), Mapping) else {}
    accounted = bundle.get("accounted") if isinstance(bundle.get("accounted"), Mapping) else {}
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
    totals = doc.get("totals") if isinstance(doc.get("totals"), Mapping) else {}
    usage = totals.get("usage") if isinstance(totals.get("usage"), Mapping) else {}
    raw = usage.get(key)
    return raw if isinstance(raw, Mapping) else {}


def _wall_metric(doc: Mapping[str, Any]) -> Mapping[str, Any]:
    raw = doc.get("wall_clock")
    return raw if isinstance(raw, Mapping) else {}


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
    model = doc.get("model") if isinstance(doc.get("model"), Mapping) else {}
    ids = model.get("ids") if isinstance(model.get("ids"), list) else []
    cleaned = sorted(str(item) for item in ids if item)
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
    totals = doc.get("totals") if isinstance(doc.get("totals"), Mapping) else {}
    outcome = doc.get("outcome") if isinstance(doc.get("outcome"), Mapping) else {}
    cost_status, cost_value = _cost_accounted(doc, "cost")
    repair_status, repair_value = _cost_accounted(doc, "repair_cost")
    retry_status, retry_value = _cost_accounted(doc, "retry_cost")
    fallback_status, fallback_value = _cost_accounted(doc, "fallback_cost")
    model = doc.get("model") if isinstance(doc.get("model"), Mapping) else {}
    context = doc.get("context") if isinstance(doc.get("context"), Mapping) else {}
    token_metric = _token_metric(doc, "total_tokens")
    return {
        "run_id": doc.get("run_id"),
        "created_at": doc.get("created_at"),
        "service_name": doc.get("service_name"),
        "spec_digest": doc.get("spec_digest"),
        "factory_version": doc.get("factory_version"),
        "model_ids": list(model.get("ids") or []),
        "model_attribution_source": model.get("attribution_source"),
        "status": doc.get("status"),
        "success": bool(outcome.get("success")),
        "failure_stage": outcome.get("failure_stage"),
        "failure_classification": outcome.get("failure_classification"),
        "first_attempt": first_attempt,
        "logical_calls": int(totals.get("logical_calls") or 0),
        "api_requests": int(totals.get("api_requests") or 0),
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
        if isinstance(context.get("caf"), Mapping)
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
            lambda doc: (
                (doc.get("context") or {}).get("unique_introduced_tokens")
                if isinstance(doc.get("context"), Mapping)
                else None
            ),
        )
        if (
            input_sum["value"] is not None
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
                    (doc.get("stages") or {}).keys()
                    if isinstance(doc.get("stages"), Mapping)
                    else []
                )
            }
        )
        for stage in stage_names:
            stage_docs = [
                doc
                for doc in group
                if isinstance(doc.get("stages"), Mapping) and stage in doc["stages"]
            ]
            stage_bundles = [
                doc["stages"][stage]
                for doc in stage_docs
                if isinstance(doc["stages"][stage], Mapping)
            ]
            stage_input = _sum_mv(
                stage_bundles,
                lambda bundle: (
                    (bundle.get("usage") or {}).get("input_tokens")
                    if isinstance(bundle.get("usage"), Mapping)
                    else None
                ),
            )
            stage_output = _sum_mv(
                stage_bundles,
                lambda bundle: (
                    (bundle.get("usage") or {}).get("output_tokens")
                    if isinstance(bundle.get("usage"), Mapping)
                    else None
                ),
            )
            stage_total = _sum_mv(
                stage_bundles,
                lambda bundle: (
                    (bundle.get("usage") or {}).get("total_tokens")
                    if isinstance(bundle.get("usage"), Mapping)
                    else None
                ),
            )
            stage_wall = _sum_mv(
                stage_bundles,
                lambda bundle: bundle.get("wall_clock") if isinstance(bundle, Mapping) else None,
            )
            stage_cost = _sum_mv(
                stage_bundles,
                lambda bundle: (
                    (bundle.get("cost") or {}).get("accounted")
                    if isinstance(bundle.get("cost"), Mapping)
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
        if success_count == 0:
            cost_per_success = _mv(None, "unavailable", "zero_denominator")
            tokens_per_success = _mv(None, "unavailable", "zero_denominator")
            time_per_success = _mv(None, "unavailable", "zero_denominator")
        elif not cost["complete"]:
            cost_per_success = _mv(None, "unavailable", "cost_incomplete")
            tokens_per_success = (
                _mv(float(total_sum["value"]) / success_count, "estimated", None)
                if total_sum["value"] is not None
                else _mv(None, "unavailable", "tokens_incomplete")
            )
            time_per_success = (
                _mv(float(wall_sum["value"]) / success_count, "estimated", None)
                if wall_sum["value"] is not None
                else _mv(None, "unavailable", "time_incomplete")
            )
        else:
            cost_per_success = _mv(float(cost["value"]) / success_count, "estimated", None)
            tokens_per_success = (
                _mv(float(total_sum["value"]) / success_count, "estimated", None)
                if total_sum["value"] is not None
                else _mv(None, "unavailable", "tokens_incomplete")
            )
            time_per_success = (
                _mv(float(wall_sum["value"]) / success_count, "estimated", None)
                if wall_sum["value"] is not None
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
    tokens = _sum_metric(
        docs,
        lambda doc: _token_metric(doc, "total_tokens"),
        allowed_statuses=COMPLETE_TOKEN_STATUSES,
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
            for version in (
                ((doc.get("cost") or {}).get("pricing_versions") or [])
                if isinstance(doc.get("cost"), Mapping)
                else []
            )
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
        )
    elif not cost_complete:
        cpa = _ratio_kpis(
            None,
            "cost_incomplete",
            numerator=cost_value,
            denominator=total_attempts,
            pricing_versions=pricing_versions,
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
        )
    elif not cost_complete:
        cost_success = _ratio_kpis(
            None,
            "cost_incomplete",
            numerator=cost_value,
            denominator=total_successful,
            pricing_versions=pricing_versions,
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
        )
    elif not accepted_docs:
        cost_accepted = _ratio_kpis(
            None,
            "zero_denominator",
            numerator=cost_value,
            denominator=0,
            pricing_versions=pricing_versions,
        )
    elif not cost_complete:
        cost_accepted = _ratio_kpis(
            None,
            "cost_incomplete",
            numerator=cost_value,
            denominator=len(accepted_docs),
            pricing_versions=pricing_versions,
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
        )
    elif not quality_evidence_available:
        cost_quality = _ratio_kpis(
            None,
            "quality_evidence_unavailable",
            numerator=cost_value,
            denominator=None,
            pricing_versions=pricing_versions,
        )
    elif not quality_docs:
        cost_quality = _ratio_kpis(
            None,
            "zero_denominator",
            numerator=cost_value,
            denominator=0,
            pricing_versions=pricing_versions,
        )
    elif not cost_complete:
        cost_quality = _ratio_kpis(
            None,
            "cost_incomplete",
            numerator=cost_value,
            denominator=len(quality_docs),
            pricing_versions=pricing_versions,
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
            )
        if not cost_complete:
            return _ratio_kpis(
                None,
                "cost_incomplete",
                numerator=subcost["value"],
                denominator=cost_value,
                pricing_versions=pricing_versions,
            )
        if cost_value is None or cost_value <= 0:
            return _ratio_kpis(
                None,
                "zero_denominator",
                numerator=subcost["value"],
                denominator=cost_value,
                pricing_versions=pricing_versions,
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
            for source in (
                ((doc.get("cost") or {}).get("pricing_sources") or [])
                if isinstance(doc.get("cost"), Mapping)
                else []
            )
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
                model_attribution.get(run_id) if isinstance(model_attribution, Mapping) else None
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
    cohort = document.get("cohort") if isinstance(document.get("cohort"), Mapping) else {}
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
    kpis = document.get("kpis") if isinstance(document.get("kpis"), Mapping) else {}
    for key, label in KPI_NAMES:
        metric = kpis.get(key) if isinstance(kpis.get(key), Mapping) else {}
        value = metric.get("value")
        rendered = "unavailable" if value is None else f"{float(value):.6g}"
        lines.append(
            f"| {label} | {rendered} | {metric.get('status', 'unavailable')} | "
            f"{metric.get('reason') or ''} |"
        )
    lines.extend(["", "## Models", ""])
    by_model = document.get("by_model") if isinstance(document.get("by_model"), Mapping) else {}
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
            if not isinstance(summary, Mapping):
                continue

            def val(item: Any) -> str:
                if isinstance(item, Mapping) and item.get("value") is not None:
                    return f"{float(item['value']):.6g}"
                return "unavailable"

            cost_block = summary.get("cost")
            cost_status = (
                cost_block.get("status", "unavailable")
                if isinstance(cost_block, Mapping)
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
    lines.extend(["", "## Runs", ""])
    runs = document.get("runs") if isinstance(document.get("runs"), list) else []
    if runs:
        lines.extend(
            [
                "| Run | Created | Model | Status | Success | Failure | First | Input "
                "| Output | Tokens | Wall s | Cost | Cost status | Acceptance |",
                "| --- | --- | --- | --- | --- | --- | --- | ---: | ---: | ---: "
                "| ---: | ---: | --- | --- |",
            ]
        )

        def run_value(run: Mapping[str, Any], key: str) -> str:
            raw = run.get(key)
            return "unavailable" if raw is None else str(raw)

        for run in runs:
            if not isinstance(run, Mapping):
                continue
            model_ids = ", ".join(str(item) for item in run.get("model_ids") or []) or "unknown"
            lines.append(
                f"| {run.get('run_id')} | {run.get('created_at') or ''} | {model_ids} | "
                f"{run.get('status')} | {run.get('success')} | "
                f"{run.get('failure_classification') or ''} | {run.get('first_attempt')} | "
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
