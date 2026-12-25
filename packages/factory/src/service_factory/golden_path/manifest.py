"""Baseline golden-path template manifest model and canonical digest helpers."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Literal

from factory_harness.digests import canonical_sha256
from pydantic import BaseModel, ConfigDict, Field, field_validator

Capability = Literal["http_api", "kafka_producer", "kafka_consumer", "prometheus_metrics"]
ApiMethod = Literal["get", "post"]

DEFAULT_TEMPLATE_MANIFEST_PATH = Path(__file__).resolve().with_name("template_manifest.json")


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
