"""Confined workspace file tools available to builder and repair models."""

from __future__ import annotations

import os
import re
from pathlib import Path, PurePosixPath
from typing import Any

from factory_harness.digests import sha256_bytes
from factory_harness.tools.contract import (
    PathConfinementError,
    ProtectedFileViolation,
    ToolContext,
    ToolExecutionError,
    ToolRegistry,
    ToolSpec,
)
from factory_harness.tools.policy import WorkspacePolicy, paths_in_workspace, protected_file_map

WritableGlob = str
_INTERNAL_PREFIX = ".factory"


def _glob_to_regex(pattern: str) -> re.Pattern[str]:
    escaped = re.escape(pattern)
    escaped = escaped.replace(r"\*\*", ".*").replace(r"\*", "[^/]*").replace(r"\?", "[^/]")
    return re.compile(f"^{escaped}$")


def normalize_workspace_path(workspace: str | Path, raw_path: str) -> tuple[str, Path]:
    """Validates and resolves a relative workspace path, rejecting escapes and symlinks."""

    if not isinstance(raw_path, str) or not raw_path or not raw_path.strip():
        raise PathConfinementError("path must be a non-empty string")
    if raw_path != raw_path.strip():
        raise PathConfinementError("path must not contain leading or trailing whitespace")
    if "\x00" in raw_path or "\\" in raw_path:
        raise PathConfinementError("path must use POSIX separators without NUL bytes")
    if raw_path.startswith("/") or PurePosixPath(raw_path).is_absolute():
        raise PathConfinementError("absolute paths are not allowed")
    segments = raw_path.split("/")
    if any(segment in {"", ".", ".."} for segment in segments):
        raise PathConfinementError("path traversal or non-canonical segments are not allowed")
    root = Path(workspace).resolve()
    current = root
    for segment in segments:
        current = current / segment
        if current.is_symlink():
            raise PathConfinementError("symlink paths are not allowed")
    candidate = root.joinpath(*segments)
    try:
        resolved_candidate = candidate.resolve(strict=False)
    except OSError as exc:
        raise PathConfinementError("path cannot be resolved") from exc
    if not resolved_candidate.is_relative_to(root):
        raise PathConfinementError("path escapes the run workspace")
    return "/".join(segments), candidate


def is_writable_path(relative_path: str, policy: WorkspacePolicy) -> bool:
    """Checks a relative path against the policy writable globs."""

    return any(
        _glob_to_regex(pattern).fullmatch(relative_path) for pattern in policy.writable_globs
    )


def _reject_internal_path(relative_path: str) -> None:
    if relative_path == _INTERNAL_PREFIX or relative_path.startswith(f"{_INTERNAL_PREFIX}/"):
        raise PathConfinementError("internal factory metadata is not accessible to tools")


def list_files(ctx: ToolContext, arguments: dict[str, Any]) -> dict[str, Any]:
    """Lists files under the workspace (or an optional subdirectory)."""

    requested = arguments.get("path")
    base = ""
    base_path = ctx.workspace.resolve()
    if requested is not None:
        base, base_path = normalize_workspace_path(ctx.workspace, str(requested))
        _reject_internal_path(base)
        if not base_path.is_dir():
            raise ToolExecutionError(f"directory not found: {base}")
    files = paths_in_workspace(ctx.workspace, ctx.policy)
    if base:
        prefix = f"{base}/"
        files = [path for path in files if path == base or path.startswith(prefix)]
    return {"files": files}


def read_file(ctx: ToolContext, arguments: dict[str, Any]) -> dict[str, Any]:
    """Reads a UTF-8 text file inside the workspace."""

    relative, path = normalize_workspace_path(ctx.workspace, str(arguments["path"]))
    _reject_internal_path(relative)
    if not path.is_file():
        raise ToolExecutionError(f"file not found: {relative}")
    try:
        data = path.read_bytes()
        content = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ToolExecutionError(f"file is not valid UTF-8: {relative}") from exc
    except OSError as exc:
        raise ToolExecutionError(f"file cannot be read: {relative}") from exc
    return {"path": relative, "content": content, "sha256": sha256_bytes(data)}


def write_file(ctx: ToolContext, arguments: dict[str, Any]) -> dict[str, Any]:
    """Writes a model-writable file atomically; protected paths are fatal violations."""

    relative, path = normalize_workspace_path(ctx.workspace, str(arguments["path"]))
    _reject_internal_path(relative)
    protected = protected_file_map(ctx.policy)
    if relative in protected:
        raise ProtectedFileViolation(f"protected template file cannot be modified: {relative}")
    if not is_writable_path(relative, ctx.policy):
        raise PathConfinementError(f"path is outside the model-writable allowlist: {relative}")
    content = arguments["content"]
    if not isinstance(content, str):
        raise PathConfinementError("content must be a string")
    if path.exists() and path.is_dir():
        raise PathConfinementError(f"target path is a directory: {relative}")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        data = content.encode("utf-8")
        tmp_path = path.with_name(f".{path.name}.tmp-{ctx.call_sequence}")
        tmp_path.write_bytes(data)
        os.replace(tmp_path, path)
    except OSError as exc:
        raise ToolExecutionError(f"file cannot be written: {relative}") from exc
    return {"path": relative, "sha256": sha256_bytes(data), "bytes": len(data)}


def finish_stage(ctx: ToolContext, arguments: dict[str, Any]) -> dict[str, Any]:
    """Signals that the model has completed the active stage."""

    return {"status": "finished", "summary": str(arguments["summary"])}


def build_workspace_tool_registry() -> ToolRegistry:
    """Builds the only tool set exposed to builder and repair models."""

    stages = frozenset({"builder", "verifier_repair"})
    registry = ToolRegistry()
    registry.register(
        ToolSpec(
            name="list_files",
            description="List workspace files, optionally under one relative directory.",
            input_schema={
                "type": "object",
                "properties": {"path": {"type": "string", "minLength": 1}},
                "additionalProperties": False,
            },
            side_effect_class="read_only",
            idempotency_required=False,
            reconcile_required=False,
            allowed_stages=stages,
            handler=list_files,
        )
    )
    registry.register(
        ToolSpec(
            name="read_file",
            description="Read a UTF-8 text file from the workspace.",
            input_schema={
                "type": "object",
                "required": ["path"],
                "properties": {"path": {"type": "string", "minLength": 1}},
                "additionalProperties": False,
            },
            side_effect_class="read_only",
            idempotency_required=False,
            reconcile_required=False,
            allowed_stages=stages,
            handler=read_file,
        )
    )
    registry.register(
        ToolSpec(
            name="write_file",
            description="Atomically write a UTF-8 text file in the model-writable allowlist.",
            input_schema={
                "type": "object",
                "required": ["path", "content"],
                "properties": {
                    "path": {"type": "string", "minLength": 1},
                    "content": {"type": "string"},
                },
                "additionalProperties": False,
            },
            side_effect_class="side_effectful",
            idempotency_required=True,
            reconcile_required=True,
            allowed_stages=stages,
            handler=write_file,
        )
    )
    registry.register(
        ToolSpec(
            name="finish_stage",
            description="Finish the current stage with a short summary.",
            input_schema={
                "type": "object",
                "required": ["summary"],
                "properties": {"summary": {"type": "string", "minLength": 1}},
                "additionalProperties": False,
            },
            side_effect_class="read_only",
            idempotency_required=False,
            reconcile_required=False,
            allowed_stages=stages,
            handler=finish_stage,
        )
    )
    return registry


def verify_protected_files(workspace: str | Path, policy: WorkspacePolicy) -> None:
    """Raises ProtectedFileViolation if any protected template file changed."""

    from factory_harness.tools.policy import check_protected_files

    violations = check_protected_files(workspace, policy)
    if violations:
        raise ProtectedFileViolation(
            "protected template integrity failed: " + "; ".join(violations)
        )


__all__ = [
    "build_workspace_tool_registry",
    "finish_stage",
    "is_writable_path",
    "list_files",
    "normalize_workspace_path",
    "read_file",
    "verify_protected_files",
    "write_file",
]
