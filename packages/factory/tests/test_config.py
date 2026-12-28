from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from factory_harness.limits import RunLimits
from factory_harness.model import OpenAICompatibleAdapter, ScriptedAdapter
from service_factory.config import FactoryConfig, load_config, make_model_adapter

REPO_ROOT = Path(__file__).resolve().parents[3]
_ENV_KEYS = (
    "FACTORY_CONFIG",
    "FACTORY_MODEL_MODE",
    "FACTORY_SCENARIO",
    "FACTORY_LLM_MODEL",
    "FACTORY_LLM_BASE_URL",
    "FACTORY_LLM_API_KEY",
    "FACTORY_RUNS_DIR",
    "FACTORY_SCRIPTED_FIXTURES_DIR",
    "FACTORY_TARGET",
    "KAFKA_SASL_PASSWORD",
    "KAFKA_SASL_USERNAME",
    "KAFKA_SASL_MECHANISM",
    "KAFKA_SECURITY_PROTOCOL",
    "KAFKA_BOOTSTRAP_SERVERS",
    "FACTORY_SHARED_CHART_DIR",
    "FACTORY_WAIT_READY_TIMEOUT_S",
    "FACTORY_ARGOCD_VERIFY_TLS",
    "FACTORY_ARGOCD_APP",
    "FACTORY_ARGOCD_TOKEN",
    "FACTORY_ARGOCD_URL",
    "FACTORY_KUBECONFIG",
    "FACTORY_KUBECTL_BIN",
    "FACTORY_BUILDCTL_BIN",
    "FACTORY_BUILDKIT_ADDR",
    "FACTORY_REGISTRY",
    "FACTORY_GITOPS_USER",
    "FACTORY_GITOPS_TOKEN",
    "FACTORY_GITOPS_REMOTE",
    "FACTORY_GITOPS_BRANCH",
    "FACTORY_GITOPS_REPO",
)


@pytest.fixture(autouse=True)
def _clean_factory_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in _ENV_KEYS:
        monkeypatch.delenv(key, raising=False)


def _write_config(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    return path


def test_default_config_missing_uses_builtin_defaults(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    config = load_config()
    assert config.model_mode == "scripted"
    assert config.scenario == "default"
    assert config.model_alias == "scripted"
    assert config.base_url is None
    assert config.api_key is None
    assert config.limits == RunLimits()
    assert config.runs_dir == Path("runs")
    assert config.scripted_fixtures_dir == Path("fixtures/scripted")
    assert config.config_path is None


def test_default_config_loads_relative_cwd_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    _write_config(
        tmp_path / "config" / "factory.toml",
        """
[model]
mode = "scripted"
scenario = "from-file"
""",
    )
    config = load_config()
    assert config.scenario == "from-file"
    assert config.config_path == Path("config/factory.toml")


def test_repo_default_config_parses_limits_and_stages(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(REPO_ROOT)
    config = load_config()
    assert config.model_mode == "scripted"
    assert config.scenario == "default"
    assert config.limits == RunLimits()
    assert config.limits.stages["spec_gate"].max_calls == 3
    assert config.limits.stages["planner"].max_calls == 4
    assert config.limits.stages["human_gate"].wait_exempt is True


def test_repo_live_config_parses_increased_limits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("FACTORY_CONFIG", str(REPO_ROOT / "config" / "factory.live.toml"))
    config = load_config()
    assert config.model_mode == "scripted"
    assert config.scenario == "default"
    assert config.limits.max_iterations == 120
    assert config.limits.max_tokens == 7_000_000
    assert config.limits.max_wall_clock_s == 5400
    assert config.limits.model_call_timeout_s == 480
    assert config.limits.max_repair_attempts == 5
    assert config.limits.stages["spec_gate"].max_tokens == 40_000
    assert config.limits.stages["builder"].max_tokens == 3_000_000
    assert config.limits.stages["builder"].max_tool_calls == 200
    assert config.limits.stages["verifier_repair"].max_tokens == 2_500_000
    assert config.limits.stages["release_verify"].max_wall_clock_s == 900


def test_config_path_precedence_arg_over_env_over_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    _write_config(
        tmp_path / "config" / "factory.toml",
        '[model]\nmode = "scripted"\nscenario = "from-default"\n[limits]\nmax_iterations = 10\n',
    )
    env_config = _write_config(
        tmp_path / "env.toml",
        '[model]\nmode = "scripted"\nscenario = "from-env"\n[limits]\nmax_iterations = 20\n',
    )
    arg_config = _write_config(
        tmp_path / "arg.toml",
        '[model]\nmode = "scripted"\nscenario = "from-arg"\n[limits]\nmax_iterations = 30\n',
    )
    monkeypatch.setenv("FACTORY_CONFIG", str(env_config))

    from_env = load_config()
    assert from_env.scenario == "from-env"
    assert from_env.limits.max_iterations == 20
    assert from_env.config_path == env_config

    from_arg = load_config(arg_config)
    assert from_arg.scenario == "from-arg"
    assert from_arg.limits.max_iterations == 30
    assert from_arg.config_path == arg_config

    monkeypatch.delenv("FACTORY_CONFIG")
    from_default = load_config()
    assert from_default.scenario == "from-default"
    assert from_default.limits.max_iterations == 10


def test_missing_explicit_and_env_config_paths_raise(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    missing = tmp_path / "nope.toml"
    with pytest.raises(FileNotFoundError, match="nope.toml"):
        load_config(missing)

    missing_env = tmp_path / "missing-env.toml"
    monkeypatch.setenv("FACTORY_CONFIG", str(missing_env))
    with pytest.raises(FileNotFoundError, match="missing-env.toml"):
        load_config()


def test_limits_from_toml_merge_with_stage_defaults(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    config_path = _write_config(
        tmp_path / "factory.toml",
        """
[model]
mode = "scripted"
scenario = "custom"

[limits]
max_iterations = 7
max_schema_retries = 1
max_cost_usd = 2.5

[limits.stages.spec_gate]
max_calls = 2

[limits.stages.planner]
max_tokens = 12345
""",
    )
    config = load_config(config_path)
    assert config.limits.max_iterations == 7
    assert config.limits.max_schema_retries == 1
    assert config.limits.max_cost_usd == 2.5
    assert config.limits.max_tokens == 200_000
    spec_stage = config.limits.stages["spec_gate"]
    assert spec_stage.max_calls == 2
    assert spec_stage.max_tokens == 20_000
    assert spec_stage.max_wall_clock_s == 120
    planner_stage = config.limits.stages["planner"]
    assert planner_stage.max_calls == 4
    assert planner_stage.max_tokens == 12345
    assert config.limits.stages["human_gate"].wait_exempt is True


def test_env_overrides_file_and_scripted_ignores_live_values(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = _write_config(
        tmp_path / "factory.toml",
        """
[model]
mode = "scripted"
scenario = "file-scenario"

[limits]
max_iterations = 11
""",
    )
    monkeypatch.setenv("FACTORY_MODEL_MODE", "scripted")
    monkeypatch.setenv("FACTORY_SCENARIO", "env-scenario")
    monkeypatch.setenv("FACTORY_LLM_MODEL", "some-model")
    monkeypatch.setenv("FACTORY_LLM_BASE_URL", "http://localhost:9999/v1")
    monkeypatch.setenv("FACTORY_LLM_API_KEY", "env-secret-key")
    monkeypatch.setenv("FACTORY_RUNS_DIR", str(tmp_path / "custom-runs"))
    monkeypatch.setenv("FACTORY_SCRIPTED_FIXTURES_DIR", str(tmp_path / "custom-fixtures"))

    config = load_config(config_path)
    assert config.model_mode == "scripted"
    assert config.scenario == "env-scenario"
    assert config.model_alias == "scripted"
    assert config.base_url is None
    assert config.api_key is None
    assert config.runs_dir == tmp_path / "custom-runs"
    assert config.scripted_fixtures_dir == tmp_path / "custom-fixtures"
    assert config.limits.max_iterations == 11


def test_live_mode_requires_model_alias_and_base_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = _write_config(
        tmp_path / "factory.toml",
        '[model]\nmode = "scripted"\nscenario = "default"\n',
    )
    monkeypatch.setenv("FACTORY_MODEL_MODE", "live")
    with pytest.raises(ValueError, match="FACTORY_LLM_MODEL"):
        load_config(config_path)

    monkeypatch.setenv("FACTORY_LLM_MODEL", "alias-from-env")
    with pytest.raises(ValueError, match="FACTORY_LLM_BASE_URL"):
        load_config(config_path)


def test_live_mode_loads_values_and_api_key_may_be_empty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = _write_config(
        tmp_path / "factory.toml",
        '[model]\nmode = "scripted"\nscenario = "default"\n',
    )
    monkeypatch.setenv("FACTORY_MODEL_MODE", "live")
    monkeypatch.setenv("FACTORY_LLM_MODEL", "local-model")
    monkeypatch.setenv("FACTORY_LLM_BASE_URL", "http://localhost:8080/v1")

    config = load_config(config_path)
    assert config.model_mode == "live"
    assert config.model_alias == "local-model"
    assert config.base_url == "http://localhost:8080/v1"
    assert config.api_key is None

    monkeypatch.setenv("FACTORY_LLM_API_KEY", "sk-super-secret-value-12345")
    with_key = load_config(config_path)
    assert with_key.api_key == "sk-super-secret-value-12345"
    assert "sk-super-secret-value-12345" not in repr(with_key)


def test_direct_config_repr_does_not_leak_api_key() -> None:
    config = FactoryConfig(
        model_mode="live",
        model_alias="local-model",
        base_url="http://localhost:8080/v1",
        api_key="sk-direct-secret-99999",
    )
    rendered = repr(config)
    assert "sk-direct-secret-99999" not in rendered


def test_invalid_mode_values_raise(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config_path = _write_config(
        tmp_path / "factory.toml",
        '[model]\nmode = "invalid"\n',
    )
    with pytest.raises(ValueError, match="model.mode"):
        load_config(config_path)

    valid_path = _write_config(
        tmp_path / "valid.toml",
        '[model]\nmode = "scripted"\n',
    )
    monkeypatch.setenv("FACTORY_MODEL_MODE", "bogus")
    with pytest.raises(ValueError, match="FACTORY_MODEL_MODE"):
        load_config(valid_path)


def test_make_model_adapter_scripted(tmp_path: Path) -> None:
    fixtures = tmp_path / "fixtures"
    config = FactoryConfig(
        model_mode="scripted",
        scripted_fixtures_dir=fixtures,
    )
    adapter, name = make_model_adapter(config)
    assert isinstance(adapter, ScriptedAdapter)
    assert name == "scripted"
    assert adapter.fixtures_dir == fixtures


def test_make_model_adapter_live_uses_openai_compatible_catalog_name() -> None:
    def build(**overrides: Any) -> FactoryConfig:
        data: dict[str, Any] = {
            "model_mode": "live",
            "model_alias": "local-model",
            "base_url": "http://localhost:8080/v1",
            "api_key": "sk-secret",
        }
        data.update(overrides)
        return FactoryConfig(**data)

    adapter, name = make_model_adapter(build())
    assert isinstance(adapter, OpenAICompatibleAdapter)
    assert name == "openai_compatible"
    assert adapter.base_url == "http://localhost:8080/v1"
    assert adapter.model == "local-model"
    assert adapter.api_key == "sk-secret"

    empty_key_adapter, empty_name = make_model_adapter(build(api_key=None))
    assert isinstance(empty_key_adapter, OpenAICompatibleAdapter)
    assert empty_name == "openai_compatible"
    assert empty_key_adapter.api_key == ""
