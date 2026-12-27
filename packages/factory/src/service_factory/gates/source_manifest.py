"""Canonical workspace source manifest and volatile-path filtering shared by gates."""

from __future__ import annotations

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


def canonical_source_digest(workspace: Path) -> str:
    """Returns the prefixed SHA-256 digest of the canonical workspace source manifest."""

    return canonical_sha256(canonical_source_manifest(workspace))


__all__ = [
    "canonical_source_digest",
    "canonical_source_manifest",
    "is_volatile_source_path",
]
