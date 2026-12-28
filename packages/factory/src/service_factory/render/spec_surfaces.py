"""Spec-derived render context: service surfaces, models, metrics and dashboard data."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from factory_harness.redaction import Redactor

from service_factory.golden_path.manifest import GoldenPathManifest
from service_factory.planner.models import Plan
from service_factory.spec.models import ApiOperation, EventSpec, NormalizedSpec

_NON_IDENT = re.compile(r"[^0-9a-zA-Z]+")


def to_pascal(value: str) -> str:
    """Converts an identifier or dotted/hyphenated name to UpperCamelCase."""

    parts = [part for part in _NON_IDENT.split(value) if part]
    if not parts:
        raise ValueError(f"cannot derive identifier from {value!r}")
    return "".join(part[:1].upper() + part[1:] for part in parts)


def to_snake(value: str) -> str:
    """Converts an identifier or dotted/hyphenated name to snake_case."""

    parts = [part for part in _NON_IDENT.split(value) if part]
    if not parts:
        raise ValueError(f"cannot derive identifier from {value!r}")
    result = "_".join(part.lower() for part in parts)
    if result[0].isdigit():
        result = f"_{result}"
    return result


def _json_pointer_part(path: str) -> str:
    value = path.strip()
    if value.startswith("$."):
        value = value[2:]
    return value


@dataclass(frozen=True)
class FieldView:
    """A rendered dataclass/Pydantic field derived from JSON Schema."""

    name: str
    py_type: str
    optional: bool
    dataclass_decl: str
    pydantic_decl: str

    @property
    def pydantic_type(self) -> str:
        return self.py_type


@dataclass
class OperationView:
    """Rendered view of one OpenAPI operation."""

    method: str
    path: str
    operation_id: str | None
    summary: str | None
    use_case: str
    pascal: str
    handler_class: str
    handler_module: str
    command_class: str
    result_class: str
    request_model: str | None
    response_model: str
    success_status: int
    has_request: bool
    request_fields: list[FieldView]
    result_fields: list[FieldView]
    request_extra_forbid: bool
    response_extra_forbid: bool
    request_schema: dict[str, Any] | None
    response_schema: dict[str, Any] | None
    responses: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class EventView:
    """Rendered view of one event contract entry."""

    name: str
    event_type: str
    role: str
    topic: str
    key: str
    schema_version: int
    pascal: str
    data_class: str
    publish_method: str
    handler_class: str | None
    handler_module: str | None
    data_fields: list[FieldView]
    envelope_event_type: str
    envelope_schema_version: int
    envelope_source: str
    payload_schema: dict[str, Any] = field(default_factory=dict)


def _string_literal(value: str) -> str:
    return json.dumps(value)


def _type_from_schema(schema: dict[str, Any] | None) -> str:
    if not isinstance(schema, dict) or not schema:
        return "Any"
    if "const" in schema:
        value = schema["const"]
        if isinstance(value, str):
            return f"Literal[{_string_literal(value)}]"
        return f"Literal[{value!r}]"
    if "enum" in schema and isinstance(schema["enum"], list) and schema["enum"]:
        rendered = [
            _string_literal(item) if isinstance(item, str) else repr(item)
            for item in schema["enum"]
        ]
        return f"Literal[{', '.join(rendered)}]"
    raw_type = schema.get("type")
    nullable = False
    if isinstance(raw_type, list):
        types = [item for item in raw_type if item != "null"]
        nullable = "null" in raw_type
        raw_type = types[0] if len(types) == 1 else None
    base: str
    if raw_type == "string":
        base = "str"
    elif raw_type == "integer":
        base = "int"
    elif raw_type == "number":
        base = "float"
    elif raw_type == "boolean":
        base = "bool"
    elif raw_type == "array":
        base = "list[Any]"
    elif raw_type == "object":
        base = "dict[str, Any]"
    else:
        base = "Any"
    if nullable and base != "Any":
        return f"{base} | None"
    return base


def _field_constraints(schema: dict[str, Any]) -> list[str]:
    constraints: list[str] = []
    if isinstance(schema.get("minLength"), int):
        constraints.append(f"min_length={int(schema['minLength'])}")
    if isinstance(schema.get("maxLength"), int):
        constraints.append(f"max_length={int(schema['maxLength'])}")
    if isinstance(schema.get("pattern"), str):
        constraints.append(f"pattern={_string_literal(str(schema['pattern']))}")
    if isinstance(schema.get("minimum"), (int, float)):
        constraints.append(f"ge={schema['minimum']!r}")
    if isinstance(schema.get("maximum"), (int, float)):
        constraints.append(f"le={schema['maximum']!r}")
    if isinstance(schema.get("minItems"), int):
        constraints.append(f"min_length={int(schema['minItems'])}")
    if isinstance(schema.get("maxItems"), int):
        constraints.append(f"max_length={int(schema['maxItems'])}")
    return constraints


def _fields_from_schema(schema: dict[str, Any] | None) -> list[FieldView]:
    if not isinstance(schema, dict):
        return []
    properties = schema.get("properties")
    if not isinstance(properties, dict):
        return []
    required_raw = schema.get("required")
    required = set(required_raw) if isinstance(required_raw, list) else set()
    fields: list[FieldView] = []
    for raw_name, raw_schema in properties.items():
        name = str(raw_name)
        if not name.isidentifier():
            raise ValueError(f"schema property is not a valid Python identifier: {name!r}")
        prop = raw_schema if isinstance(raw_schema, dict) else {}
        base_type = _type_from_schema(prop)
        optional = name not in required
        if optional and base_type != "Any" and "| None" not in base_type:
            annotated_type = f"{base_type} | None"
        else:
            annotated_type = base_type
        if optional:
            dataclass_decl = f"{name}: {annotated_type} = None"
        else:
            dataclass_decl = f"{name}: {base_type}"
        constraints = _field_constraints(prop)
        if constraints:
            joined = ", ".join(constraints)
            if optional:
                pydantic_decl = f"{name}: {annotated_type} = Field(default=None, {joined})"
            else:
                pydantic_decl = f"{name}: {base_type} = Field(..., {joined})"
        else:
            if optional:
                pydantic_decl = f"{name}: {annotated_type} = None"
            else:
                pydantic_decl = f"{name}: {base_type}"
        fields.append(
            FieldView(
                name=name,
                py_type=base_type,
                optional=optional,
                dataclass_decl=dataclass_decl,
                pydantic_decl=pydantic_decl,
            )
        )
    return fields


def _ordered_dataclass_fields(fields: list[FieldView]) -> list[FieldView]:
    return [field for field in fields if not field.optional] + [
        field for field in fields if field.optional
    ]


def success_response(operation: ApiOperation) -> tuple[int, dict[str, Any] | None]:
    candidates = sorted(
        (response for response in operation.responses if 200 <= response.status_code < 300),
        key=lambda response: response.status_code,
    )
    for response in candidates:
        if response.content_type == "application/json" and isinstance(response.body_schema, dict):
            return response.status_code, response.body_schema
    if candidates:
        return candidates[0].status_code, candidates[0].body_schema
    return 200, None


def _event_data_schema(payload_schema: dict[str, Any]) -> dict[str, Any]:
    properties = payload_schema.get("properties")
    if isinstance(properties, dict):
        data_schema = properties.get("data")
        if isinstance(data_schema, dict) and data_schema.get("type") == "object":
            return data_schema
    return payload_schema


def _event_envelope_constants(
    event: EventSpec,
    service_name: str,
) -> tuple[str, int, str]:
    properties = event.payload_schema.get("properties")
    event_type = event.name
    schema_version = event.schema_version
    source = service_name
    if isinstance(properties, dict):
        event_type_schema = properties.get("event_type")
        if isinstance(event_type_schema, dict) and isinstance(event_type_schema.get("const"), str):
            event_type = str(event_type_schema["const"])
        version_schema = properties.get("schema_version")
        if isinstance(version_schema, dict) and isinstance(version_schema.get("const"), int):
            schema_version = int(version_schema["const"])
        source_schema = properties.get("source")
        if isinstance(source_schema, dict) and isinstance(source_schema.get("const"), str):
            source = str(source_schema["const"])
    return event_type, schema_version, source


def _operation_use_case(
    operation: ApiOperation,
    planned_use_case: str | None,
) -> str:
    if planned_use_case:
        return to_snake(planned_use_case)
    if operation.operation_id:
        return to_snake(operation.operation_id)
    path_part = operation.path.strip("/").replace("/", "_") or "root"
    return to_snake(f"{operation.method.lower()}_{path_part}")


def _schema_max_json_bytes(schema: dict[str, Any]) -> int | None:
    """Returns a worst-case JSON byte bound for a validated schema, or None."""

    if not isinstance(schema, dict):
        return None
    if "const" in schema:
        import json

        return len(json.dumps(schema["const"], ensure_ascii=True, separators=(",", ":")).encode())
    if isinstance(schema.get("enum"), list) and schema["enum"]:
        import json

        return max(
            len(json.dumps(item, ensure_ascii=True, separators=(",", ":")).encode())
            for item in schema["enum"]
        )
    for key in ("oneOf", "anyOf", "allOf"):
        options = schema.get(key)
        if isinstance(options, list) and options:
            bounds = [_schema_max_json_bytes(item) for item in options if isinstance(item, dict)]
            if any(bound is None for bound in bounds) or not bounds:
                return None
            return max(bound for bound in bounds if bound is not None)
    raw_type = schema.get("type")
    if isinstance(raw_type, list):
        non_null = [item for item in raw_type if item != "null"]
        raw_type = non_null[0] if len(non_null) == 1 else None
    if raw_type == "string":
        max_length = schema.get("maxLength")
        if isinstance(max_length, int) and max_length >= 0:
            # Worst-case JSON escape for a non-BMP code point is a surrogate pair:
            # 12 ASCII bytes per allowed character.
            return 2 + max_length * 12
        return None
    if raw_type in {"integer", "number"}:
        return 32
    if raw_type == "boolean":
        return 5
    if raw_type == "null":
        return 4
    if raw_type == "array":
        items = schema.get("items")
        max_items = schema.get("maxItems")
        if isinstance(items, dict) and isinstance(max_items, int) and max_items >= 0:
            item_bound = _schema_max_json_bytes(items)
            if item_bound is None:
                return None
            return 2 + max_items * (item_bound + 1)
        return None
    if raw_type == "object" or isinstance(schema.get("properties"), dict):
        properties = schema.get("properties")
        if not isinstance(properties, dict):
            return None
        additional = schema.get("additionalProperties", True)
        if additional is not False and not isinstance(additional, dict):
            return None
        total = 2
        for raw_name, raw_prop in properties.items():
            prop = raw_prop if isinstance(raw_prop, dict) else {}
            prop_bound = _schema_max_json_bytes(prop)
            if prop_bound is None:
                return None
            total += len(str(raw_name)) * 12 + 2 + prop_bound + 1
        if isinstance(additional, dict):
            extra_bound = _schema_max_json_bytes(additional)
            if extra_bound is None:
                return None
            # Arbitrary property names are unbounded without maxProperties.
            max_properties = schema.get("maxProperties")
            if not isinstance(max_properties, int):
                return None
            total += max_properties * (64 + 2 + extra_bound + 1)
        return total
    return None


def _request_body_limit_bytes(operations: list[OperationView]) -> int:
    """Computes a pre-parse body ceiling with room for fully escaped valid fields.

    Nested bounded objects/arrays are budgeted recursively; unknown or unbounded
    schemas use a documented conservative 4096-byte fallback. The result is clamped
    to the settings upper bound.
    """

    worst_case = 0
    for operation in operations:
        schema = operation.request_schema
        if not isinstance(schema, dict):
            continue
        bound = _schema_max_json_bytes(schema)
        if bound is None:
            bound = 4096
        worst_case = max(worst_case, bound + 256)
    return max(512, min(1_048_576, worst_case if worst_case else 4096))


def _build_dashboard_panels(
    service_name: str,
    operations: list[OperationView],
    events: list[EventView],
) -> list[dict[str, Any]]:
    panels: list[dict[str, Any]] = []
    next_id = 1
    y = 0
    panels.append(
        {
            "id": next_id,
            "type": "timeseries",
            "title": "HTTP requests",
            "expr": (
                "sum by (route, method, status) "
                f'(rate(http_requests_total{{service="{service_name}"}}[5m]))'
            ),
            "x": 0,
            "y": y,
        }
    )
    next_id += 1
    y += 8
    for index, operation in enumerate(operations):
        panels.append(
            {
                "id": next_id,
                "type": "timeseries",
                "title": f"HTTP {operation.method} {operation.path}",
                "expr": (
                    "sum(rate(http_requests_total{"
                    f'service="{service_name}",route="{operation.path}",'
                    f'method="{operation.method}"'
                    "}[5m]))"
                ),
                "x": (index % 2) * 12,
                "y": y,
            }
        )
        next_id += 1
        if index % 2 == 1:
            y += 8
    if operations and len(operations) % 2 == 1:
        y += 8
    for operation in operations:
        panels.append(
            {
                "id": next_id,
                "type": "timeseries",
                "title": f"HTTP latency {operation.method} {operation.path}",
                "expr": (
                    "histogram_quantile(0.95, sum by (le, route, method) "
                    "(rate(http_request_duration_seconds_bucket{"
                    f'service="{service_name}",route="{operation.path}",'
                    f'method="{operation.method}"'
                    "}[5m])))"
                ),
                "x": (next_id % 2) * 12,
                "y": y,
            }
        )
        next_id += 1
        if next_id % 2 == 0:
            y += 8
    for event in events:
        metric = "events_produced_total" if event.role == "produced" else "events_consumed_total"
        panels.append(
            {
                "id": next_id,
                "type": "timeseries",
                "title": f"Event {event.name}",
                "expr": (
                    f"sum(rate({metric}{{"
                    f'service="{service_name}",topic="{event.topic}",event="{event.name}"'
                    "}[1m]))"
                ),
                "x": (1 - (next_id % 2)) * 12,
                "y": y,
            }
        )
        next_id += 1
        if next_id % 2 == 0:
            y += 8
    return panels


def _dashboard_document(
    package: str,
    service_name: str,
    panels: list[dict[str, Any]],
) -> dict[str, Any]:
    rendered_panels: list[dict[str, Any]] = []
    for panel in panels:
        rendered_panels.append(
            {
                "id": panel["id"],
                "type": panel["type"],
                "title": panel["title"],
                "gridPos": {"h": 8, "w": 12, "x": panel["x"], "y": panel["y"]},
                "targets": [{"refId": "A", "expr": panel["expr"]}],
            }
        )
    return {
        "uid": f"{package}-overview",
        "title": service_name,
        "schemaVersion": 39,
        "version": 1,
        "tags": [service_name, "factory"],
        "refresh": "30s",
        "panels": rendered_panels,
    }


def _first_smoke_context(spec: NormalizedSpec) -> dict[str, Any]:
    smoke = next((check for check in spec.dod if check.type == "http_smoke"), None)
    request_body: dict[str, Any] | None = None
    method = "POST"
    path = spec.api[0].path if spec.api else "/"
    expect_status = 200
    captures: dict[str, str] = {}
    expect_json_fields: dict[str, Any] = {}
    if smoke is not None:
        method = smoke.method.upper()
        path = smoke.path
        expect_status = smoke.expect_status
        captures = dict(smoke.capture)
        expect_json_fields = dict(smoke.expect_json_fields)
        request_body = smoke.request_body
    else:
        if spec.api:
            op = spec.api[0]
            method = op.method.upper()
            path = op.path
            expect_status, _ = success_response(op)
            request_body = _sample_from_schema(op.request_schema)
    return {
        "smoke_id": smoke.id if smoke is not None else None,
        "smoke_method": method,
        "smoke_path": path,
        "smoke_expect_status": expect_status,
        "smoke_request_body": request_body,
        "smoke_captures": captures,
        "smoke_expect_json_fields": expect_json_fields,
    }


def _sample_from_schema(schema: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(schema, dict) or schema.get("type") != "object":
        return None
    properties = schema.get("properties")
    if not isinstance(properties, dict):
        return {}
    sample: dict[str, Any] = {}
    for name, raw in properties.items():
        prop = raw if isinstance(raw, dict) else {}
        if "const" in prop:
            sample[str(name)] = prop["const"]
        elif isinstance(prop.get("enum"), list) and prop["enum"]:
            sample[str(name)] = prop["enum"][0]
        elif prop.get("type") == "integer":
            sample[str(name)] = 1
        elif prop.get("type") == "number":
            sample[str(name)] = 1.0
        elif prop.get("type") == "boolean":
            sample[str(name)] = True
        elif prop.get("type") == "array":
            sample[str(name)] = []
        elif prop.get("type") == "object":
            sample[str(name)] = {}
        else:
            min_len = prop.get("minLength")
            length = int(min_len) if isinstance(min_len, int) and min_len > 0 else 1
            sample[str(name)] = "x" * length
    return sample


def build_render_context(
    spec: NormalizedSpec,
    plan: Plan,
    manifest: GoldenPathManifest,
    redactor: Redactor | None = None,
) -> dict[str, Any]:
    """Builds the full deterministic render context for templates and source builders."""

    from service_factory.render import sources

    redact = redactor or Redactor()
    service_name = spec.service_name
    package = service_name.replace("-", "_")
    service_env_prefix = service_name.upper().replace("-", "_")
    planned_ops = {(op.method.upper(), op.path): op for op in plan.operations}
    planned_events = {event.name: event for event in plan.events}

    operations: list[OperationView] = []
    for operation in spec.api:
        planned = planned_ops.get((operation.method.upper(), operation.path))
        use_case = _operation_use_case(operation, planned.use_case if planned else None)
        pascal = to_pascal(use_case)
        success_status, response_schema = success_response(operation)
        request_schema = operation.request_schema
        request_fields = _fields_from_schema(request_schema)
        result_fields = _fields_from_schema(response_schema)
        model_base = to_pascal(operation.operation_id or use_case)
        operations.append(
            OperationView(
                method=operation.method.upper(),
                path=operation.path,
                operation_id=operation.operation_id,
                summary=operation.summary,
                use_case=use_case,
                pascal=pascal,
                handler_class=f"{pascal}Handler",
                handler_module=use_case,
                command_class=f"{pascal}Command",
                result_class=f"{pascal}Result",
                request_model=f"{model_base}Request" if request_schema is not None else None,
                response_model=f"{model_base}Response",
                success_status=success_status,
                has_request=request_schema is not None,
                request_fields=request_fields,
                result_fields=result_fields,
                request_extra_forbid=bool(
                    isinstance(request_schema, dict)
                    and request_schema.get("additionalProperties") is False
                ),
                response_extra_forbid=bool(
                    isinstance(response_schema, dict)
                    and response_schema.get("additionalProperties") is False
                ),
                request_schema=request_schema,
                response_schema=response_schema,
                responses=[
                    {
                        "status_code": response.status_code,
                        "description": response.description,
                        "content_type": response.content_type,
                        "body_schema": response.body_schema,
                    }
                    for response in operation.responses
                ],
            )
        )

    events: list[EventView] = []
    for event in spec.events:
        planned = planned_events.get(event.name)
        event_pascal = to_pascal(event.name)
        data_schema = _event_data_schema(event.payload_schema)
        data_fields = _fields_from_schema(data_schema)
        envelope_event_type, envelope_schema_version, envelope_source = _event_envelope_constants(
            event, service_name
        )
        handler_class: str | None = None
        handler_module: str | None = None
        if event.role == "consumed":
            if planned is None:
                raise ValueError(f"consumed event missing from plan: {event.name}")
            handler_module = to_snake(planned.handler)
            handler_class = f"{to_pascal(planned.handler)}Handler"
        events.append(
            EventView(
                name=event.name,
                event_type=envelope_event_type,
                role=event.role,
                topic=event.topic,
                key=event.key,
                schema_version=event.schema_version,
                pascal=event_pascal,
                data_class=f"{event_pascal}Data",
                publish_method=f"publish_{to_snake(event.name)}",
                handler_class=handler_class,
                handler_module=handler_module,
                data_fields=data_fields,
                envelope_event_type=envelope_event_type,
                envelope_schema_version=envelope_schema_version,
                envelope_source=envelope_source,
                payload_schema=event.payload_schema,
            )
        )

    consumed_events = [event for event in events if event.role == "consumed"]
    produced_events = [event for event in events if event.role == "produced"]
    panels = _build_dashboard_panels(service_name, operations, events)
    dashboard = _dashboard_document(package, service_name, panels)
    dashboard_json = json.dumps(dashboard, indent=2, sort_keys=True) + "\n"
    output_topics: list[str] = []
    for event in events:
        if event.topic not in output_topics:
            output_topics.append(event.topic)
    openapi_info = spec.openapi_info or {
        "title": f"{service_name} API",
        "version": "0.1.0",
    }
    context: dict[str, Any] = {
        "service_name": service_name,
        "package": package,
        "purpose": redact.redact_text(spec.purpose),
        "template_version": manifest.template_version,
        "spec_digest": spec.spec_digest,
        "service_env_prefix": service_env_prefix,
        "openapi_title": str(openapi_info.get("title") or f"{service_name} API"),
        "openapi_version": str(openapi_info.get("version") or "0.1.0"),
        "request_body_limit_bytes": _request_body_limit_bytes(operations),
        "output_topics": output_topics,
        "operations": operations,
        "events": events,
        "consumed_events": consumed_events,
        "produced_events": produced_events,
        "dashboard_panels": panels,
        "dashboard_json": dashboard_json,
        "dod_checks_json": json.dumps(
            {
                "schema_version": "1",
                "service_name": service_name,
                "checks": [check.model_dump(mode="json") for check in spec.dod],
            },
            indent=2,
            sort_keys=True,
        )
        + "\n",
    }
    context.update(_first_smoke_context(spec))
    context["contracts_source"] = sources.contracts_source(context)
    context["http_source"] = sources.http_source(context)
    context["kafka_source"] = sources.kafka_source(context)
    context["metrics_source"] = sources.metrics_source(context)
    context["consumer_source"] = sources.consumer_source(context)
    context["integration_tests_source"] = sources.integration_tests_source(context, spec)
    context["openapi_source"] = sources.openapi_source(context)
    context["runtime_tests_source"] = sources.runtime_tests_source(context)
    return context


_success_response = success_response

__all__ = [
    "EventView",
    "FieldView",
    "OperationView",
    "build_render_context",
    "success_response",
    "to_pascal",
    "to_snake",
]
