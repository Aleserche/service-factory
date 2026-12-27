"""Per-gate input identity digests covering workspace, definition, env and runtime."""

from __future__ import annotations

import importlib.metadata
import platform
import sys
from pathlib import Path
from typing import Any

from factory_harness.digests import canonical_sha256
from factory_harness.version import FACTORY_VERSION

from service_factory.gates.source_manifest import (
    canonical_source_digest,
    scan_non_volatile_source_symlinks,
)

_INPUT_IDENTITY_SCHEMA_VERSION = "1"
_RUNTIME_PACKAGES: tuple[str, ...] = ("ruff", "ty", "pytest")


def _package_version(name: str) -> str:
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return ""


def _runtime_identity() -> dict[str, Any]:
    return {
        "factory_version": FACTORY_VERSION,
        "python_executable": sys.executable,
        "python_version": platform.python_version(),
        "packages": {name: _package_version(name) for name in _RUNTIME_PACKAGES},
    }


def gate_input_digest(
    *,
    workspace: Path,
    gate_id: str,
    gate_definition: dict[str, Any],
    environment: dict[str, str],
    source_symlink_paths: list[str] | None = None,
    source_scan_complete: bool = True,
) -> str:
    """Returns the prefixed canonical digest of one gate's complete input identity."""

    if source_symlink_paths is None:
        symlink_paths, scan_complete = scan_non_volatile_source_symlinks(workspace)
        source_scan_complete = source_scan_complete and scan_complete
    else:
        symlink_paths = source_symlink_paths

    document: dict[str, Any] = {
        "schema_version": _INPUT_IDENTITY_SCHEMA_VERSION,
        "gate_id": gate_id,
        "source_digest": canonical_source_digest(workspace),
        "source_symlink_scan_complete": source_scan_complete,
        "gate_definition": gate_definition,
        "environment_digest": canonical_sha256(environment),
        "runtime": _runtime_identity(),
    }
    if symlink_paths:
        document["source_symlink_paths"] = sorted(symlink_paths)
    return canonical_sha256(document)


__all__ = ["gate_input_digest"]
