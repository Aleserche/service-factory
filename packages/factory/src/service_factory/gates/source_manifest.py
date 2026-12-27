"""Canonical workspace source manifest and volatile-path filtering shared by gates."""

from __future__ import annotations

import os
from pathlib import Path

from factory_harness.digests import canonical_sha256, sha256_bytes

_VOLATILE_DIRS = frozenset(
    {
        ".venv",
        "__pycache__",
        ".pytest_cache",
        ".ruff_cache",
        ".mypy_cache",
        "dist",
        "build",
        "htmlcov",
        ".factory",
    }
)
_VOLATILE_FILES = frozenset(
    {
        ".coverage",
        "coverage.xml",
        "report.json",
        "report.md",
    }
)


def is_volatile_source_path(relative_path: str) -> bool:
    """Returns whether a workspace-relative POSIX path is generated or volatile."""

    parts = relative_path.split("/")
    for component in parts[:-1]:
        if component in _VOLATILE_DIRS or component.endswith(".egg-info"):
            return True
    if parts[-1] in _VOLATILE_DIRS:
        return True
    name = parts[-1]
    if name in _VOLATILE_FILES:
        return True
    if name.endswith((".pyc", ".pyo")):
        return True
    if name.startswith("junit") and name.endswith(".xml"):
        return True
    if name.startswith("test-results") and name.endswith(".xml"):
        return True
    return False


def canonical_source_manifest(workspace: Path) -> dict[str, str]:
    """Returns sorted relative source paths mapped to content SHA-256 digests."""

    manifest: dict[str, str] = {}
    if not workspace.is_dir():
        return manifest
    for path in sorted(workspace.rglob("*")):
        if path.is_symlink() or not path.is_file():
            continue
        relative = path.relative_to(workspace).as_posix()
        if is_volatile_source_path(relative):
            continue
        manifest[relative] = sha256_bytes(path.read_bytes())
    return manifest


def scan_non_volatile_source_symlinks(workspace: Path) -> tuple[list[str], bool]:
    """Returns (sorted symlink paths, complete) without following/reading targets.

    Any OSError from the root check, directory enumeration or entry inspection
    marks the scan incomplete while preserving paths found before the error.
    """

    found: list[str] = []
    complete = True
    try:
        if not workspace.is_dir():
            return found, False
    except OSError:
        return found, False
    stack: list[tuple[Path, str]] = [(workspace, "")]
    while stack:
        directory, prefix = stack.pop()
        try:
            with os.scandir(directory) as iterator:
                entries = sorted(iterator, key=lambda entry: entry.name)
        except OSError:
            complete = False
            continue
        for entry in entries:
            relative = f"{prefix}/{entry.name}" if prefix else entry.name
            try:
                is_symlink = entry.is_symlink()
            except OSError:
                complete = False
                continue
            if is_symlink:
                if not is_volatile_source_path(relative):
                    found.append(relative)
                continue
            if is_volatile_source_path(f"{relative}/placeholder"):
                continue
            try:
                is_directory = entry.is_dir(follow_symlinks=False)
            except OSError:
                complete = False
                is_directory = False
            if is_directory:
                stack.append((Path(entry.path), relative))
    return sorted(found), complete


def non_volatile_source_symlink_paths(workspace: Path) -> list[str]:
    """Lists non-volatile workspace symlink paths without following or reading targets."""

    paths, _complete = scan_non_volatile_source_symlinks(workspace)
    return paths


def canonical_source_digest(workspace: Path) -> str:
    """Returns the prefixed SHA-256 digest of the reporter-compatible source manifest."""

    return canonical_sha256(canonical_source_manifest(workspace))


__all__ = [
    "canonical_source_digest",
    "canonical_source_manifest",
    "is_volatile_source_path",
    "non_volatile_source_symlink_paths",
    "scan_non_volatile_source_symlinks",
]
