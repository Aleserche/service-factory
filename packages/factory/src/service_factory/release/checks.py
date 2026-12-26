"""Pure release check helpers shared by release targets."""

from __future__ import annotations

import re
import socket
from typing import Any

from prometheus_client.parser import text_string_to_metric_families

from service_factory.render.spec_surfaces import success_response
from service_factory.spec.models import HttpSmokeCheck, KafkaEventCheck, NormalizedSpec

_METRIC_NAME_RE = re.compile(r"^([a-zA-Z_:][a-zA-Z0-9_:]*)(?:\{|[ ])")
_DASHBOARD_METRIC_RE = re.compile(r"\b([a-zA-Z_][a-zA-Z0-9_]*)\s*(?:\{|\[)")
_DASHBOARD_SELECTOR_RE = re.compile(r"([a-zA-Z_][a-zA-Z0-9_]*)\s*\{([^}]*)\}")
_DASHBOARD_MATCHER_RE = re.compile(r'([a-zA-Z_][a-zA-Z0-9_]*)\s*=\s*"([^"]*)"')


def free_port() -> int:
    """Returns an available localhost TCP port."""

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def substitute_templates(value: Any, run_marker: str, captures: dict[str, Any]) -> Any:
    """Resolves `${run_marker}` and captured `${name}` placeholders recursively."""

    if isinstance(value, str):
        text = value.replace("${run_marker}", run_marker)
        for name, captured in captures.items():
            text = text.replace("${" + name + "}", str(captured))
        return text
    if isinstance(value, dict):
        return {
            key: substitute_templates(item, run_marker, captures) for key, item in value.items()
        }
    if isinstance(value, list):
        return [substitute_templates(item, run_marker, captures) for item in value]
    return value


def json_path(data: Any, path: str) -> Any:
    """Resolves a `$.a.b` or dotted JSON path."""

    current = data
    raw = path[2:] if path.startswith("$.") else path
    if not raw:
        return current
    for part in raw.split("."):
        if isinstance(current, dict) and part in current:
            current = current[part]
        elif isinstance(current, list) and part.isdigit() and int(part) < len(current):
            current = current[int(part)]
        else:
            raise KeyError(path)
    return current


def parse_metric_samples(text: str) -> list[dict[str, Any]]:
    """Parses Prometheus exposition text into name/labels/value records."""

    samples: list[dict[str, Any]] = []
    for family in text_string_to_metric_families(text):
        for sample in family.samples:
            samples.append(
                {
                    "name": sample.name,
                    "labels": dict(sample.labels),
                    "value": float(sample.value),
                }
            )
    return samples


def metric_names_from_text(text: str) -> set[str]:
    """Collects exact metric sample names from Prometheus exposition text."""

    names: set[str] = set()
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        match = _METRIC_NAME_RE.match(stripped)
        if match:
            names.add(match.group(1))
    return names


def has_sample(
    samples: list[dict[str, Any]],
    name: str,
    labels: dict[str, str],
    *,
    minimum: float = 0.0,
) -> bool:
    """Returns true when a matching sample has a value >= minimum."""

    for sample in samples:
        if sample["name"] != name:
            continue
        if all(str(sample["labels"].get(key)) == value for key, value in labels.items()):
            if float(sample["value"]) >= minimum:
                return True
    return False


def dashboard_expressions(document: dict[str, Any]) -> list[str]:
    """Validates and returns dashboard panel target expressions."""

    panels = document.get("panels")
    if not isinstance(panels, list) or not panels:
        raise ValueError("dashboard has no panels")
    expressions: list[str] = []
    for panel in panels:
        if not isinstance(panel, dict):
            raise ValueError("dashboard panel is not an object")
        targets = panel.get("targets")
        if not isinstance(targets, list) or not targets:
            raise ValueError("dashboard panel has no targets")
        for target in targets:
            if not isinstance(target, dict) or not isinstance(target.get("expr"), str):
                raise ValueError("dashboard target has no expr")
            expr = target["expr"].strip()
            if not expr:
                raise ValueError("dashboard target expr is empty")
            expressions.append(expr)
    return expressions


def dashboard_metric_names(expressions: list[str]) -> list[str]:
    """Extracts metric identifiers referenced by dashboard expressions."""

    names: set[str] = set()
    for expression in expressions:
        for match in _DASHBOARD_METRIC_RE.finditer(expression):
            names.add(match.group(1))
    return sorted(names)


def dashboard_selectors(expressions: list[str]) -> list[tuple[str, dict[str, str]]]:
    """Extracts `(metric, label_matchers)` selectors from dashboard expressions."""

    selectors: list[tuple[str, dict[str, str]]] = []
    for expression in expressions:
        for match in _DASHBOARD_SELECTOR_RE.finditer(expression):
            metric = match.group(1)
            matchers = {
                item.group(1): item.group(2)
                for item in _DASHBOARD_MATCHER_RE.finditer(match.group(2))
            }
            selectors.append((metric, matchers))
    return selectors


def selector_matches(samples: list[dict[str, Any]], metric: str, labels: dict[str, str]) -> bool:
    """Returns true when an observed sample matches metric and label matchers."""

    for sample in samples:
        if sample["name"] != metric:
            continue
        sample_labels = sample["labels"]
        if all(str(sample_labels.get(key)) == value for key, value in labels.items()):
            return True
    return False


def required_series_spec(spec: NormalizedSpec) -> list[dict[str, Any]]:
    """Returns required HTTP/event metric series, positive for smoke-exercised HTTP."""

    required: list[dict[str, Any]] = []
    exercised_routes: set[tuple[str, str]] = set()
    checked_events: set[str] = set()
    for check in spec.dod:
        if isinstance(check, HttpSmokeCheck):
            exercised_routes.add((check.method.upper(), check.path))
        elif isinstance(check, KafkaEventCheck):
            checked_events.add(check.event)
    for operation in spec.api:
        success_status, _schema = success_response(operation)
        method = operation.method.upper()
        minimum = 1.0 if (method, operation.path) in exercised_routes else 0.0
        required.append(
            {
                "name": "http_requests_total",
                "labels": {
                    "service": spec.service_name,
                    "route": operation.path,
                    "method": method,
                    "status": str(success_status),
                },
                "minimum": minimum,
            }
        )
        required.append(
            {
                "name": "http_request_duration_seconds_count",
                "labels": {
                    "service": spec.service_name,
                    "route": operation.path,
                    "method": method,
                },
                "minimum": minimum,
            }
        )
    for event in spec.events:
        required.append(
            {
                "name": (
                    "events_produced_total" if event.role == "produced" else "events_consumed_total"
                ),
                "labels": {
                    "service": spec.service_name,
                    "topic": event.topic,
                    "event": event.name,
                },
                "minimum": 1.0 if event.name in checked_events else 0.0,
            }
        )
    return required


__all__ = [
    "dashboard_expressions",
    "dashboard_metric_names",
    "dashboard_selectors",
    "free_port",
    "has_sample",
    "json_path",
    "metric_names_from_text",
    "parse_metric_samples",
    "required_series_spec",
    "selector_matches",
    "substitute_templates",
]
