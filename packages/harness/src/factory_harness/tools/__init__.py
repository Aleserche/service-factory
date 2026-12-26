"""Tool-contract registry, workspace confinement and ledger executor."""

from factory_harness.tools.contract import (
    PathConfinementError,
    ProtectedFileViolation,
    ToolContext,
    ToolError,
    ToolExecutionError,
    ToolInputError,
    ToolNotAllowedError,
    ToolRegistry,
    ToolSpec,
)
from factory_harness.tools.executor import ToolExecutor
from factory_harness.tools.policy import (
    PROTECTED_MANIFEST_REL,
    FileDigest,
    WorkspacePolicy,
    check_protected_files,
    file_sha256,
    load_workspace_policy,
    paths_in_workspace,
    protected_file_map,
)
from factory_harness.tools.workspace import (
    build_workspace_tool_registry,
    is_writable_path,
    normalize_workspace_path,
    verify_protected_files,
)

__all__ = [
    "FileDigest",
    "PROTECTED_MANIFEST_REL",
    "PathConfinementError",
    "ProtectedFileViolation",
    "ToolContext",
    "ToolError",
    "ToolExecutionError",
    "ToolExecutor",
    "ToolInputError",
    "ToolNotAllowedError",
    "ToolRegistry",
    "ToolSpec",
    "WorkspacePolicy",
    "build_workspace_tool_registry",
    "check_protected_files",
    "file_sha256",
    "is_writable_path",
    "load_workspace_policy",
    "normalize_workspace_path",
    "paths_in_workspace",
    "protected_file_map",
    "verify_protected_files",
]
