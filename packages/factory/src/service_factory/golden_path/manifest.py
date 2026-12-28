"""Baseline golden-path template manifest model and canonical digest helpers."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Literal

from factory_harness.digests import canonical_sha256, sha256_bytes
from pydantic import BaseModel, ConfigDict, Field, field_validator

Capability = Literal["http_api", "kafka_producer", "kafka_consumer", "prometheus_metrics"]
ApiMethod = Literal["get", "post"]

DEFAULT_TEMPLATE_MANIFEST_PATH = Path(__file__).resolve().with_name("template_manifest.json")
DEFAULT_TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "templates" / "golden_path"


class GoldenPathProfile(BaseModel):
    """Supported capability and API method set for the golden path."""

    model_config = ConfigDict(extra="forbid")

    api_version: Literal["service-factory/v1"] = "service-factory/v1"
    capabilities: list[Capability] = Field(min_length=1)
    api_methods: list[ApiMethod] = Field(min_length=1)

    @field_validator("capabilities", "api_methods")
    @classmethod
    def _must_be_unique(cls, value: list[str]) -> list[str]:
        if len(set(value)) != len(value):
            raise ValueError("values must be unique")
        return value


class PathRules(BaseModel):
    """Protected and model-writable workspace path globs."""

    model_config = ConfigDict(extra="forbid")

    protected: list[str]
    writable: list[str]

    @field_validator("protected", "writable")
    @classmethod
    def _non_empty_items(cls, value: list[str]) -> list[str]:
        if any(not item for item in value):
            raise ValueError("path rules must be non-empty strings")
        return value


class TemplateFile(BaseModel):
    """A template asset path and its recorded canonical SHA-256 digest."""

    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1)
    sha256: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")


class GoldenPathManifest(BaseModel):
    """Golden-path profile, path rules and template file inventory."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["1"] = "1"
    template_version: str = Field(pattern=r"^[0-9]+\.[0-9]+\.[0-9]+$")
    golden_path_profile: GoldenPathProfile
    path_rules: PathRules
    template_files: list[TemplateFile] = Field(default_factory=list)


def load_template_manifest(path: Path | None = None) -> GoldenPathManifest:
    """Loads and validates the template manifest from disk."""

    manifest_path = path if path is not None else DEFAULT_TEMPLATE_MANIFEST_PATH
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    return GoldenPathManifest.model_validate(data)


def template_manifest_digest(manifest: GoldenPathManifest) -> str:
    """Returns the canonical SHA-256 digest of the full manifest content."""

    return canonical_sha256(manifest.model_dump(mode="json"))


def compute_template_files(templates_dir: Path | None = None) -> list[TemplateFile]:
    """Computes sorted {path, sha256} entries for every file in the template pack."""

    root = Path(templates_dir) if templates_dir is not None else DEFAULT_TEMPLATES_DIR
    if not root.is_dir():
        raise FileNotFoundError(f"golden-path templates directory not found: {root}")
    entries: list[TemplateFile] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        relative = path.relative_to(root).as_posix()
        entries.append(
            TemplateFile(
                path=relative,
                sha256=sha256_bytes(path.read_bytes()),
            )
        )
    return entries


def build_template_manifest(
    *,
    template_version: str = "0.4.0",
    templates_dir: Path | None = None,
) -> GoldenPathManifest:
    """Builds the manifest from the template pack on disk."""

    return GoldenPathManifest(
        template_version=template_version,
        golden_path_profile=GoldenPathProfile(
            capabilities=[
                "http_api",
                "kafka_producer",
                "kafka_consumer",
                "prometheus_metrics",
            ],
            api_methods=["get", "post"],
        ),
        path_rules=PathRules(
            protected=["application/contracts.py"],
            writable=["domain/**", "application/use_cases/**", "tests/unit/**"],
        ),
        template_files=compute_template_files(templates_dir),
    )


def check_template_manifest_matches_pack(
    *,
    manifest: GoldenPathManifest | None = None,
    templates_dir: Path | None = None,
) -> list[str]:
    """Returns drift descriptions if manifest entries differ from the template pack."""

    resolved = manifest if manifest is not None else load_template_manifest()
    actual = {entry.path: entry.sha256 for entry in compute_template_files(templates_dir)}
    recorded = {entry.path: entry.sha256 for entry in resolved.template_files}
    problems: list[str] = []
    for path in sorted(set(actual) | set(recorded)):
        if path not in recorded:
            problems.append(f"missing from manifest: {path}")
        elif path not in actual:
            problems.append(f"listed in manifest but missing on disk: {path}")
        elif actual[path] != recorded[path]:
            problems.append(
                f"digest drift for {path}: manifest {recorded[path]}, actual {actual[path]}"
            )
    return problems


__all__ = [
    "ApiMethod",
    "Capability",
    "DEFAULT_TEMPLATE_MANIFEST_PATH",
    "DEFAULT_TEMPLATES_DIR",
    "GoldenPathManifest",
    "GoldenPathProfile",
    "PathRules",
    "TemplateFile",
    "build_template_manifest",
    "check_template_manifest_matches_pack",
    "compute_template_files",
    "load_template_manifest",
    "template_manifest_digest",
]
