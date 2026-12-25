from __future__ import annotations

import json
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]


def test_golden_path_manifest_schema_shape() -> None:
    schema = json.loads(
        (REPO_ROOT / "contracts" / "golden-path-manifest.schema.json").read_text(encoding="utf-8")
    )
    assert schema["type"] == "object"
    assert schema["additionalProperties"] is False
    assert set(schema["required"]) == {
        "schema_version",
        "template_version",
        "golden_path_profile",
        "path_rules",
        "template_files",
    }
    assert schema["properties"]["schema_version"]["const"] == "1"
    profile = schema["properties"]["golden_path_profile"]["properties"]
    assert profile["api_version"]["const"] == "service-factory/v1"
    assert profile["capabilities"]["items"]["enum"] == [
        "http_api",
        "kafka_producer",
        "kafka_consumer",
        "prometheus_metrics",
    ]
    assert profile["api_methods"]["items"]["enum"] == ["get", "post"]
    path_rules = schema["properties"]["path_rules"]
    assert set(path_rules["required"]) == {"protected", "writable"}
    template_files = schema["properties"]["template_files"]
    assert template_files["type"] == "array"
    assert set(template_files["items"]["required"]) == {"path", "sha256"}


def test_harness_metrics_schema_shape() -> None:
    schema = json.loads(
        (REPO_ROOT / "contracts" / "harness-metrics.schema.json").read_text(encoding="utf-8")
    )
    assert schema["type"] == "object"
    assert schema["additionalProperties"] is False
    assert set(schema["required"]) == {
        "schema_version",
        "run_id",
        "mode",
        "factory_version",
        "status",
        "gate_results",
        "manual_edits",
        "wall_clock_s",
        "harness_metrics",
    }
    assert schema["properties"]["schema_version"]["const"] == "1"
    assert schema["properties"]["mode"]["enum"] == ["scripted", "live"]
    assert "completed" in schema["properties"]["status"]["enum"]
    assert "rejected_spec" in schema["properties"]["status"]["enum"]
    assert "limit_exceeded" in schema["properties"]["status"]["enum"]


def test_env_example_lists_names_only() -> None:
    lines = [
        line.strip()
        for line in (REPO_ROOT / ".env.example").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    assert lines
    for line in lines:
        assert re.fullmatch(r"[A-Z][A-Z0-9_]*=", line), line


def test_gitignore_ignores_runs_and_venv() -> None:
    entries = {
        line.strip()
        for line in (REPO_ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    }
    assert "runs/" in entries
    assert ".venv/" in entries
    assert "__pycache__/" in entries
