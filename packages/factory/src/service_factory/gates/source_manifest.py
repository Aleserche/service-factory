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
        if not path.is_file() or path.is_symlink():
            continue
        relative = path.relative_to(workspace).as_posix()
        if is_volatile_source_path(relative):
            continue
        manifest[relative] = sha256_bytes(path.read_bytes())
    return manifest


def _safe_readlink(path: Path) -> str:
    try:
        return os.readlink(path)
    except OSError, RuntimeError, ValueError:
        return ""


def _safe_resolve(path: Path) -> Path | None:
    try:
        return path.resolve(strict=False)
    except OSError, RuntimeError, ValueError:
        return None


def _symlink_entry_digest(path: Path, seen: frozenset[Path]) -> str:
    link_target = _safe_readlink(path)
    resolved = _safe_resolve(path)
    if resolved is None:
        resolved_text = ""
        content = "unresolved"
    else:
        resolved_text = resolved.as_posix()
        try:
            if resolved.is_file():
                content = sha256_bytes(resolved.read_bytes())
            elif resolved.is_dir():
                content = _directory_tree_digest(resolved, seen)
            else:
                content = "missing"
        except OSError, RuntimeError, ValueError:
            content = "unreadable"
    return canonical_sha256(
        {
            "target": link_target,
            "resolved": resolved_text,
            "content": content,
        }
    )


def _directory_tree_digest(directory: Path, seen: frozenset[Path] = frozenset()) -> str:
    resolved_dir = _safe_resolve(directory)
    if resolved_dir is None:
        return "unresolved"
    if resolved_dir in seen:
        return "cycle"
    seen = seen | {resolved_dir}
    manifest: dict[str, str] = {}
    try:
        for root, dirnames, filenames in os.walk(resolved_dir, followlinks=False):
            dirnames.sort()
            filenames.sort()
            root_path = Path(root)
            for name in [*dirnames, *filenames]:
                path = root_path / name
                relative = path.relative_to(resolved_dir).as_posix()
                if path.is_symlink():
                    manifest[relative] = _symlink_entry_digest(path, seen)
                elif path.is_file():
                    try:
                        manifest[relative] = sha256_bytes(path.read_bytes())
                    except OSError, RuntimeError, ValueError:
                        manifest[relative] = "unreadable"
                elif path.is_dir():
                    continue
                else:
                    manifest[relative] = "other"
    except OSError, RuntimeError, ValueError:
        return "unreadable"
    return canonical_sha256(manifest)


def _non_volatile_symlink_manifest(workspace: Path) -> dict[str, str]:
    entries: dict[str, str] = {}
    if not workspace.is_dir():
        return entries
    for path in sorted(workspace.rglob("*")):
        if not path.is_symlink():
            continue
        try:
            relative = path.relative_to(workspace).as_posix()
        except ValueError:
            continue
        if is_volatile_source_path(relative):
            continue
        entries[relative] = _symlink_entry_digest(path, frozenset())
    return entries


def canonical_source_digest(workspace: Path) -> str:
    """Returns the prefixed SHA-256 digest of the canonical workspace source inputs.

    The reporter's source manifest keeps skipping symlinks. For gate identity,
    non-volatile symlinks additionally contribute their link target, resolved
    path and resolved content (or directory tree) digest so linked inputs cannot
    change without invalidating reuse.
    """

    manifest = canonical_source_manifest(workspace)
    symlinks = _non_volatile_symlink_manifest(workspace)
    if not symlinks:
        return canonical_sha256(manifest)
    return canonical_sha256({"files": manifest, "symlinks": symlinks})


__all__ = [
    "canonical_source_digest",
    "canonical_source_manifest",
    "is_volatile_source_path",
]
