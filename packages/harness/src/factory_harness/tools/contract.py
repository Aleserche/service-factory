"""Tool contract, structured errors, registry and deterministic input validation."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from jsonschema import Draft202012Validator

from factory_harness.tools.policy import WorkspacePolicy


class ToolError(RuntimeError):
    """Structured, non-fatal tool failure returned to the model."""

    error_code = "tool_failed"

    def __init__(self, message: str, *, error_code: str | None = None) -> None:
        if error_code is not None:
            self.error_code = error_code
        super().__init__(message)

    def to_result(self) -> dict[str, Any]:
        return {"ok": False, "error": {"code": self.error_code, "message": str(self)}}


class ToolNotAllowedError(ToolError):
    """Raised when a tool is not registered or not allowed for the active stage."""

    error_code = "tool_not_allowed"


class ToolInputError(ToolError):
    """Raised when tool arguments do not match the registered JSON Schema."""

    error_code = "tool_input_invalid"


class PathConfinementError(ToolError):
    """Raised when a path escapes the workspace, is a symlink, or is not writable."""

    error_code = "path_rejected"


class ProtectedFileViolation(ToolError):
    """Raised when a write would modify a protected template-owned file."""

    error_code = "protected_file_violation"


class ToolExecutionError(ToolError):
    """Raised when an allowed tool fails while executing its operation."""

    error_code = "tool_failed"


@dataclass(frozen=True)
class ToolContext:
    """Runtime context passed to every tool handler."""

    run_id: str
    stage: str
    workspace: Path
    policy: WorkspacePolicy
    call_sequence: int = 0


ToolHandler = Callable[[ToolContext, dict[str, Any]], Any]
SideEffectClass = Literal["read_only", "side_effectful"]


@dataclass(frozen=True)
class ToolSpec:
    """Declarative contract for one model-callable tool."""

    name: str
    description: str
    input_schema: dict[str, Any]
    side_effect_class: SideEffectClass
    idempotency_required: bool
    reconcile_required: bool
    allowed_stages: frozenset[str]
    handler: ToolHandler

    def __post_init__(self) -> None:
        if not self.name or not self.name.strip():
            raise ValueError("tool name must not be blank")
        if not self.description.strip():
            raise ValueError("tool description must not be blank")
        if not isinstance(self.input_schema, dict) or self.input_schema.get("type") != "object":
            raise ValueError(f"tool {self.name!r} input_schema must be an object schema")
        if not self.allowed_stages:
            raise ValueError(f"tool {self.name!r} must declare allowed stages")
        if any(not stage.strip() for stage in self.allowed_stages):
            raise ValueError(f"tool {self.name!r} allowed_stages must be non-empty")

    def to_openai_schema(self) -> dict[str, Any]:
        """Returns the tool schema in OpenAI chat-completions tools format."""

        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.input_schema,
            },
        }


@dataclass
class ToolRegistry:
    """Registry of every tool a stage model may call; enforces allowlists in code."""

    _specs: dict[str, ToolSpec] = field(default_factory=dict)

    def register(self, spec: ToolSpec) -> None:
        if spec.name in self._specs:
            raise ValueError(f"tool already registered: {spec.name}")
        self._specs[spec.name] = spec

    def get(self, name: str) -> ToolSpec:
        spec = self._specs.get(name)
        if spec is None:
            raise ToolNotAllowedError(f"tool is not registered: {name}")
        return spec

    def names(self) -> tuple[str, ...]:
        return tuple(sorted(self._specs))

    def spec_for_stage(self, name: str, stage: str) -> ToolSpec:
        spec = self.get(name)
        if stage not in spec.allowed_stages:
            raise ToolNotAllowedError(f"tool {name!r} is not allowed in stage {stage!r}")
        return spec

    def openai_schemas_for_stage(
        self, stage: str, allowlist: Iterable[str]
    ) -> list[dict[str, Any]]:
        """Returns OpenAI tool schemas for allowlisted tools valid for this stage."""

        schemas: list[dict[str, Any]] = []
        for name in allowlist:
            spec = self.spec_for_stage(name, stage)
            schemas.append(spec.to_openai_schema())
        return schemas

    def validate_call(
        self,
        *,
        stage: str,
        allowlist: Iterable[str],
        name: str,
        arguments: Any,
    ) -> ToolSpec:
        """Validates stage allowlist, registration and JSON Schema arguments."""

        allowed = set(allowlist)
        if name not in allowed:
            raise ToolNotAllowedError(f"tool {name!r} is not in the stage allowlist")
        spec = self.spec_for_stage(name, stage)
        if not isinstance(arguments, dict):
            raise ToolInputError(f"arguments for {name!r} must be a JSON object")
        validator = Draft202012Validator(spec.input_schema)
        errors = sorted(validator.iter_errors(arguments), key=lambda error: list(error.path))
        if errors:
            error = errors[0]
            location = ".".join(str(part) for part in error.path) or "arguments"
            raise ToolInputError(f"invalid {name} input at {location}: {error.message}")
        return spec


__all__ = [
    "PathConfinementError",
    "ProtectedFileViolation",
    "SideEffectClass",
    "ToolContext",
    "ToolError",
    "ToolExecutionError",
    "ToolHandler",
    "ToolInputError",
    "ToolNotAllowedError",
    "ToolRegistry",
    "ToolSpec",
]
