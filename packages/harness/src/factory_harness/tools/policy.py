"""Workspace protection policy and protected-file integrity helpers."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from factory_harness.digests import sha256_bytes

PROTECTED_MANIFEST_REL = ".factory/protected_manifest.json"
_REL_PATH_RE = re.compile(r"^[^/][^\\]*$")


class FileDigest(BaseModel):
    """Relative workspace path and its SHA-256 digest."""

    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1)
    sha256: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")

    @field_validator("path")
    @classmethod
    def _safe_relative_path(cls, value: str) -> str:
        if not _REL_PATH_RE.fullmatch(value):
            raise ValueError("path must be a relative POSIX path")
        if "\\" in value or "\x00" in value:
            raise ValueError("path must not contain backslashes or NUL bytes")
        parts = value.split("/")
        if any(part in {"", ".", ".."} for part in parts):
            raise ValueError("path must not contain empty, '.' or '..' segments")
        return value


class WorkspacePolicy(BaseModel):
    """Protected/writable path policy recorded inside a run workspace."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["1"] = "1"
    service_name: str = Field(min_length=1)
    package: str = Field(min_length=1)
    template_version: str = Field(min_length=1)
    template_manifest_digest: str = Field(min_length=1)
    writable_globs: list[str] = Field(min_length=1)
    protected_files: list[FileDigest] = Field(default_factory=list)

    @field_validator("writable_globs")
    @classmethod
    def _non_empty_globs(cls, value: list[str]) -> list[str]:
        if any(not item.strip() for item in value):
            raise ValueError("writable_globs entries must be non-empty")
        return value


def load_workspace_policy(workspace: str | Path) -> WorkspacePolicy:
    """Loads the protected manifest recorded inside a rendered workspace."""

    path = Path(workspace) / PROTECTED_MANIFEST_REL
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(
            f"workspace policy not found or unreadable: {PROTECTED_MANIFEST_REL}"
        ) from exc
    return WorkspacePolicy.model_validate(raw)


def protected_file_map(policy: WorkspacePolicy) -> dict[str, str]:
    """Returns protected relative path -> recorded SHA-256 digest."""

    return {entry.path: entry.sha256 for entry in policy.protected_files}


def file_sha256(path: str | Path) -> str:
    """Returns the prefixed SHA-256 digest of a file's raw bytes."""

    return sha256_bytes(Path(path).read_bytes())


def _has_symlink_component(workspace: Path, relative: str) -> bool:
    current = workspace
    for segment in relative.split("/"):
        current = current / segment
        if current.is_symlink():
            return True
    return False


def check_protected_files(workspace: str | Path, policy: WorkspacePolicy) -> list[str]:
    """Returns human-readable violations for missing or modified protected files."""

    root = Path(workspace).resolve()
    violations: list[str] = []
    for entry in policy.protected_files:
        candidate = root / entry.path
        try:
            if not candidate.resolve(strict=False).is_relative_to(root):
                violations.append(f"{entry.path}: path escapes workspace")
                continue
        except OSError:
            violations.append(f"{entry.path}: path cannot be resolved")
            continue
        if _has_symlink_component(root, entry.path):
            violations.append(f"{entry.path}: symlink is not allowed")
            continue
        if not candidate.is_file():
            violations.append(f"{entry.path}: missing")
            continue
        try:
            actual = file_sha256(candidate)
        except OSError:
            violations.append(f"{entry.path}: unreadable")
            continue
        if actual != entry.sha256:
            violations.append(f"{entry.path}: digest changed")
    return violations


def paths_in_workspace(workspace: str | Path, policy: WorkspacePolicy) -> list[str]:
    """Returns sorted non-hidden workspace file paths (excluding internal metadata)."""

    root = Path(workspace).resolve()
    files: list[str] = []
    for current_root, dirnames, filenames in os.walk(root, followlinks=False):
        current = Path(current_root)
        filtered: list[str] = []
        for name in sorted(dirnames):
            candidate = current / name
            if candidate.is_symlink():
                continue
            relative = candidate.relative_to(root).as_posix()
            if relative == ".factory" or relative.startswith(".factory/"):
                continue
            filtered.append(name)
        dirnames[:] = filtered
        for filename in sorted(filenames):
            candidate = current / filename
            if candidate.is_symlink() or not candidate.is_file():
                continue
            relative = candidate.relative_to(root).as_posix()
            if relative == ".factory" or relative.startswith(".factory/"):
                continue
            files.append(relative)
    return sorted(set(files))


__all__ = [
    "PROTECTED_MANIFEST_REL",
    "FileDigest",
    "WorkspacePolicy",
    "check_protected_files",
    "file_sha256",
    "load_workspace_policy",
    "paths_in_workspace",
    "protected_file_map",
]
