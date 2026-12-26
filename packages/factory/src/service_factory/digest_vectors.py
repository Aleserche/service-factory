"""Golden canonical digest vector verification for baseline fixtures."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from factory_harness.digests import canonical_sha256

from service_factory.golden_path.manifest import (
    load_template_manifest,
    template_manifest_digest,
)
from service_factory.spec.deterministic import run_deterministic_validation

_MANIFEST_FIXTURE = "packages/factory/src/service_factory/golden_path/template_manifest.json"


def _default_project_root() -> Path:
    return Path(__file__).resolve().parents[4]


def _vectors_file(vectors_root: Path | None, project_root: Path) -> Path:
    if vectors_root is None:
        return project_root / "contracts" / "digest-vectors" / "pingpong.json"
    root = Path(vectors_root)
    if root.is_file():
        return root
    candidate = root / "pingpong.json"
    if candidate.is_file():
        return candidate
    nested = root / "contracts" / "digest-vectors" / "pingpong.json"
    if nested.is_file():
        return nested
    return candidate


def _load_json_fixture(project_root: Path, fixture: str) -> Any:
    path_part, _, fragment = fixture.partition("#")
    value = json.loads((project_root / path_part).read_text(encoding="utf-8"))
    if fragment:
        for segment in fragment.split("."):
            if not isinstance(value, dict) or segment not in value:
                raise ValueError(f"fixture fragment not found: {fixture}")
            value = value[segment]
    return value


def _compute_vector(
    name: str,
    fixture: str,
    *,
    project_root: Path,
) -> str:
    manifest_path = project_root / _MANIFEST_FIXTURE
    manifest = load_template_manifest(manifest_path) if manifest_path.is_file() else None
    if name == "spec_digest":
        result = run_deterministic_validation(project_root / fixture, manifest)
        return result.spec_digest
    if name == "plan_digest":
        return canonical_sha256(_load_json_fixture(project_root, fixture))
    if name == "dod_digest":
        return canonical_sha256(_load_json_fixture(project_root, fixture))
    if name == "template_manifest_digest":
        loaded = load_template_manifest(project_root / fixture)
        return template_manifest_digest(loaded)
    raise ValueError(f"unknown digest vector: {name}")


def verify_golden_digest_vectors(
    vectors_root: Path | None = None,
    project_root: Path | None = None,
) -> dict[str, str]:
    """Verifies all golden digest vectors, raising ValueError on any drift."""
    root = Path(project_root) if project_root is not None else _default_project_root()
    vector_file = _vectors_file(vectors_root, root)
    document = json.loads(vector_file.read_text(encoding="utf-8"))
    if not isinstance(document, dict) or document.get("schema_version") != "1":
        raise ValueError("digest vectors document must have schema_version '1'")
    vectors = document.get("vectors")
    if not isinstance(vectors, list) or not vectors:
        raise ValueError("digest vectors document must contain a non-empty vectors list")

    results: dict[str, str] = {}
    mismatches: list[str] = []
    for vector in vectors:
        if not isinstance(vector, dict):
            raise ValueError("digest vector entries must be objects")
        name = vector.get("name")
        fixture = vector.get("fixture")
        expected = vector.get("digest")
        if not all(isinstance(item, str) and item for item in (name, fixture, expected)):
            raise ValueError("digest vector entries require name, fixture and digest strings")
        actual = _compute_vector(name, fixture, project_root=root)
        results[name] = actual
        if actual != expected:
            mismatches.append(f"{name}: expected {expected}, actual {actual}")
    if mismatches:
        raise ValueError("golden digest vector drift: " + "; ".join(mismatches))
    return results


__all__ = ["verify_golden_digest_vectors"]
