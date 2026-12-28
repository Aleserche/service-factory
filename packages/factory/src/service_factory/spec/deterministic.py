"""Deterministic spec validation: parsing, profile rules, DoD checks and sensitive scan."""

from __future__ import annotations

import re
from collections.abc import Set
from pathlib import Path
from typing import Any, Literal

import yaml
from factory_harness.digests import canonical_sha256
from factory_harness.redaction import scan_sensitive_text
from pydantic import BaseModel, ConfigDict, Field, StrictInt, ValidationError, field_validator

from service_factory.golden_path.manifest import GoldenPathManifest, load_template_manifest
from service_factory.spec.models import (
    ApiOperation,
    ApiResponse,
    CheckResult,
    DeterministicValidation,
    EventSpec,
    HttpSmokeCheck,
    KafkaEventCheck,
    NormalizedSpec,
    ValidationFinding,
    compute_spec_digest,
)

RULE_IDS: tuple[str, ...] = (
    "spec_schema",
    "contracts_api",
    "contracts_events",
    "golden_path_profile",
    "dod_checks",
    "sensitive_data_scan",
)

_TOPIC_RE = re.compile(r"^[a-z0-9][a-z0-9-]*(\.[a-z0-9][a-z0-9_-]*)*\.v[0-9]+$")
_DNS_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_STATUS_CODE_RE = re.compile(r"^[1-5][0-9]{2}$")
_TEMPLATE_RE = re.compile(r"\$\{([^}]+)\}")
_HTTP_METHODS = frozenset({"get", "post", "put", "patch", "delete", "head", "options", "trace"})
_JSON_SCHEMA_TYPES = frozenset(
    {"object", "array", "string", "number", "integer", "boolean", "null"}
)
_ALLOWED_CONTENT_TYPES = frozenset({"application/json", "application/problem+json"})
_SPEC_FILE = "spec.yaml"
_OPENAPI_VERSION_RE = re.compile(r"^3\.1(\.\d+)?$")
_CANONICAL_CONTRACT_PATHS: dict[str, str] = {
    "api": "contracts/openapi.yaml",
    "events": "contracts/events.yaml",
}


def _json_path(parts: tuple[str | int, ...]) -> str:
    rendered = ""
    for part in parts:
        if isinstance(part, int):
            rendered += f"[{part}]"
        else:
            if rendered:
                rendered += "."
            rendered += str(part)
    return rendered


def _location(file: str, parts: tuple[str | int, ...]) -> str:
    path = _json_path(parts)
    return f"{file}:{path}" if path else file


def _finding(
    code: str,
    rule_id: str,
    location: str,
    message: str,
    *,
    feature: str | None = None,
) -> ValidationFinding:
    return ValidationFinding(
        code=code,
        rule_id=rule_id,
        location=location,
        message=message,
        feature=feature,
    )


def _yaml_error_message(exc: yaml.YAMLError) -> str:
    problem = getattr(exc, "problem", None) or "parse error"
    mark = getattr(exc, "problem_mark", None)
    if mark is not None:
        return f"Invalid YAML syntax: {problem} (line {mark.line + 1}, column {mark.column + 1})"
    return f"Invalid YAML syntax: {problem}"


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except OSError, UnicodeDecodeError:
        return None


def _validate_relative_path(value: str) -> str:
    if not value:
        raise ValueError("contract path must be non-empty")
    if value.startswith("/") or "\\" in value:
        raise ValueError("contract path must be relative")
    segments = value.split("/")
    if any(segment in {"", ".", ".."} for segment in segments):
        raise ValueError("contract path must not contain empty, '.' or '..' segments")
    return value


def _resolve_contract_path(spec_dir: Path, rel: str) -> Path | None:
    try:
        _validate_relative_path(rel)
    except ValueError:
        return None
    candidate = spec_dir / rel
    try:
        root = spec_dir.resolve()
        resolved = candidate.resolve()
    except OSError, RuntimeError:
        return None
    if resolved != root and root not in resolved.parents:
        return None
    return candidate


class _RawService(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1)

    @field_validator("name")
    @classmethod
    def _validate_dns_label(cls, value: str) -> str:
        if not _DNS_LABEL_RE.fullmatch(value):
            raise ValueError("service.name must be a lowercase DNS label")
        return value


class _RawContracts(BaseModel):
    model_config = ConfigDict(extra="forbid")

    api: str
    events: str

    @field_validator("api")
    @classmethod
    def _validate_api_path(cls, value: str) -> str:
        validated = _validate_relative_path(value)
        if validated != _CANONICAL_CONTRACT_PATHS["api"]:
            raise ValueError(f"contracts.api must be '{_CANONICAL_CONTRACT_PATHS['api']}'")
        return validated

    @field_validator("events")
    @classmethod
    def _validate_events_path(cls, value: str) -> str:
        validated = _validate_relative_path(value)
        if validated != _CANONICAL_CONTRACT_PATHS["events"]:
            raise ValueError(f"contracts.events must be '{_CANONICAL_CONTRACT_PATHS['events']}'")
        return validated


class _RawSpecFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    api_version: Literal["service-factory/v1"]
    service: _RawService
    purpose: str = Field(min_length=1)
    requires: list[str]
    contracts: _RawContracts
    dod: list[Any] = Field(min_length=1)

    @field_validator("purpose")
    @classmethod
    def _validate_purpose(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("purpose must not be blank")
        return value


class _RawHttpSmoke(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    type: Literal["http_smoke"]
    method: str = Field(min_length=1)
    path: str = Field(min_length=1)
    request_body: dict[str, Any] | None = None
    expect_status: StrictInt = Field(ge=100, le=599)
    expect_json_fields: dict[str, Any] = Field(default_factory=dict)
    capture: dict[str, str] = Field(default_factory=dict)


class _RawKafkaEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    type: Literal["kafka_event"]
    after: str = Field(min_length=1)
    event: str = Field(min_length=1)
    key: str | None = None
    match: dict[str, Any]
    timeout_s: StrictInt = Field(default=30, gt=0)

    @field_validator("key")
    @classmethod
    def _validate_key(cls, value: str | None) -> str | None:
        if value is not None and not value:
            raise ValueError("key must not be empty")
        return value


def _pydantic_findings(
    exc: ValidationError,
    *,
    file: str,
    rule_id: str,
    code: str,
    prefix_parts: tuple[str | int, ...] = (),
) -> list[ValidationFinding]:
    findings: list[ValidationFinding] = []
    for error in exc.errors():
        parts = (*prefix_parts, *error["loc"])
        message = str(error["msg"])
        if message.startswith("Value error, "):
            message = message[len("Value error, ") :]
        findings.append(
            _finding(code, rule_id, _location(file, parts), message),
        )
    return findings


def _iter_templates(
    value: Any,
    parts: tuple[str | int, ...],
) -> list[tuple[str, tuple[str | int, ...]]]:
    found: list[tuple[str, tuple[str | int, ...]]] = []
    if isinstance(value, str):
        for match in _TEMPLATE_RE.finditer(value):
            found.append((match.group(1), parts))
    elif isinstance(value, dict):
        for key, item in value.items():
            found.extend(_iter_templates(item, (*parts, str(key))))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            found.extend(_iter_templates(item, (*parts, index)))
    return found


def _has_binary_format(value: Any) -> bool:
    if isinstance(value, dict):
        if value.get("format") == "binary":
            return True
        return any(_has_binary_format(item) for item in value.values())
    if isinstance(value, list):
        return any(_has_binary_format(item) for item in value)
    return False


def _check_media_type(
    media_type: str,
    media_obj: Any,
    parts: tuple[str | int, ...],
    rel: str,
    findings: list[ValidationFinding],
    *,
    allow_problem_json: bool,
) -> tuple[str, dict[str, Any]] | None:
    normalized = media_type.split(";")[0].strip().lower()
    if normalized.startswith("multipart/"):
        findings.append(
            _finding(
                "unsupported_feature",
                "contracts_api",
                _location(rel, parts),
                "Multipart uploads are not supported by the golden-path profile",
                feature="multipart",
            )
        )
        return None
    if normalized == "application/octet-stream":
        findings.append(
            _finding(
                "unsupported_feature",
                "contracts_api",
                _location(rel, parts),
                "Binary file uploads are not supported by the golden-path profile",
                feature="file_upload",
            )
        )
        return None
    if normalized not in _ALLOWED_CONTENT_TYPES:
        findings.append(
            _finding(
                "unsupported_feature",
                "contracts_api",
                _location(rel, parts),
                "Media type is not supported by the golden-path profile",
                feature="content_type",
            )
        )
        return None
    if normalized == "application/problem+json" and not allow_problem_json:
        findings.append(
            _finding(
                "unsupported_feature",
                "contracts_api",
                _location(rel, parts),
                "Request bodies must use application/json",
                feature="content_type",
            )
        )
        return None
    if not isinstance(media_obj, dict):
        findings.append(
            _finding(
                "contract_parse_error",
                "contracts_api",
                _location(rel, parts),
                "Media type object must be a mapping",
            )
        )
        return None
    schema = media_obj.get("schema")
    if not isinstance(schema, dict):
        findings.append(
            _finding(
                "contract_parse_error",
                "contracts_api",
                _location(rel, (*parts, "schema")),
                "Media type must declare a JSON Schema object",
            )
        )
        return None
    if _has_binary_format(schema):
        findings.append(
            _finding(
                "unsupported_feature",
                "contracts_api",
                _location(rel, (*parts, "schema")),
                "Binary file schemas are not supported by the golden-path profile",
                feature="file_upload",
            )
        )
        return None
    return normalized, schema


def _parse_operation(
    operation: Any,
    rel: str,
    path_key: str,
    method: str,
    findings: list[ValidationFinding],
) -> ApiOperation | None:
    base: tuple[str | int, ...] = ("paths", path_key, method)
    if not isinstance(operation, dict):
        findings.append(
            _finding(
                "contract_parse_error",
                "contracts_api",
                _location(rel, base),
                "Operation must be a mapping",
            )
        )
        return None
    allowed_keys = {
        "operationId",
        "summary",
        "description",
        "requestBody",
        "responses",
        "tags",
    }
    for raw_key in operation:
        key = str(raw_key)
        if key in allowed_keys or key.startswith("x-"):
            continue
        parts = (*base, key)
        if key == "security":
            findings.append(
                _finding(
                    "unsupported_feature",
                    "contracts_api",
                    _location(rel, parts),
                    "Security requirements are not supported by the golden-path profile",
                    feature="security",
                )
            )
        elif key == "callbacks":
            findings.append(
                _finding(
                    "unsupported_feature",
                    "contracts_api",
                    _location(rel, parts),
                    "Callbacks are not supported by the golden-path profile",
                    feature="callbacks",
                )
            )
        elif key == "parameters":
            findings.append(
                _finding(
                    "unsupported_feature",
                    "contracts_api",
                    _location(rel, parts),
                    "Operation parameters are not supported by the golden-path profile",
                    feature="parameters",
                )
            )
        elif key == "servers":
            findings.append(
                _finding(
                    "unsupported_feature",
                    "contracts_api",
                    _location(rel, parts),
                    "Operation-level servers are not supported by the golden-path profile",
                    feature="servers",
                )
            )
        else:
            findings.append(
                _finding(
                    "unsupported_feature",
                    "contracts_api",
                    _location(rel, parts),
                    "Operation field is not supported by the golden-path profile",
                    feature=key,
                )
            )

    operation_id: str | None = None
    if "operationId" in operation:
        value = operation["operationId"]
        if isinstance(value, str) and value.strip():
            operation_id = value
        elif value is not None:
            findings.append(
                _finding(
                    "contract_parse_error",
                    "contracts_api",
                    _location(rel, (*base, "operationId")),
                    "operationId must be a non-empty string",
                )
            )

    summary: str | None = None
    if "summary" in operation:
        value = operation["summary"]
        if isinstance(value, str):
            summary = value
        elif value is not None:
            findings.append(
                _finding(
                    "contract_parse_error",
                    "contracts_api",
                    _location(rel, (*base, "summary")),
                    "summary must be a string",
                )
            )

    request_schema: dict[str, Any] | None = None
    if "requestBody" in operation:
        request_body = operation["requestBody"]
        rb_parts: tuple[str | int, ...] = (*base, "requestBody")
        if not isinstance(request_body, dict):
            findings.append(
                _finding(
                    "contract_parse_error",
                    "contracts_api",
                    _location(rel, rb_parts),
                    "requestBody must be a mapping",
                )
            )
        elif "$ref" in request_body:
            findings.append(
                _finding(
                    "unsupported_feature",
                    "contracts_api",
                    _location(rel, (*rb_parts, "$ref")),
                    "Referenced request bodies are not supported by the golden-path profile",
                    feature="ref",
                )
            )
        else:
            if "required" in request_body and not isinstance(request_body["required"], bool):
                findings.append(
                    _finding(
                        "contract_parse_error",
                        "contracts_api",
                        _location(rel, (*rb_parts, "required")),
                        "requestBody.required must be a boolean",
                    )
                )
            content = request_body.get("content")
            if not isinstance(content, dict):
                findings.append(
                    _finding(
                        "contract_parse_error",
                        "contracts_api",
                        _location(rel, (*rb_parts, "content")),
                        "requestBody.content must be a mapping",
                    )
                )
            elif not content:
                findings.append(
                    _finding(
                        "contract_parse_error",
                        "contracts_api",
                        _location(rel, (*rb_parts, "content")),
                        "requestBody.content must not be empty",
                    )
                )
            else:
                candidates: dict[str, dict[str, Any]] = {}
                for raw_media_type, media_obj in content.items():
                    media_type = str(raw_media_type)
                    parsed = _check_media_type(
                        media_type,
                        media_obj,
                        (*rb_parts, "content", media_type),
                        rel,
                        findings,
                        allow_problem_json=False,
                    )
                    if parsed is not None:
                        candidates[parsed[0]] = parsed[1]
                request_schema = candidates.get("application/json")

    responses: list[ApiResponse] = []
    responses_parts: tuple[str | int, ...] = (*base, "responses")
    raw_responses = operation.get("responses")
    if "responses" not in operation:
        findings.append(
            _finding(
                "contract_parse_error",
                "contracts_api",
                _location(rel, responses_parts),
                "responses object is required",
            )
        )
    elif not isinstance(raw_responses, dict) or not raw_responses:
        findings.append(
            _finding(
                "contract_parse_error",
                "contracts_api",
                _location(rel, responses_parts),
                "responses must be a non-empty mapping",
            )
        )
    else:
        for raw_status, response_obj in raw_responses.items():
            status_text = str(raw_status)
            status_parts: tuple[str | int, ...] = (*responses_parts, status_text)
            status_code: int | None = None
            if isinstance(raw_status, str) and _STATUS_CODE_RE.fullmatch(status_text):
                status_code = int(status_text)
            elif (
                isinstance(raw_status, int)
                and not isinstance(raw_status, bool)
                and 100 <= raw_status <= 599
            ):
                status_code = raw_status
            if status_code is None:
                findings.append(
                    _finding(
                        "contract_parse_error",
                        "contracts_api",
                        _location(rel, status_parts),
                        "Response status must be a three-digit HTTP status code",
                    )
                )
                continue
            if not isinstance(response_obj, dict):
                findings.append(
                    _finding(
                        "contract_parse_error",
                        "contracts_api",
                        _location(rel, status_parts),
                        "Response object must be a mapping",
                    )
                )
                continue
            description = response_obj.get("description")
            if not isinstance(description, str):
                findings.append(
                    _finding(
                        "contract_parse_error",
                        "contracts_api",
                        _location(rel, (*status_parts, "description")),
                        "Response description is required",
                    )
                )
            content_type: str | None = None
            body_schema: dict[str, Any] | None = None
            if "content" in response_obj:
                content = response_obj["content"]
                if not isinstance(content, dict):
                    findings.append(
                        _finding(
                            "contract_parse_error",
                            "contracts_api",
                            _location(rel, (*status_parts, "content")),
                            "Response content must be a mapping",
                        )
                    )
                else:
                    candidates = {}
                    for raw_media_type, media_obj in content.items():
                        media_type = str(raw_media_type)
                        parsed = _check_media_type(
                            media_type,
                            media_obj,
                            (*status_parts, "content", media_type),
                            rel,
                            findings,
                            allow_problem_json=True,
                        )
                        if parsed is None:
                            continue
                        if status_code >= 400 and parsed[0] == "application/json":
                            findings.append(
                                _finding(
                                    "unsupported_feature",
                                    "contracts_api",
                                    _location(rel, (*status_parts, "content", media_type)),
                                    "Error responses must use application/problem+json",
                                    feature="content_type",
                                )
                            )
                            continue
                        candidates[parsed[0]] = parsed[1]
                    if "application/json" in candidates:
                        content_type = "application/json"
                        body_schema = candidates["application/json"]
                    elif "application/problem+json" in candidates:
                        content_type = "application/problem+json"
                        body_schema = candidates["application/problem+json"]
            responses.append(
                ApiResponse(
                    status_code=status_code,
                    description=description if isinstance(description, str) else None,
                    content_type=content_type,
                    body_schema=body_schema,
                )
            )

    return ApiOperation(
        method=method.upper(),
        path=path_key,
        operation_id=operation_id,
        summary=summary,
        request_schema=request_schema,
        responses=responses,
    )


def _validate_openapi(
    path: Path,
    rel: str,
    allowed_methods: Set[str],
    texts: dict[str, str],
) -> tuple[list[ValidationFinding], list[ApiOperation], dict[str, str] | None]:
    findings: list[ValidationFinding] = []
    openapi_info: dict[str, str] | None = None
    text = _read_text(path)
    if text is None:
        findings.append(
            _finding(
                "contract_parse_error",
                "contracts_api",
                rel,
                "API contract file not found or unreadable",
            )
        )
        return findings, [], None
    texts[rel] = text
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        findings.append(
            _finding(
                "contract_parse_error",
                "contracts_api",
                rel,
                _yaml_error_message(exc),
            )
        )
        return findings, [], None
    if not isinstance(data, dict):
        findings.append(
            _finding(
                "contract_parse_error",
                "contracts_api",
                rel,
                "OpenAPI document must be a mapping",
            )
        )
        return findings, [], None

    version = data.get("openapi")
    if not isinstance(version, str) or not _OPENAPI_VERSION_RE.fullmatch(version):
        findings.append(
            _finding(
                "contract_parse_error",
                "contracts_api",
                _location(rel, ("openapi",)),
                "openapi must be a 3.1.x version string",
            )
        )
    info = data.get("info")
    if not isinstance(info, dict):
        findings.append(
            _finding(
                "contract_parse_error",
                "contracts_api",
                _location(rel, ("info",)),
                "info object is required",
            )
        )
    else:
        valid_info = True
        for field in ("title", "version"):
            value = info.get(field)
            if not isinstance(value, str) or not value.strip():
                valid_info = False
                findings.append(
                    _finding(
                        "contract_parse_error",
                        "contracts_api",
                        _location(rel, ("info", field)),
                        f"info.{field} must be a non-empty string",
                    )
                )
        if valid_info:
            openapi_info = {
                "title": str(info["title"]),
                "version": str(info["version"]),
            }

    for forbidden_key, feature in (
        ("security", "security"),
        ("webhooks", "webhooks"),
        ("callbacks", "callbacks"),
        ("servers", "servers"),
    ):
        if forbidden_key in data:
            findings.append(
                _finding(
                    "unsupported_feature",
                    "contracts_api",
                    _location(rel, (forbidden_key,)),
                    f"'{forbidden_key}' is not supported by the golden-path profile",
                    feature=feature,
                )
            )
    components = data.get("components")
    if isinstance(components, dict):
        if "securitySchemes" in components:
            findings.append(
                _finding(
                    "unsupported_feature",
                    "contracts_api",
                    _location(rel, ("components", "securitySchemes")),
                    "Security schemes are not supported by the golden-path profile",
                    feature="security",
                )
            )
        if "callbacks" in components:
            findings.append(
                _finding(
                    "unsupported_feature",
                    "contracts_api",
                    _location(rel, ("components", "callbacks")),
                    "Callbacks are not supported by the golden-path profile",
                    feature="callbacks",
                )
            )
    elif components is not None:
        findings.append(
            _finding(
                "contract_parse_error",
                "contracts_api",
                _location(rel, ("components",)),
                "components must be a mapping",
            )
        )

    allowed_root = {
        "openapi",
        "info",
        "paths",
        "components",
        "tags",
        "externalDocs",
        "jsonSchemaDialect",
        "security",
        "webhooks",
        "callbacks",
        "servers",
    }
    for raw_key in data:
        key = str(raw_key)
        if key not in allowed_root and not key.startswith("x-"):
            findings.append(
                _finding(
                    "contract_parse_error",
                    "contracts_api",
                    _location(rel, (key,)),
                    "Unknown OpenAPI top-level field",
                )
            )

    paths = data.get("paths")
    if not isinstance(paths, dict):
        findings.append(
            _finding(
                "contract_parse_error",
                "contracts_api",
                _location(rel, ("paths",)),
                "paths object is required",
            )
        )
        return findings, [], None

    operations: list[ApiOperation] = []
    for raw_path, path_item in paths.items():
        if not isinstance(raw_path, str) or not raw_path.startswith("/"):
            findings.append(
                _finding(
                    "contract_parse_error",
                    "contracts_api",
                    _location(rel, ("paths", str(raw_path))),
                    "Path must start with '/'",
                )
            )
            continue
        path_key = raw_path
        if "{" in raw_path or "}" in raw_path:
            findings.append(
                _finding(
                    "unsupported_feature",
                    "contracts_api",
                    _location(rel, ("paths", path_key)),
                    "Path templating is not supported by the golden-path profile",
                    feature="path_templating",
                )
            )
            continue
        if path_item is None:
            continue
        if not isinstance(path_item, dict):
            findings.append(
                _finding(
                    "contract_parse_error",
                    "contracts_api",
                    _location(rel, ("paths", path_key)),
                    "Path item must be a mapping",
                )
            )
            continue
        if "parameters" in path_item:
            findings.append(
                _finding(
                    "unsupported_feature",
                    "contracts_api",
                    _location(rel, ("paths", path_key, "parameters")),
                    "Path parameters are not supported by the golden-path profile",
                    feature="parameters",
                )
            )
        for raw_key in path_item:
            key = str(raw_key)
            lower = key.lower()
            if lower == "parameters":
                continue
            if lower in _HTTP_METHODS:
                if lower not in allowed_methods:
                    findings.append(
                        _finding(
                            "unsupported_feature",
                            "contracts_api",
                            _location(rel, ("paths", path_key, lower)),
                            f"HTTP method '{lower}' is not supported by the golden-path profile",
                            feature=f"{lower}_method",
                        )
                    )
                    continue
                operation = _parse_operation(
                    path_item[raw_key],
                    rel,
                    path_key,
                    lower,
                    findings,
                )
                if operation is not None:
                    operations.append(operation)
            elif lower in {"summary", "description"}:
                continue
            elif lower == "servers":
                findings.append(
                    _finding(
                        "unsupported_feature",
                        "contracts_api",
                        _location(rel, ("paths", path_key, "servers")),
                        "Path-level servers are not supported by the golden-path profile",
                        feature="servers",
                    )
                )
            else:
                findings.append(
                    _finding(
                        "unsupported_feature",
                        "contracts_api",
                        _location(rel, ("paths", path_key, key)),
                        "Path item field is not supported by the golden-path profile",
                        feature=key,
                    )
                )
    return findings, operations, openapi_info


def _validate_json_schema(
    schema: dict[str, Any],
    parts: tuple[str | int, ...],
    rel: str,
) -> tuple[list[ValidationFinding], bool]:
    findings: list[ValidationFinding] = []
    valid = True
    if "type" in schema:
        raw_type = schema["type"]
        types = raw_type if isinstance(raw_type, list) else [raw_type]
        if not types or not all(
            isinstance(item, str) and item in _JSON_SCHEMA_TYPES for item in types
        ):
            findings.append(
                _finding(
                    "unsupported_feature",
                    "contracts_events",
                    _location(rel, (*parts, "type")),
                    "Payload schema type must be a JSON Schema type",
                    feature="non_json_schema_payload",
                )
            )
            valid = False
    properties = schema.get("properties")
    if properties is not None:
        if not isinstance(properties, dict):
            findings.append(
                _finding(
                    "contract_parse_error",
                    "contracts_events",
                    _location(rel, (*parts, "properties")),
                    "Schema properties must be a mapping",
                )
            )
            valid = False
        else:
            for raw_name, prop_schema in properties.items():
                name = str(raw_name)
                prop_parts = (*parts, "properties", name)
                if not isinstance(prop_schema, dict):
                    findings.append(
                        _finding(
                            "contract_parse_error",
                            "contracts_events",
                            _location(rel, prop_parts),
                            "Property schema must be a mapping",
                        )
                    )
                    valid = False
                    continue
                sub_findings, sub_valid = _validate_json_schema(prop_schema, prop_parts, rel)
                findings.extend(sub_findings)
                valid = valid and sub_valid
    required = schema.get("required")
    if required is not None and (
        not isinstance(required, list) or not all(isinstance(item, str) for item in required)
    ):
        findings.append(
            _finding(
                "contract_parse_error",
                "contracts_events",
                _location(rel, (*parts, "required")),
                "Schema required must be a list of strings",
            )
        )
        valid = False
    items = schema.get("items")
    if items is not None:
        if not isinstance(items, dict):
            findings.append(
                _finding(
                    "contract_parse_error",
                    "contracts_events",
                    _location(rel, (*parts, "items")),
                    "Schema items must be a mapping",
                )
            )
            valid = False
        else:
            sub_findings, sub_valid = _validate_json_schema(items, (*parts, "items"), rel)
            findings.extend(sub_findings)
            valid = valid and sub_valid
    return findings, valid


def _validate_events(
    path: Path,
    rel: str,
    texts: dict[str, str],
) -> tuple[list[ValidationFinding], list[EventSpec]]:
    findings: list[ValidationFinding] = []
    text = _read_text(path)
    if text is None:
        findings.append(
            _finding(
                "contract_parse_error",
                "contracts_events",
                rel,
                "Events contract file not found or unreadable",
            )
        )
        return findings, []
    texts[rel] = text
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        findings.append(
            _finding(
                "contract_parse_error",
                "contracts_events",
                rel,
                _yaml_error_message(exc),
            )
        )
        return findings, []
    if not isinstance(data, dict):
        findings.append(
            _finding(
                "contract_parse_error",
                "contracts_events",
                rel,
                "events.yaml must be a mapping",
            )
        )
        return findings, []
    for raw_key in data:
        key = str(raw_key)
        if key != "events":
            findings.append(
                _finding(
                    "contract_parse_error",
                    "contracts_events",
                    _location(rel, (key,)),
                    "Unknown events.yaml top-level field",
                )
            )
    raw_events = data.get("events")
    if not isinstance(raw_events, list):
        findings.append(
            _finding(
                "contract_parse_error",
                "contracts_events",
                _location(rel, ("events",)),
                "events must be a list",
            )
        )
        return findings, []

    events: list[EventSpec] = []
    seen_names: set[str] = set()
    required_fields = ("name", "role", "topic", "key", "schema_version", "schema")
    allowed_fields = set(required_fields)
    for index, item in enumerate(raw_events):
        base: tuple[str | int, ...] = ("events", index)
        if not isinstance(item, dict):
            findings.append(
                _finding(
                    "contract_parse_error",
                    "contracts_events",
                    _location(rel, base),
                    "Event entry must be a mapping",
                )
            )
            continue
        for raw_key in item:
            key = str(raw_key)
            if key not in allowed_fields:
                findings.append(
                    _finding(
                        "contract_parse_error",
                        "contracts_events",
                        _location(rel, (*base, key)),
                        "Unknown event field",
                    )
                )
        missing = [field for field in required_fields if field not in item]
        for field in missing:
            findings.append(
                _finding(
                    "contract_parse_error",
                    "contracts_events",
                    _location(rel, (*base, field)),
                    "Field required",
                )
            )

        name = item.get("name")
        name_ok = isinstance(name, str) and bool(name.strip())
        if "name" in item and not name_ok:
            findings.append(
                _finding(
                    "contract_parse_error",
                    "contracts_events",
                    _location(rel, (*base, "name")),
                    "Event name must be a non-empty string",
                )
            )
        if name_ok and isinstance(name, str):
            if name in seen_names:
                findings.append(
                    _finding(
                        "contract_parse_error",
                        "contracts_events",
                        _location(rel, (*base, "name")),
                        "Duplicate event name",
                    )
                )
            else:
                seen_names.add(name)

        role = item.get("role")
        role_ok = role in ("produced", "consumed")
        if "role" in item and not role_ok:
            findings.append(
                _finding(
                    "contract_parse_error",
                    "contracts_events",
                    _location(rel, (*base, "role")),
                    "Event role must be 'produced' or 'consumed'",
                )
            )

        topic = item.get("topic")
        topic_ok = isinstance(topic, str) and bool(_TOPIC_RE.fullmatch(topic))
        if "topic" in item and not topic_ok:
            findings.append(
                _finding(
                    "contract_parse_error",
                    "contracts_events",
                    _location(rel, (*base, "topic")),
                    "Topic does not match the required topic pattern",
                )
            )

        key_value = item.get("key")
        key_ok = isinstance(key_value, str) and bool(key_value.strip())
        if "key" in item and not key_ok:
            findings.append(
                _finding(
                    "contract_parse_error",
                    "contracts_events",
                    _location(rel, (*base, "key")),
                    "Event key must be a non-empty string",
                )
            )

        schema_version = item.get("schema_version")
        version_ok = (
            isinstance(schema_version, int)
            and not isinstance(schema_version, bool)
            and schema_version >= 1
        )
        if "schema_version" in item and not version_ok:
            findings.append(
                _finding(
                    "contract_parse_error",
                    "contracts_events",
                    _location(rel, (*base, "schema_version")),
                    "schema_version must be a positive integer",
                )
            )

        schema_ok = False
        if "schema" in item:
            payload_schema = item["schema"]
            if not isinstance(payload_schema, dict):
                findings.append(
                    _finding(
                        "unsupported_feature",
                        "contracts_events",
                        _location(rel, (*base, "schema")),
                        "Event payload schema must be a JSON Schema object",
                        feature="non_json_schema_payload",
                    )
                )
            else:
                schema_findings, schema_ok = _validate_json_schema(
                    payload_schema,
                    (*base, "schema"),
                    rel,
                )
                findings.extend(schema_findings)

        if (
            not missing
            and name_ok
            and isinstance(name, str)
            and role_ok
            and topic_ok
            and isinstance(topic, str)
            and key_ok
            and isinstance(key_value, str)
            and version_ok
            and isinstance(schema_version, int)
            and schema_ok
        ):
            events.append(
                EventSpec(
                    name=name,
                    role=role,
                    topic=topic,
                    key=key_value,
                    schema_version=schema_version,
                    payload_schema=item["schema"],
                )
            )
    return findings, events


def _validate_profile(
    spec_data: dict[str, Any] | None,
    golden: GoldenPathManifest,
    api_rel: str | None,
    operations: list[ApiOperation],
    events_rel: str | None,
    events: list[EventSpec],
) -> list[ValidationFinding]:
    findings: list[ValidationFinding] = []
    if spec_data is None:
        return findings
    requires_raw = spec_data.get("requires")
    if not isinstance(requires_raw, list):
        return findings
    allowed_capabilities = set(golden.golden_path_profile.capabilities)
    requires: list[str] = []
    for index, item in enumerate(requires_raw):
        if not isinstance(item, str):
            continue
        requires.append(item)
        if item not in allowed_capabilities:
            findings.append(
                _finding(
                    "unsupported_feature",
                    "golden_path_profile",
                    _location(_SPEC_FILE, ("requires", index)),
                    "Capability is not supported by the golden-path profile",
                    feature=item,
                )
            )
    required = set(requires)
    if "http_api" not in required:
        findings.append(
            _finding(
                "contract_inconsistency",
                "golden_path_profile",
                _location(_SPEC_FILE, ("requires",)),
                "http_api capability is required",
            )
        )
    elif api_rel is not None and not operations:
        findings.append(
            _finding(
                "contract_inconsistency",
                "golden_path_profile",
                _location(api_rel, ("paths",)),
                "http_api requires at least one GET/POST operation",
            )
        )
    if events_rel is not None:
        produced = [event.name for event in events if event.role == "produced"]
        consumed = [event.name for event in events if event.role == "consumed"]
        if produced and "kafka_producer" not in required:
            findings.append(
                _finding(
                    "contract_inconsistency",
                    "golden_path_profile",
                    _location(_SPEC_FILE, ("requires",)),
                    "kafka_producer capability is required when a produced event exists",
                )
            )
        if not produced and "kafka_producer" in required:
            findings.append(
                _finding(
                    "contract_inconsistency",
                    "golden_path_profile",
                    _location(_SPEC_FILE, ("requires",)),
                    "kafka_producer capability declared but no produced event exists",
                )
            )
        if consumed and "kafka_consumer" not in required:
            findings.append(
                _finding(
                    "contract_inconsistency",
                    "golden_path_profile",
                    _location(_SPEC_FILE, ("requires",)),
                    "kafka_consumer capability is required when a consumed event exists",
                )
            )
        if not consumed and "kafka_consumer" in required:
            findings.append(
                _finding(
                    "contract_inconsistency",
                    "golden_path_profile",
                    _location(_SPEC_FILE, ("requires",)),
                    "kafka_consumer capability declared but no consumed event exists",
                )
            )
        if not events:
            findings.append(
                _finding(
                    "contract_inconsistency",
                    "golden_path_profile",
                    _location(events_rel, ("events",)),
                    "At least one event is required",
                )
            )
    return findings


def _validate_dod(
    spec_data: dict[str, Any] | None,
    golden: GoldenPathManifest,
    events_ok: bool,
    events: list[EventSpec],
) -> tuple[list[ValidationFinding], list[HttpSmokeCheck | KafkaEventCheck]]:
    findings: list[ValidationFinding] = []
    normalized: list[HttpSmokeCheck | KafkaEventCheck] = []
    if spec_data is None:
        return findings, normalized
    raw_checks = spec_data.get("dod")
    if not isinstance(raw_checks, list):
        return findings, normalized
    allowed_methods = {method.upper() for method in golden.golden_path_profile.api_methods}
    event_names: set[str] | None = {event.name for event in events} if events_ok else None
    seen_ids: set[str] = set()
    prior_http_ids: set[str] = set()
    available_captures: set[str] = set()

    for index, item in enumerate(raw_checks):
        base: tuple[str | int, ...] = ("dod", index)
        if not isinstance(item, dict):
            findings.append(
                _finding(
                    "dod_invalid",
                    "dod_checks",
                    _location(_SPEC_FILE, base),
                    "DoD check must be a mapping",
                )
            )
            continue
        raw_id = item.get("id")
        if isinstance(raw_id, str) and raw_id:
            if raw_id in seen_ids:
                findings.append(
                    _finding(
                        "dod_invalid",
                        "dod_checks",
                        _location(_SPEC_FILE, (*base, "id")),
                        "DoD check ids must be unique",
                    )
                )
            seen_ids.add(raw_id)
        check_type = item.get("type")
        if check_type == "http_smoke":
            try:
                raw_smoke = _RawHttpSmoke.model_validate(item)
            except ValidationError as exc:
                findings.extend(
                    _pydantic_findings(
                        exc,
                        file=_SPEC_FILE,
                        rule_id="dod_checks",
                        code="dod_invalid",
                        prefix_parts=base,
                    )
                )
                continue
            method_upper = raw_smoke.method.upper()
            if method_upper not in allowed_methods:
                findings.append(
                    _finding(
                        "dod_invalid",
                        "dod_checks",
                        _location(_SPEC_FILE, (*base, "method")),
                        "DoD http_smoke method is not supported by the golden-path profile",
                    )
                )
            if not raw_smoke.path.startswith("/"):
                findings.append(
                    _finding(
                        "dod_invalid",
                        "dod_checks",
                        _location(_SPEC_FILE, (*base, "path")),
                        "DoD http_smoke path must start with '/'",
                    )
                )
            for name, capture_path in raw_smoke.capture.items():
                capture_parts: tuple[str | int, ...] = (*base, "capture", name)
                if not name.strip():
                    findings.append(
                        _finding(
                            "dod_invalid",
                            "dod_checks",
                            _location(_SPEC_FILE, capture_parts),
                            "Capture name must not be empty",
                        )
                    )
                if not (capture_path.startswith("$.") and len(capture_path) > 2):
                    findings.append(
                        _finding(
                            "dod_invalid",
                            "dod_checks",
                            _location(_SPEC_FILE, capture_parts),
                            "Capture JSONPath must start with '$.'",
                        )
                    )
            allowed_refs = {"run_marker", *available_captures}
            template_sources: list[tuple[Any, tuple[str | int, ...]]] = []
            if raw_smoke.request_body is not None:
                template_sources.append((raw_smoke.request_body, (*base, "request_body")))
            template_sources.append((raw_smoke.expect_json_fields, (*base, "expect_json_fields")))
            for value, source_parts in template_sources:
                for ref_name, ref_parts in _iter_templates(value, source_parts):
                    if ref_name not in allowed_refs:
                        findings.append(
                            _finding(
                                "dod_reference_error",
                                "dod_checks",
                                _location(_SPEC_FILE, ref_parts),
                                (
                                    "Template reference is not defined by run_marker "
                                    "or an earlier http_smoke capture"
                                ),
                            )
                        )
            available_captures.update(name for name in raw_smoke.capture if name.strip())
            prior_http_ids.add(raw_smoke.id)
            normalized.append(
                HttpSmokeCheck(
                    id=raw_smoke.id,
                    method=method_upper,
                    path=raw_smoke.path,
                    request_body=raw_smoke.request_body,
                    expect_status=raw_smoke.expect_status,
                    expect_json_fields=raw_smoke.expect_json_fields,
                    capture=raw_smoke.capture,
                )
            )
        elif check_type == "kafka_event":
            try:
                raw_event = _RawKafkaEvent.model_validate(item)
            except ValidationError as exc:
                findings.extend(
                    _pydantic_findings(
                        exc,
                        file=_SPEC_FILE,
                        rule_id="dod_checks",
                        code="dod_invalid",
                        prefix_parts=base,
                    )
                )
                continue
            if raw_event.after not in prior_http_ids:
                findings.append(
                    _finding(
                        "dod_reference_error",
                        "dod_checks",
                        _location(_SPEC_FILE, (*base, "after")),
                        "after must name an earlier http_smoke check",
                    )
                )
            if event_names is not None and raw_event.event not in event_names:
                findings.append(
                    _finding(
                        "dod_reference_error",
                        "dod_checks",
                        _location(_SPEC_FILE, (*base, "event")),
                        "Event is not declared in contracts/events.yaml",
                    )
                )
            allowed_refs = {"run_marker", *available_captures}
            template_sources = []
            if raw_event.key is not None:
                template_sources.append((raw_event.key, (*base, "key")))
            template_sources.append((raw_event.match, (*base, "match")))
            for value, source_parts in template_sources:
                for ref_name, ref_parts in _iter_templates(value, source_parts):
                    if ref_name not in allowed_refs:
                        findings.append(
                            _finding(
                                "dod_reference_error",
                                "dod_checks",
                                _location(_SPEC_FILE, ref_parts),
                                (
                                    "Template reference is not defined by run_marker "
                                    "or an earlier http_smoke capture"
                                ),
                            )
                        )
            normalized.append(
                KafkaEventCheck(
                    id=raw_event.id,
                    after=raw_event.after,
                    event=raw_event.event,
                    key=raw_event.key,
                    match=raw_event.match,
                    timeout_s=raw_event.timeout_s,
                )
            )
        else:
            findings.append(
                _finding(
                    "dod_invalid",
                    "dod_checks",
                    _location(_SPEC_FILE, (*base, "type")),
                    "DoD check type must be 'http_smoke' or 'kafka_event'",
                )
            )
    return findings, normalized


def _scan_sensitive_files(texts: dict[str, str]) -> list[ValidationFinding]:
    findings: list[ValidationFinding] = []
    seen: set[tuple[str, str, int]] = set()
    for rel in sorted(texts):
        text = texts[rel]
        if not text:
            continue
        for hit in scan_sensitive_text(text):
            key = (rel, hit.code, hit.line)
            if key in seen:
                continue
            seen.add(key)
            if hit.kind == "secret":
                message = "Secret-like value detected by static scan"
            else:
                message = "Private address detected by static scan"
            findings.append(
                _finding(
                    hit.code,
                    "sensitive_data_scan",
                    f"{rel}:line{hit.line}",
                    message,
                )
            )
    return findings


def _raw_spec_digest(texts: dict[str, str]) -> str:
    parts: dict[str, Any] = {}
    for rel in sorted(texts):
        text = texts[rel]
        try:
            parsed = yaml.safe_load(text)
        except yaml.YAMLError:
            parsed = None
        if parsed is None:
            parts[rel] = {"__raw__": text}
            continue
        try:
            canonical_sha256(parsed)
        except TypeError, ValueError:
            parts[rel] = {"__raw__": text}
        else:
            parts[rel] = parsed
    return canonical_sha256(parts)


def run_deterministic_validation(
    spec_dir: Path,
    manifest: GoldenPathManifest | None = None,
) -> DeterministicValidation:
    """Runs read-only deterministic validation over one spec folder."""

    golden = manifest if manifest is not None else load_template_manifest()
    spec_dir = Path(spec_dir)
    findings: list[ValidationFinding] = []
    texts: dict[str, str] = {}

    spec_text = _read_text(spec_dir / _SPEC_FILE)
    spec_data: dict[str, Any] | None = None
    raw_spec: _RawSpecFile | None = None
    if spec_text is None:
        findings.append(
            _finding(
                "spec_schema_error",
                "spec_schema",
                _SPEC_FILE,
                "spec.yaml not found or unreadable",
            )
        )
    else:
        texts[_SPEC_FILE] = spec_text
        try:
            loaded = yaml.safe_load(spec_text)
        except yaml.YAMLError as exc:
            findings.append(
                _finding(
                    "spec_schema_error",
                    "spec_schema",
                    _SPEC_FILE,
                    _yaml_error_message(exc),
                )
            )
        else:
            if not isinstance(loaded, dict):
                findings.append(
                    _finding(
                        "spec_schema_error",
                        "spec_schema",
                        _SPEC_FILE,
                        "spec.yaml must be a mapping",
                    )
                )
            else:
                spec_data = loaded
                try:
                    raw_spec = _RawSpecFile.model_validate(loaded)
                except ValidationError as exc:
                    findings.extend(
                        _pydantic_findings(
                            exc,
                            file=_SPEC_FILE,
                            rule_id="spec_schema",
                            code="spec_schema_error",
                        )
                    )

    api_rel: str | None = None
    events_rel: str | None = None
    api_path: Path | None = None
    events_path: Path | None = None
    api_resolution_failed = False
    events_resolution_failed = False
    if spec_data is not None:
        contracts_raw = spec_data.get("contracts")
        if isinstance(contracts_raw, dict):
            raw_api = contracts_raw.get("api")
            raw_events = contracts_raw.get("events")
            if isinstance(raw_api, str) and raw_api == _CANONICAL_CONTRACT_PATHS["api"]:
                resolved = _resolve_contract_path(spec_dir, raw_api)
                if resolved is not None:
                    api_rel = raw_api
                    api_path = resolved
                else:
                    api_resolution_failed = True
                    findings.append(
                        _finding(
                            "contract_parse_error",
                            "contracts_api",
                            _location(_SPEC_FILE, ("contracts", "api")),
                            "API contract path cannot be resolved inside the spec folder",
                        )
                    )
            if isinstance(raw_events, str) and raw_events == _CANONICAL_CONTRACT_PATHS["events"]:
                resolved = _resolve_contract_path(spec_dir, raw_events)
                if resolved is not None:
                    events_rel = raw_events
                    events_path = resolved
                else:
                    events_resolution_failed = True
                    findings.append(
                        _finding(
                            "contract_parse_error",
                            "contracts_events",
                            _location(_SPEC_FILE, ("contracts", "events")),
                            "Events contract path cannot be resolved inside the spec folder",
                        )
                    )

    allowed_methods = {method.lower() for method in golden.golden_path_profile.api_methods}
    api_findings: list[ValidationFinding] = []
    operations: list[ApiOperation] = []
    openapi_info: dict[str, str] | None = None
    if api_rel is not None and api_path is not None:
        api_findings, operations, openapi_info = _validate_openapi(
            api_path, api_rel, allowed_methods, texts
        )
        findings.extend(api_findings)

    events_findings: list[ValidationFinding] = []
    events: list[EventSpec] = []
    if events_rel is not None and events_path is not None:
        events_findings, events = _validate_events(events_path, events_rel, texts)
        findings.extend(events_findings)

    if api_resolution_failed or events_resolution_failed:
        profile_findings: list[ValidationFinding] = []
        dod_findings: list[ValidationFinding] = []
        normalized_dod: list[HttpSmokeCheck | KafkaEventCheck] = []
    else:
        api_ok = not api_findings
        events_ok = not events_findings
        profile_findings = _validate_profile(
            spec_data,
            golden,
            api_rel if api_ok else None,
            operations if api_ok else [],
            events_rel if events_ok else None,
            events if events_ok else [],
        )
        findings.extend(profile_findings)

        events_available = events_path is not None and events_ok
        dod_findings, normalized_dod = _validate_dod(
            spec_data,
            golden,
            events_available,
            events if events_available else [],
        )
        findings.extend(dod_findings)

    findings.extend(_scan_sensitive_files(texts))

    checks = [
        CheckResult(
            rule_id=rule_id,
            status="fail" if any(item.rule_id == rule_id for item in findings) else "pass",
        )
        for rule_id in RULE_IDS
    ]

    if findings:
        return DeterministicValidation(
            spec=None,
            checks=checks,
            errors=findings,
            warnings=[],
            spec_digest=_raw_spec_digest(texts),
        )

    assert raw_spec is not None
    normalized = NormalizedSpec(
        api_version=raw_spec.api_version,
        service_name=raw_spec.service.name,
        purpose=raw_spec.purpose,
        requires=list(raw_spec.requires),
        api=sorted(operations, key=lambda op: (op.path, op.method)),
        events=sorted(events, key=lambda event: event.name),
        dod=normalized_dod,
        openapi_info=openapi_info,
    )
    digest = compute_spec_digest(normalized)
    normalized = normalized.model_copy(update={"spec_digest": digest})
    return DeterministicValidation(
        spec=normalized,
        checks=checks,
        errors=[],
        warnings=[],
        spec_digest=digest,
    )
