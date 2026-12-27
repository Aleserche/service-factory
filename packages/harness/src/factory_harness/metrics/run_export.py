"""Render per-run ``factory_run_*`` Prometheus snapshots and push them to Pushgateway."""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from typing import Any
from urllib.parse import quote, urlsplit

import httpx

PUSHGATEWAY_JOB = "factory-run"
CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"

_RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_GATE_ID_RE = re.compile(r"^G[1-9]$")
_SAFE_TOKEN_RE = re.compile(r"[^a-z0-9_.-]+")

_TOKEN_KINDS = (
    ("input_tokens", "input"),
    ("output_tokens", "output"),
    ("cached_input_tokens", "cached_input"),
    ("cache_write_tokens", "cache_write"),
    ("reasoning_tokens", "reasoning"),
)
_STAGE_TIME_KINDS = (
    ("wall_clock", "wall_clock"),
    ("model_api_duration", "model_api"),
    ("tool_duration", "tool"),
    ("gate_duration", "gate"),
)
_CAF_BASES = (("caf", "caf"), ("caf_proxy", "caf_proxy"))


class RunMetricsPushError(RuntimeError):
    """Raised when a Pushgateway push or delete request fails."""


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _text(value: Any, default: str) -> str:
    return value if isinstance(value, str) and value else default


def _validate_run_id(run_id: Any) -> str:
    if not isinstance(run_id, str) or not _RUN_ID_RE.fullmatch(run_id):
        raise ValueError("invalid run_id")
    return run_id


def _validate_timeout(timeout_s: Any) -> float:
    if isinstance(timeout_s, bool) or not isinstance(timeout_s, (int, float)):
        raise ValueError("invalid timeout_s")
    timeout = float(timeout_s)
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("invalid timeout_s")
    return timeout


def _validate_base_url(base_url: Any) -> str:
    if not isinstance(base_url, str) or not base_url:
        raise ValueError("invalid pushgateway base URL")
    if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in base_url):
        raise ValueError("invalid pushgateway base URL")
    parsed = urlsplit(base_url)
    if parsed.scheme not in {"http", "https"}:
        raise ValueError("invalid pushgateway base URL")
    if not parsed.netloc or not parsed.hostname:
        raise ValueError("invalid pushgateway base URL")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("invalid pushgateway base URL")
    if parsed.query or parsed.fragment:
        raise ValueError("invalid pushgateway base URL")
    try:
        _ = parsed.port
    except ValueError:
        raise ValueError("invalid pushgateway base URL") from None
    path = parsed.path.rstrip("/")
    return f"{parsed.scheme}://{parsed.netloc}{path}"


def _metrics_url(base_url: str, run_id: str) -> str:
    base = _validate_base_url(base_url)
    validated = _validate_run_id(run_id)
    job = quote(PUSHGATEWAY_JOB, safe="")
    run = quote(validated, safe="")
    return f"{base}/metrics/job/{job}/run_id/{run}"


def _sanitize_token(value: Any, default: str = "unknown") -> str:
    if value is None:
        return default
    text = _SAFE_TOKEN_RE.sub("_", str(value).strip().lower()).strip("_")
    if not text:
        return default
    return text[:64]


def _escape_label(value: Any) -> str:
    text = str(value)
    text = text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("\r", " ")
    return "".join(" " if ord(ch) < 0x20 or ord(ch) == 0x7F else ch for ch in text)


def _finite_number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if not math.isfinite(number):
        return None
    return number


def _measurement_value(raw: Any) -> tuple[float, str] | None:
    if not isinstance(raw, Mapping):
        return None
    number = _finite_number(raw.get("value"))
    if number is None:
        return None
    raw_status = raw.get("status")
    if isinstance(raw_status, str) and raw_status.strip().lower() == "unavailable":
        return None
    return number, _sanitize_token(raw_status)


def _model_label(document: Mapping[str, Any]) -> str:
    model = _mapping(document.get("model"))
    ids = model.get("ids")
    values: set[str] = set()
    if isinstance(ids, (list, tuple)):
        for item in ids:
            if isinstance(item, str) and item:
                values.add(item)
    return "+".join(sorted(values)) if values else "unknown"


def _info_labels(
    document: Mapping[str, Any],
    *,
    run_id: str,
    model: str,
    spec: str,
) -> dict[str, str]:
    outcome = _mapping(document.get("outcome"))
    acceptance = _mapping(document.get("acceptance"))
    measurement = _mapping(document.get("measurement"))
    success = outcome.get("success")
    return {
        "run_id": run_id,
        "model": model,
        "spec": spec,
        "mode": _sanitize_token(document.get("mode")),
        "status": _sanitize_token(document.get("status")),
        "success": "true" if success is True else "false",
        "acceptance_status": _sanitize_token(acceptance.get("status")),
        "physical_request_count_status": _sanitize_token(
            measurement.get("physical_request_count_status")
        ),
        "factory_version": _text(document.get("factory_version"), "unknown"),
    }


def _manual_total(raw: Any) -> Any:
    if isinstance(raw, Mapping):
        return raw.get("total")
    return raw


def _add(
    families: dict[str, list[tuple[dict[str, str], float]]],
    name: str,
    labels: Mapping[str, str],
    value: float,
) -> None:
    families.setdefault(name, []).append((dict(labels), value))


def _render_families(families: dict[str, list[tuple[dict[str, str], float]]]) -> str:
    lines: list[str] = []
    for name in sorted(families):
        samples = families[name]
        if not samples:
            continue
        lines.append(f"# TYPE {name} gauge")
        ordered = sorted(samples, key=lambda item: tuple(sorted(item[0].items())))
        for labels, value in ordered:
            rendered_labels = ",".join(
                f'{key}="{_escape_label(label_value)}"'
                for key, label_value in sorted(labels.items())
            )
            lines.append(f"{name}{{{rendered_labels}}} {repr(value)}")
    return "\n".join(lines) + ("\n" if lines else "")


def _add_token_series(
    families: dict[str, list[tuple[dict[str, str], float]]],
    base: Mapping[str, str],
    usage_raw: Any,
    *,
    scope: str,
    stage_label: str,
) -> None:
    usage = _mapping(usage_raw)
    for field, token_kind in _TOKEN_KINDS:
        measured = _measurement_value(usage.get(field))
        if measured is None:
            continue
        value, measurement = measured
        _add(
            families,
            "factory_run_tokens",
            {
                **base,
                "scope": scope,
                "stage": stage_label,
                "token_kind": token_kind,
                "measurement": measurement,
            },
            value,
        )


def _add_request_counts(
    families: dict[str, list[tuple[dict[str, str], float]]],
    base: Mapping[str, str],
    bundle: Mapping[str, Any],
    *,
    scope: str,
    stage_label: str,
) -> None:
    outcomes = _mapping(bundle.get("requests_by_outcome"))
    for outcome_key in sorted(key for key in outcomes if isinstance(key, str)):
        count = _finite_number(outcomes[outcome_key])
        if count is None:
            continue
        _add(
            families,
            "factory_run_api_requests",
            {
                **base,
                "scope": scope,
                "stage": stage_label,
                "outcome": _sanitize_token(outcome_key),
            },
            count,
        )
    calls = _finite_number(bundle.get("logical_calls"))
    if calls is not None:
        _add(
            families,
            "factory_run_logical_calls",
            {**base, "scope": scope, "stage": stage_label},
            calls,
        )


def _accounted_mv(cost_raw: Any) -> Any:
    return _mapping(cost_raw).get("accounted")


def render_run_metrics(document: Mapping[str, Any]) -> str:
    """Renders a per-run economics document as deterministic ``factory_run_*`` gauges."""

    if not isinstance(document, Mapping):
        raise ValueError("document must be a mapping")
    run_id = _validate_run_id(document.get("run_id"))
    model = _model_label(document)
    spec = _text(document.get("service_name"), "unknown")
    base = {"run_id": run_id, "model": model, "spec": spec}
    families: dict[str, list[tuple[dict[str, str], float]]] = {}

    _add(
        families,
        "factory_run_info",
        _info_labels(document, run_id=run_id, model=model, spec=spec),
        1.0,
    )

    wall_clock = _measurement_value(document.get("wall_clock"))
    if wall_clock is not None:
        value, measurement = wall_clock
        _add(
            families,
            "factory_run_wall_clock_seconds",
            {**base, "measurement": measurement},
            value,
        )

    totals = _mapping(document.get("totals"))
    stages = _mapping(document.get("stages"))
    stage_names = sorted(key for key in stages if isinstance(key, str))

    for stage_name in stage_names:
        bundle = _mapping(stages[stage_name])
        stage_label = _sanitize_token(stage_name)
        for field, kind in _STAGE_TIME_KINDS:
            measured = _measurement_value(bundle.get(field))
            if measured is None:
                continue
            value, measurement = measured
            _add(
                families,
                "factory_run_stage_time_seconds",
                {**base, "stage": stage_label, "kind": kind, "measurement": measurement},
                value,
            )

    overlap = _measurement_value(totals.get("parallel_overlap"))
    if overlap is not None:
        value, measurement = overlap
        _add(
            families,
            "factory_run_parallel_overlap_seconds",
            {**base, "measurement": measurement},
            value,
        )

    _add_token_series(
        families,
        base,
        totals.get("usage"),
        scope="run",
        stage_label="all",
    )
    for stage_name in stage_names:
        _add_token_series(
            families,
            base,
            _mapping(stages[stage_name]).get("usage"),
            scope="stage",
            stage_label=_sanitize_token(stage_name),
        )

    _add_request_counts(families, base, totals, scope="run", stage_label="all")
    for stage_name in stage_names:
        _add_request_counts(
            families,
            base,
            _mapping(stages[stage_name]),
            scope="stage",
            stage_label=_sanitize_token(stage_name),
        )

    outcome = _mapping(document.get("outcome"))
    for family_name, raw_count in (
        ("factory_run_repairs", outcome.get("repair_attempts")),
        ("factory_run_schema_retries", outcome.get("schema_retries")),
        (
            "factory_run_manual_interventions",
            _manual_total(outcome.get("manual_interventions")),
        ),
    ):
        count = _finite_number(raw_count)
        if count is not None:
            _add(families, family_name, base, count)

    gates = _mapping(outcome.get("gates"))
    for gate_id in sorted(
        key for key in gates if isinstance(key, str) and _GATE_ID_RE.fullmatch(key)
    ):
        raw_status = gates[gate_id]
        if not isinstance(raw_status, str) or not raw_status.strip():
            continue
        _add(
            families,
            "factory_run_gate_status",
            {**base, "gate": gate_id, "status": _sanitize_token(raw_status)},
            1.0,
        )

    raw_context = document.get("context")
    context = (
        _mapping(raw_context)
        if isinstance(raw_context, Mapping)
        else _mapping(totals.get("context"))
    )
    for field, basis in _CAF_BASES:
        measured = _measurement_value(context.get(field))
        if measured is None:
            continue
        value, measurement = measured
        _add(
            families,
            "factory_run_caf",
            {**base, "measurement": measurement, "basis": basis},
            value,
        )

    raw_cost = document.get("cost")
    run_cost = raw_cost if isinstance(raw_cost, Mapping) else totals.get("cost")
    measured_cost = _measurement_value(_accounted_mv(run_cost))
    if measured_cost is not None:
        value, measurement = measured_cost
        _add(
            families,
            "factory_run_cost_usd",
            {**base, "stage": "all", "measurement": measurement},
            value,
        )
    for stage_name in stage_names:
        measured_cost = _measurement_value(_accounted_mv(_mapping(stages[stage_name]).get("cost")))
        if measured_cost is None:
            continue
        value, measurement = measured_cost
        _add(
            families,
            "factory_run_cost_usd",
            {**base, "stage": _sanitize_token(stage_name), "measurement": measurement},
            value,
        )

    return _render_families(families)


def _send(
    target: httpx.Client,
    *,
    method: str,
    url: str,
    text: str | None,
    timeout: float,
    action: str,
) -> None:
    try:
        if method == "PUT":
            assert text is not None
            response = target.put(
                url,
                content=text.encode("utf-8"),
                headers={"Content-Type": CONTENT_TYPE},
                timeout=timeout,
            )
        else:
            response = target.delete(url, timeout=timeout)
    except httpx.HTTPError as exc:
        raise RunMetricsPushError(f"pushgateway {action} failed: {type(exc).__name__}") from None
    if not 200 <= response.status_code < 300:
        raise RunMetricsPushError(f"pushgateway {action} failed: HTTP {response.status_code}")


def push_run_metrics(
    base_url: str,
    *,
    run_id: str,
    text: str,
    client: httpx.Client | None = None,
    timeout_s: float = 10.0,
) -> None:
    """Pushes rendered run metrics to Pushgateway under the run grouping key."""

    url = _metrics_url(base_url, run_id)
    timeout = _validate_timeout(timeout_s)
    if not isinstance(text, str):
        raise ValueError("metrics text must be a string")
    if client is not None:
        _send(client, method="PUT", url=url, text=text, timeout=timeout, action="push")
        return
    with httpx.Client(trust_env=False, timeout=timeout) as owned:
        _send(owned, method="PUT", url=url, text=text, timeout=timeout, action="push")


def delete_run_metrics(
    base_url: str,
    *,
    run_id: str,
    client: httpx.Client | None = None,
    timeout_s: float = 10.0,
) -> None:
    """Deletes a run's Pushgateway group."""

    url = _metrics_url(base_url, run_id)
    timeout = _validate_timeout(timeout_s)
    if client is not None:
        _send(client, method="DELETE", url=url, text=None, timeout=timeout, action="delete")
        return
    with httpx.Client(trust_env=False, timeout=timeout) as owned:
        _send(owned, method="DELETE", url=url, text=None, timeout=timeout, action="delete")


__all__ = [
    "PUSHGATEWAY_JOB",
    "RunMetricsPushError",
    "delete_run_metrics",
    "push_run_metrics",
    "render_run_metrics",
]
