from __future__ import annotations

import re
from pathlib import Path

import pytest
from factory_harness.metrics import catalog
from prometheus_client.parser import text_string_to_metric_families
from service_factory.cli import main

REPO_ROOT = Path(__file__).resolve().parents[3]
PINGPONG_DIR = REPO_ROOT / "specs" / "pingpong"
_ENV_KEYS = (
    "FACTORY_CONFIG",
    "FACTORY_MODEL_MODE",
    "FACTORY_SCENARIO",
    "FACTORY_LLM_MODEL",
    "FACTORY_LLM_BASE_URL",
    "FACTORY_LLM_API_KEY",
    "FACTORY_RUNS_DIR",
    "FACTORY_SCRIPTED_FIXTURES_DIR",
)


@pytest.fixture(autouse=True)
def _clean_factory_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in _ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.chdir(REPO_ROOT)


def test_metrics_prom_covers_spec_gate_baseline_families_with_bounded_labels(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    runs_dir = tmp_path / "runs"
    monkeypatch.setenv("FACTORY_RUNS_DIR", str(runs_dir))
    monkeypatch.setenv(
        "FACTORY_SCRIPTED_FIXTURES_DIR",
        str(REPO_ROOT / "fixtures" / "scripted"),
    )

    assert main(["validate", str(PINGPONG_DIR)]) == 0
    capsys.readouterr()

    run_dirs = sorted(path for path in runs_dir.iterdir() if path.is_dir())
    assert len(run_dirs) == 1
    run_dir = run_dirs[0]
    run_id = run_dir.name

    prom_text = (run_dir / "metrics.prom").read_text(encoding="utf-8")
    families = list(text_string_to_metric_families(prom_text))
    by_name: dict[str, object] = {}
    present_names: set[str] = set()
    for family in families:
        by_name[family.name] = family
        present_names.add(family.name)
        present_names.add(f"{family.name}_total")
        for sample in family.samples:
            present_names.add(sample.name)

    required = set(catalog.REQUIRED_BASELINE_FAMILIES)
    assert required == set(catalog.applicable_families("spec_gate"))
    assert required <= present_names

    def _family_for(name: str):
        family = by_name.get(name)
        if family is not None:
            return family
        if name.endswith("_total"):
            return by_name.get(name[: -len("_total")])
        return None

    for name in catalog.REQUIRED_BASELINE_FAMILIES:
        family = _family_for(name)
        assert family is not None, name
        assert family.samples, name

    context_family = _family_for("factory_harness_context_tokens")
    assert context_family is not None
    context_kinds = {
        sample.labels.get("kind")
        for sample in context_family.samples
        if sample.labels.get("stage") == "spec_gate"
    }
    assert {"selected", "available"} <= context_kinds

    expected_stage_sample = {
        "factory_harness_stage_runs_total",
        "factory_harness_stage_duration_seconds",
        "factory_harness_model_calls_total",
        "factory_harness_model_call_duration_seconds",
        "factory_harness_model_tokens_total",
        "factory_harness_model_schema_retries_total",
        "factory_harness_model_errors_total",
        "factory_harness_checkpoints_total",
        "factory_harness_context_tokens",
        "factory_harness_context_compactions_total",
    }
    for name in expected_stage_sample:
        family = _family_for(name)
        assert family is not None, name
        assert any(sample.labels.get("stage") == "spec_gate" for sample in family.samples), name

    allowed_keys = {
        "stage",
        "outcome",
        "adapter",
        "direction",
        "code",
        "kind",
        "limit",
        "mode",
        "le",
    }
    allowed_values: dict[str, set[str]] = {
        "stage": set(catalog.STAGE_LABEL_VALUES),
        "outcome": (
            set(catalog.FLOW_OUTCOME_LABEL_VALUES)
            | set(catalog.RUN_OUTCOME_LABEL_VALUES)
            | set(catalog.MODEL_CALL_OUTCOME_LABEL_VALUES)
        ),
        "adapter": set(catalog.ADAPTER_LABEL_VALUES),
        "direction": set(catalog.TOKEN_DIRECTION_LABEL_VALUES),
        "code": set(catalog.MODEL_ERROR_CODE_LABEL_VALUES),
        "kind": set(catalog.CONTEXT_KIND_LABEL_VALUES),
        "limit": set(catalog.LIMIT_LABEL_VALUES),
        "mode": set(catalog.MODE_LABEL_VALUES),
    }
    for family in families:
        for sample in family.samples:
            for key, value in sample.labels.items():
                assert key in allowed_keys, (family.name, key, value)
                if key == "le":
                    assert value == "+Inf" or re.fullmatch(r"[0-9.]+", value)
                else:
                    assert value in allowed_values[key], (family.name, key, value)

    assert run_id not in prom_text
    assert "pingpong" not in prom_text
    assert "specs/pingpong" not in prom_text
    assert "spec.yaml" not in prom_text
    assert "pingpong.pongs.v1" not in prom_text
