from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
from factory_harness.digests import canonical_sha256
from pydantic import ValidationError
from service_factory.golden_path.manifest import (
    GoldenPathManifest,
    build_template_manifest,
    check_template_manifest_matches_pack,
    load_template_manifest,
    template_manifest_digest,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
MANIFEST_PATH = (
    REPO_ROOT / "packages/factory/src/service_factory/golden_path/template_manifest.json"
)
SCHEMA_PATH = REPO_ROOT / "contracts/golden-path-manifest.schema.json"

MANIFEST_DIGEST = "sha256:11188390eba026eebc31ee6e70d2accd522f0cae484a293e4d5913469408dd78"
SPEC_LIKE_DIGEST = "sha256:d5d0341546fc21a0ae35fbf6f5625c192051a71704cda0b9c7b4c9465f5b7aa0"
PLAN_LIKE_DIGEST = "sha256:1a89beb26f6283bcbf14d3cf2d2f2f7426430a3c71d9216ac35b6cd5f9494a06"
DOD_LIKE_DIGEST = "sha256:98c4cd621b29e60629cfb5f1db985a213fdb9bb901da4ffa026fc1bab3348ea1"

SPEC_LIKE = {
    "schema_version": "1",
    "service": {"name": "pingpong"},
    "requires": ["http_api"],
}
PLAN_LIKE = {
    "schema_version": "1",
    "service": "pingpong",
    "operations": [{"method": "post", "path": "/ping"}],
    "steps": [{"stage": "builder", "goal": "render service"}],
}
DOD_LIKE = {
    "schema_version": "1",
    "checks": [
        {
            "id": "ping-accepted",
            "type": "http_smoke",
            "method": "POST",
            "path": "/ping",
            "expect_status": 202,
        },
        {
            "id": "pong-emitted",
            "type": "kafka_event",
            "after": "ping-accepted",
            "event": "pong",
            "timeout_s": 30,
        },
    ],
}


def _validate_schema(instance: Any, schema: dict[str, Any], path: str = "$") -> None:
    if "const" in schema:
        assert instance == schema["const"], f"{path}: expected const {schema['const']!r}"
    if "enum" in schema:
        assert instance in schema["enum"], f"{path}: value not in enum"
    expected_type = schema.get("type")
    if expected_type is not None:
        types: dict[str, type] = {"object": dict, "array": list, "string": str}
        assert isinstance(instance, types[expected_type]), f"{path}: expected {expected_type}"
    if isinstance(instance, dict):
        for required in schema.get("required", []):
            assert required in instance, f"{path}: missing {required}"
        properties = schema.get("properties", {})
        if schema.get("additionalProperties") is False:
            assert set(instance) <= set(properties), f"{path}: extra properties"
        for key, value in instance.items():
            if key in properties:
                _validate_schema(value, properties[key], f"{path}.{key}")
    if isinstance(instance, list):
        if "minItems" in schema:
            assert len(instance) >= schema["minItems"], f"{path}: too few items"
        if schema.get("uniqueItems"):
            serialized = [json.dumps(item, sort_keys=True) for item in instance]
            assert len(serialized) == len(set(serialized)), f"{path}: duplicate items"
        if "items" in schema:
            for index, item in enumerate(instance):
                _validate_schema(item, schema["items"], f"{path}[{index}]")
    if isinstance(instance, str):
        if "minLength" in schema:
            assert len(instance) >= schema["minLength"], f"{path}: too short"
        if "pattern" in schema:
            assert re.search(schema["pattern"], instance), f"{path}: pattern mismatch"


def test_template_manifest_matches_contract_schema() -> None:
    manifest_data = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    _validate_schema(manifest_data, schema)
    assert manifest_data["schema_version"] == "1"
    assert manifest_data["template_version"] == "0.3.0"
    assert manifest_data["golden_path_profile"] == {
        "api_version": "service-factory/v1",
        "capabilities": [
            "http_api",
            "kafka_producer",
            "kafka_consumer",
            "prometheus_metrics",
        ],
        "api_methods": ["get", "post"],
    }
    assert manifest_data["path_rules"] == {
        "protected": ["application/contracts.py"],
        "writable": ["domain/**", "application/use_cases/**", "tests/unit/**"],
    }
    assert manifest_data["template_files"]
    assert manifest_data["template_files"] == sorted(
        manifest_data["template_files"], key=lambda entry: entry["path"]
    )
    manifest = load_template_manifest()
    assert isinstance(manifest, GoldenPathManifest)
    assert manifest.model_dump(mode="json") == manifest_data
    assert check_template_manifest_matches_pack(manifest=manifest) == []


def test_template_manifest_digest_known_value() -> None:
    manifest = load_template_manifest()
    assert template_manifest_digest(manifest) == MANIFEST_DIGEST
    manifest_data = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    assert canonical_sha256(manifest_data) == MANIFEST_DIGEST


def test_template_manifest_rejects_unknown_field(tmp_path: Path) -> None:
    invalid = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    invalid["unexpected"] = True
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(invalid), encoding="utf-8")
    with pytest.raises(ValidationError):
        load_template_manifest(path)


def test_template_manifest_detects_template_pack_drift(tmp_path: Path) -> None:
    templates = tmp_path / "templates"
    templates.mkdir()
    (templates / "one.txt").write_text("one\n", encoding="utf-8")
    manifest = build_template_manifest(templates_dir=templates)
    assert manifest.template_version == "0.3.0"
    assert check_template_manifest_matches_pack(manifest=manifest, templates_dir=templates) == []
    (templates / "one.txt").write_text("changed\n", encoding="utf-8")
    problems = check_template_manifest_matches_pack(manifest=manifest, templates_dir=templates)
    assert any("digest drift" in problem for problem in problems)


def test_known_digest_fixtures() -> None:
    assert canonical_sha256(SPEC_LIKE) == SPEC_LIKE_DIGEST
    assert canonical_sha256(PLAN_LIKE) == PLAN_LIKE_DIGEST
    assert canonical_sha256(DOD_LIKE) == DOD_LIKE_DIGEST
