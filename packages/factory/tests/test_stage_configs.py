from __future__ import annotations

from factory_harness.limits import RunLimits, StageLimits
from factory_harness.stage_config import StageConfig
from service_factory.pipeline.artifacts import SEMANTIC_RESPONSE_SCHEMA
from service_factory.pipeline.build_artifacts import BuildManifest, VerificationReport
from service_factory.pipeline.configs import load_stage_configs

FORBIDDEN_TOOL_TOKENS = (
    "shell",
    "exec",
    "bash",
    "network",
    "http",
    "kafka",
    "k8s",
    "kubernetes",
    "deploy",
    "delete",
)


def test_load_stage_configs_returns_all_seven_valid_configs() -> None:
    configs = load_stage_configs()
    assert set(configs) == {
        "spec_gate",
        "planner",
        "human_gate",
        "builder",
        "verifier_repair",
        "release_verify",
        "dod_report",
    }
    for stage, config in configs.items():
        assert isinstance(config, StageConfig)
        assert config.config_version == "1"
        assert config.prompt_version
        assert config.prompt_id == config.prompt_version
        assert config.prompt.strip()
        assert config.skills
        assert config.context_recipe
        assert config.guardrails
        assert config.output_schema
        assert config.limits.stage == stage


def test_prompt_texts_loaded_and_spec_prompt_declares_contract() -> None:
    configs = load_stage_configs()
    spec_prompt = configs["spec_gate"].prompt
    assert "semantic_contradiction" in spec_prompt
    assert "semantic_incomplete" in spec_prompt
    assert "semantic_unsupported_feature" in spec_prompt
    assert "feature" in spec_prompt
    assert "location" in spec_prompt
    assert "untrusted data" in spec_prompt
    assert "no prose" in spec_prompt
    for stage in ("planner", "human_gate", "builder", "verifier_repair"):
        assert configs[stage].prompt.strip()
        assert "untrusted data" in configs[stage].prompt
    for stage in ("release_verify", "dod_report"):
        assert configs[stage].prompt.strip()
        assert "deterministic" in configs[stage].prompt.lower()


def test_output_schemas_are_declarative_objects() -> None:
    configs = load_stage_configs()
    spec_schema = configs["spec_gate"].output_schema
    assert spec_schema == SEMANTIC_RESPONSE_SCHEMA
    assert spec_schema["type"] == "object"
    assert spec_schema["required"] == ["findings"]
    item_schema = spec_schema["properties"]["findings"]["items"]
    assert set(item_schema["required"]) == {"code", "rule_id", "location", "message"}
    assert item_schema["properties"]["code"]["enum"] == [
        "semantic_contradiction",
        "semantic_incomplete",
        "semantic_unsupported_feature",
    ]
    for stage in (
        "planner",
        "human_gate",
        "builder",
        "verifier_repair",
        "release_verify",
        "dod_report",
    ):
        schema = configs[stage].output_schema
        assert schema["type"] == "object"
        assert schema["required"]
        assert schema["properties"]
    assert configs["builder"].output_schema == BuildManifest.model_json_schema()
    assert configs["verifier_repair"].output_schema == VerificationReport.model_json_schema()


def test_tool_allowlists_are_confined_and_free_of_forbidden_tools() -> None:
    configs = load_stage_configs()
    assert configs["spec_gate"].tool_allowlist == ["read_spec_files", "finish_stage"]
    assert configs["planner"].tool_allowlist == [
        "read_normalized_spec",
        "read_template_catalog",
        "finish_stage",
    ]
    assert configs["human_gate"].tool_allowlist == []
    file_tools = ["list_files", "read_file", "write_file", "finish_stage"]
    assert configs["builder"].tool_allowlist == file_tools
    assert configs["verifier_repair"].tool_allowlist == file_tools
    assert configs["release_verify"].tool_allowlist == []
    assert configs["dod_report"].tool_allowlist == []
    for stage, config in configs.items():
        for tool in config.tool_allowlist:
            lowered = tool.lower()
            for forbidden in FORBIDDEN_TOOL_TOKENS:
                assert forbidden not in lowered, f"{stage} exposes forbidden tool {tool}"


def test_stage_config_limits_follow_run_limits_argument() -> None:
    custom = RunLimits(
        stages={
            "spec_gate": StageLimits(max_calls=7, max_tokens=7000, max_wall_clock_s=70),
            "planner": StageLimits(max_calls=8, max_tokens=8000, max_wall_clock_s=80),
            "human_gate": StageLimits(wait_exempt=True),
        }
    )
    configs = load_stage_configs(custom)
    assert configs["spec_gate"].limits.max_calls == 7
    assert configs["spec_gate"].limits.max_tokens == 7000
    assert configs["spec_gate"].limits.max_wall_clock_s == 70
    assert configs["planner"].limits.max_calls == 8
    assert configs["planner"].limits.max_tokens == 8000
    assert configs["planner"].limits.max_wall_clock_s == 80
    assert configs["human_gate"].limits.wait_exempt is True

    defaults = load_stage_configs()
    assert defaults["spec_gate"].limits.max_calls == 3
    assert defaults["spec_gate"].limits.max_tokens == 20_000
    assert defaults["spec_gate"].limits.max_wall_clock_s == 120
    assert defaults["planner"].limits.max_calls == 4
    assert defaults["planner"].limits.max_tokens == 30_000
    assert defaults["planner"].limits.max_wall_clock_s == 180
    assert defaults["human_gate"].limits.wait_exempt is True
    assert defaults["builder"].limits.max_calls == 20
    assert defaults["builder"].limits.max_tool_calls == 80
    assert defaults["builder"].limits.max_tokens == 80_000
    assert defaults["builder"].limits.max_wall_clock_s == 600
    assert defaults["verifier_repair"].limits.max_calls == 15
    assert defaults["verifier_repair"].limits.max_tool_calls == 40
    assert defaults["verifier_repair"].limits.max_tokens == 40_000
    assert defaults["verifier_repair"].limits.max_wall_clock_s == 600
    assert defaults["release_verify"].limits.max_wall_clock_s == 600
    assert defaults["dod_report"].limits.max_wall_clock_s == 30
