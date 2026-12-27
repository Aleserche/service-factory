from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

from factory_harness.economics.cohort import KPI_NAMES
from factory_harness.redaction import scan_sensitive_text
from test_economics_cli import _make_completed_run

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = REPO_ROOT / "scripts" / "economics_report.py"
DICTIONARY = REPO_ROOT / "docs" / "economics" / "metrics-dictionary.json"


def _load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("economics_report_script", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_metrics_dictionary_lists_all_kpis_and_parses() -> None:
    document: dict[str, Any] = json.loads(DICTIONARY.read_text(encoding="utf-8"))
    assert document["schema_version"] == "1"
    names = {entry["name"] for entry in document["metrics"]}
    for key, _label in KPI_NAMES:
        assert key in names
    assert {
        "input_tokens",
        "output_tokens",
        "cached_input_tokens",
        "cache_write_tokens",
        "reasoning_tokens",
        "total_tokens",
        "context_amplification_factor",
        "caf_proxy",
        "provider_reported_cost",
        "estimated_cost",
        "parallel_overlap",
    } <= names


def test_economics_report_script_is_deterministic_sanitized_and_uses_attribution(
    tmp_path: Path,
) -> None:
    module = _load_script()
    runs_dir = tmp_path / "runs"
    run_id = _make_completed_run(runs_dir)
    attribution = tmp_path / "attribution.json"
    attribution.write_text(
        json.dumps(
            {
                "schema_version": "1",
                "runs": {
                    run_id: {
                        "model_id": "documented-model",
                        "provider": "opencode",
                        "source": "https://example.com/attribution.json",
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    pricing = tmp_path / "pricing.json"
    pricing.write_text(
        json.dumps(
            {
                "schema_version": "1",
                "pricing_version": "/tmp/pricing-v1",
                "source": "https://example.com/pricing.json",
                "entries": [
                    {
                        "provider": "opencode",
                        "model_id": "model-a",
                        "billing_mode": "payg",
                        "input_per_million": 1.0,
                        "output_per_million": 2.0,
                        "source": "/home/alice/rate-card.json",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    first_json = tmp_path / "first.json"
    first_md = tmp_path / "first.md"
    second_json = tmp_path / "second.json"
    second_md = tmp_path / "second.md"

    for json_out, md_out in ((first_json, first_md), (second_json, second_md)):
        code = module.main(
            [
                "--runs-dir",
                str(runs_dir),
                "--mode",
                "live",
                "--attribution",
                str(attribution),
                "--pricing",
                str(pricing),
                "--output-json",
                str(json_out),
                "--output-md",
                str(md_out),
            ]
        )
        assert code == 0

    assert first_json.read_bytes() == second_json.read_bytes()
    assert first_md.read_bytes() == second_md.read_bytes()
    document = json.loads(first_json.read_text(encoding="utf-8"))
    assert document["cohort"]["total_attempts"] == 1
    assert document["runs"][0]["model_ids"] == ["documented-model"]
    assert document["runs"][0]["model_attribution_source"].startswith("redacted_reference_")
    assert len(document["cohort"]["pricing_versions"]) == 1
    assert document["cohort"]["pricing_versions"][0].startswith("redacted_reference_")
    assert document["kpis"]["cost_per_attempt"]["status"] == "estimated"
    text = first_json.read_text(encoding="utf-8") + first_md.read_text(encoding="utf-8")
    assert str(tmp_path) not in text
    assert "https://" not in text
    assert "/home/" not in text
    assert "/tmp/" not in text
    assert "redacted_reference_" in text
    assert scan_sensitive_text(text) == []


def test_economics_report_script_fails_closed_on_missing_run(tmp_path: Path) -> None:
    module = _load_script()
    code = module.main(["--runs-dir", str(tmp_path / "runs"), "--run", "missing"])
    assert code == 1
