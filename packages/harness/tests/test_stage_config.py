from __future__ import annotations

import pytest
from factory_harness.limits import StageLimits
from factory_harness.stage_config import StageConfig, StageLimitsRef
from pydantic import ValidationError


def _stage_config(**overrides: object) -> StageConfig:
    data: dict[str, object] = {
        "config_version": "1",
        "prompt_version": "spec-semantic-v1",
        "prompt_id": "spec-semantic-v1",
        "prompt": "Review the spec data block and return findings.",
        "skills": ["golden-path-profile"],
        "tool_allowlist": ["read_spec_files", "finish_stage"],
        "context_recipe": ["spec_files", "golden_path_profile"],
        "guardrails": ["fail closed", "no write outside verdict"],
        "output_schema": {"type": "object", "properties": {"findings": {"type": "array"}}},
        "limits": StageLimitsRef(
            stage="spec_gate",
            max_calls=3,
            max_tokens=20_000,
            max_wall_clock_s=120,
        ),
    }
    data.update(overrides)
    return StageConfig(**data)  # type: ignore[arg-type]


def test_valid_stage_config_declares_all_fields() -> None:
    config = _stage_config()
    assert config.config_version == "1"
    assert config.prompt_version == "spec-semantic-v1"
    assert config.prompt_id == "spec-semantic-v1"
    assert config.skills == ["golden-path-profile"]
    assert config.tool_allowlist == ["read_spec_files", "finish_stage"]
    assert config.context_recipe == ["spec_files", "golden_path_profile"]
    assert config.guardrails
    assert config.output_schema["type"] == "object"
    assert config.limits.stage == "spec_gate"
    assert config.limits.max_calls == 3


def test_prompt_id_optional_and_tool_allowlist_may_be_empty() -> None:
    config = _stage_config(prompt_id=None, tool_allowlist=[])
    assert config.prompt_id is None
    assert config.tool_allowlist == []


def test_dict_context_recipe_allowed() -> None:
    config = _stage_config(context_recipe={"files": ["spec.yaml"]})
    assert config.context_recipe == {"files": ["spec.yaml"]}


@pytest.mark.parametrize(
    "overrides",
    [
        {"skills": []},
        {"skills": [""]},
        {"config_version": " "},
        {"prompt_version": ""},
        {"prompt": "  "},
        {"prompt_id": " "},
        {"context_recipe": []},
        {"context_recipe": [""]},
        {"guardrails": []},
        {"guardrails": [""]},
        {"output_schema": {}},
        {"tool_allowlist": [""]},
        {"unexpected": True},
    ],
)
def test_stage_config_validation_errors(overrides: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        _stage_config(**overrides)


def test_stage_limits_ref_resolution_overlays_configured_limits() -> None:
    configured = {
        "spec_gate": StageLimits(max_calls=3, max_tokens=20_000, max_wall_clock_s=120),
    }
    ref = StageLimitsRef(stage="spec_gate", max_calls=2)
    resolved = ref.resolve(configured)
    assert resolved == StageLimits(max_calls=2, max_tokens=20_000, max_wall_clock_s=120)
    assert StageLimitsRef.from_stage_limits("spec_gate", resolved).resolve(configured) == resolved


def test_wait_exempt_stage_resolution() -> None:
    ref = StageLimitsRef(stage="human_gate", wait_exempt=True)
    resolved = ref.resolve({"human_gate": StageLimits(wait_exempt=True)})
    assert resolved.wait_exempt is True
    assert resolved.max_calls is None
    assert StageLimitsRef(stage="human_gate", wait_exempt=True).to_stage_limits().wait_exempt
