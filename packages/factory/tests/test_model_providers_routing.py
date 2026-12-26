from __future__ import annotations

import json
import threading
from collections.abc import Generator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from factory_harness.model import (
    OPENCODE_DEFAULT_BASE_URL,
    OpenAICompatibleAdapter,
    OpenCodeAdapter,
)
from factory_harness.version import FACTORY_VERSION
from service_factory.cli import main
from service_factory.config import (
    FactoryConfig,
    ModelProviderConfig,
    load_config,
    make_config_redactor,
    make_model_adapter,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
PINGPONG_DIR = REPO_ROOT / "specs" / "pingpong"
SCRIPTED_FIXTURES = REPO_ROOT / "fixtures" / "scripted"
_ENV_KEYS = (
    "FACTORY_CONFIG",
    "FACTORY_MODEL_MODE",
    "FACTORY_SCENARIO",
    "FACTORY_LLM_MODEL",
    "FACTORY_LLM_BASE_URL",
    "FACTORY_LLM_API_KEY",
    "FACTORY_LLM_PROVIDER",
    "OPENCODE_API_KEY",
    "FACTORY_MODEL_ROUTE_DEFAULT",
    "FACTORY_MODEL_ROUTE_SPEC_GATE",
    "FACTORY_MODEL_ROUTE_PLANNER",
    "FACTORY_MODEL_ROUTE_BUILDER",
    "FACTORY_MODEL_ROUTE_VERIFIER_REPAIR",
    "FACTORY_RUNS_DIR",
    "FACTORY_SCRIPTED_FIXTURES_DIR",
    "FACTORY_TARGET",
)


@pytest.fixture(autouse=True)
def _clean_factory_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in _ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.chdir(REPO_ROOT)


def _write_config(path: Path, body: str) -> Path:
    path.write_text(body, encoding="utf-8")
    return path


def _live_body(providers: str, routes: str = "", mode: str = "live") -> str:
    return f'[model]\nmode = "{mode}"\nscenario = "default"\n\n{providers}\n\n{routes}\n'


def _go_provider(base_url: str | None = None, api_key_env: str | None = None) -> str:
    lines = ["[model.providers.go]", 'kind = "opencode"']
    if base_url is not None:
        lines.append(f'base_url = "{base_url}"')
    if api_key_env is not None:
        lines.append(f'api_key_env = "{api_key_env}"')
    return "\n".join(lines)


def _local_provider(
    base_url: str = "http://localhost:8000/v1", api_key_env: str | None = None
) -> str:
    lines = ["[model.providers.local]", 'kind = "openai_compatible"', f'base_url = "{base_url}"']
    if api_key_env is not None:
        lines.append(f'api_key_env = "{api_key_env}"')
    return "\n".join(lines)


def _default_route(targets: list[str]) -> str:
    rendered = ", ".join(json.dumps(target) for target in targets)
    return f"[model.routes]\ndefault = [{rendered}]\n"


def test_provider_kinds_parse_and_load(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config_path = _write_config(
        tmp_path / "factory.toml",
        _live_body(
            f"{_go_provider()}\n\n{_local_provider()}",
            _default_route(["go/deepseek-v4.1-flash", "local/qwen-coder"]),
        ),
    )
    monkeypatch.setenv("OPENCODE_API_KEY", "opencode-secret")
    monkeypatch.setenv("FACTORY_LLM_API_KEY", "local-secret")

    config = load_config(config_path)

    assert set(config.providers) == {"go", "local"}
    assert config.providers["go"].kind == "opencode"
    assert config.providers["go"].base_url == OPENCODE_DEFAULT_BASE_URL
    assert config.providers["go"].api_key_env == "OPENCODE_API_KEY"
    assert config.providers["go"].api_key == "opencode-secret"
    assert config.providers["local"].kind == "openai_compatible"
    assert config.providers["local"].base_url == "http://localhost:8000/v1"
    assert config.providers["local"].api_key_env == "FACTORY_LLM_API_KEY"
    assert config.providers["local"].api_key == "local-secret"
    assert config.routes["default"] == ["go/deepseek-v4.1-flash", "local/qwen-coder"]
    assert config.routing_configured is True


def test_openai_compatible_provider_requires_base_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = _write_config(
        tmp_path / "factory.toml",
        _live_body(
            '[model.providers.local]\nkind = "openai_compatible"\n',
            _default_route(["local/model"]),
        ),
    )
    with pytest.raises(ValueError, match="base_url"):
        load_config(config_path)


def test_opencode_provider_defaults_and_overrides_base_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENCODE_API_KEY", "opencode-secret")
    default_path = _write_config(
        tmp_path / "default.toml",
        _live_body(_go_provider(), _default_route(["go/model"])),
    )
    config = load_config(default_path)
    assert config.providers["go"].base_url == "https://opencode.ai/inference/go/openai/v1"

    override_url = "https://opencode.ai/inference/openai/v1"
    override_path = _write_config(
        tmp_path / "override.toml",
        _live_body(_go_provider(base_url=override_url), _default_route(["go/model"])),
    )
    assert load_config(override_path).providers["go"].base_url == override_url


def test_provider_keys_resolve_from_env_and_literal_toml_key_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    literal_secret = "sk-literal-secret-value"
    literal_path = _write_config(
        tmp_path / "literal.toml",
        _live_body(
            "[model.providers.local]\n"
            'kind = "openai_compatible"\n'
            'base_url = "http://localhost:8000/v1"\n'
            f'api_key = "{literal_secret}"\n',
            _default_route(["local/model"]),
        ),
    )
    with pytest.raises(ValueError, match="api_key") as exc:
        load_config(literal_path)
    assert literal_secret not in str(exc.value)

    env_path = _write_config(
        tmp_path / "env.toml",
        _live_body(
            f"{_go_provider()}\n\n{_local_provider(api_key_env='LOCAL_LLM_API_KEY')}",
            _default_route(["go/model", "local/model"]),
        ),
    )
    monkeypatch.setenv("OPENCODE_API_KEY", "env-opencode-key")
    monkeypatch.setenv("LOCAL_LLM_API_KEY", "env-local-key")
    config = load_config(env_path)
    assert config.providers["go"].api_key == "env-opencode-key"
    assert config.providers["local"].api_key == "env-local-key"


def test_active_opencode_key_required_but_unused_provider_loads_without_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    active_path = _write_config(
        tmp_path / "active.toml",
        _live_body(f"{_go_provider()}\n\n{_local_provider()}", _default_route(["go/model"])),
    )
    with pytest.raises(ValueError, match="OPENCODE_API_KEY"):
        load_config(active_path)

    monkeypatch.setenv("OPENCODE_API_KEY", "   ")
    with pytest.raises(ValueError, match="OPENCODE_API_KEY"):
        load_config(active_path)

    monkeypatch.delenv("OPENCODE_API_KEY")
    custom_path = _write_config(
        tmp_path / "custom.toml",
        _live_body(
            f"{_go_provider(api_key_env='CUSTOM_GO_KEY')}\n\n{_local_provider()}",
            _default_route(["go/model"]),
        ),
    )
    with pytest.raises(ValueError, match="CUSTOM_GO_KEY"):
        load_config(custom_path)

    unused_path = _write_config(
        tmp_path / "unused.toml",
        _live_body(
            f"{_go_provider()}\n\n{_local_provider()}",
            _default_route(["local/model"]),
        ),
    )
    config = load_config(unused_path)
    assert config.providers["go"].api_key is None
    assert config.providers["local"].api_key is None


def test_explicit_openai_compatible_api_key_env_required_and_blank_allowed_without_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    explicit_path = _write_config(
        tmp_path / "explicit.toml",
        _live_body(
            _local_provider(api_key_env="LOCAL_LLM_API_KEY"),
            _default_route(["local/model"]),
        ),
    )
    with pytest.raises(ValueError, match="LOCAL_LLM_API_KEY"):
        load_config(explicit_path)

    monkeypatch.setenv("LOCAL_LLM_API_KEY", "  ")
    with pytest.raises(ValueError, match="LOCAL_LLM_API_KEY"):
        load_config(explicit_path)

    monkeypatch.delenv("LOCAL_LLM_API_KEY")
    default_path = _write_config(
        tmp_path / "default.toml",
        _live_body(
            _local_provider(),
            _default_route(["local/model"]),
        ),
    )
    config = load_config(default_path)
    assert config.providers["local"].api_key is None

    monkeypatch.setenv("FACTORY_LLM_API_KEY", "default-env-key")
    assert load_config(default_path).providers["local"].api_key == "default-env-key"


def test_provider_keys_hidden_from_repr_and_secret_values_cover_active_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = _write_config(
        tmp_path / "factory.toml",
        _live_body(
            f"{_go_provider()}\n\n{_local_provider(api_key_env='LOCAL_LLM_API_KEY')}",
            _default_route(["go/model"]),
        ),
    )
    active_key = "active-opencode-secret-111"
    unused_key = "unused-local-secret-222"
    monkeypatch.setenv("OPENCODE_API_KEY", active_key)
    monkeypatch.setenv("LOCAL_LLM_API_KEY", unused_key)

    config = load_config(config_path)
    rendered = repr(config)
    assert active_key not in rendered
    assert unused_key not in rendered
    assert active_key not in repr(config.providers["go"])
    assert config.secret_values() == (active_key,)
    assert make_config_redactor(config).redact_text(f"key={active_key}") == "key=[REDACTED]"

    direct = FactoryConfig(
        model_mode="live",
        providers={
            "go": ModelProviderConfig(
                kind="opencode",
                base_url=OPENCODE_DEFAULT_BASE_URL,
                api_key_env="OPENCODE_API_KEY",
                api_key="direct-provider-secret",
            )
        },
    )
    assert "direct-provider-secret" not in repr(direct)
    assert "direct-provider-secret" in direct.secret_values()


def test_provider_name_route_keys_and_valid_tables(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENCODE_API_KEY", "opencode-secret")
    routes = (
        "[model.routes]\n"
        'default = ["go/model"]\n'
        'spec_gate = ["go/model"]\n'
        'planner = ["go/model"]\n'
        'builder = ["go/model"]\n'
        'verifier_repair = ["go/model"]\n'
    )
    valid_path = _write_config(
        tmp_path / "valid.toml",
        _live_body(
            '[model.providers."go-1_a"]\nkind = "opencode"\n',
            routes.replace("go/", "go-1_a/"),
        ),
    )
    config = load_config(valid_path)
    assert set(config.routes) == {
        "default",
        "spec_gate",
        "planner",
        "builder",
        "verifier_repair",
    }
    assert config.providers["go-1_a"].api_key == "opencode-secret"

    for bad_name in ("Bad", "_go", "go.dot", "go space"):
        bad_path = _write_config(
            tmp_path / f"bad-{bad_name.replace(' ', '-')}.toml",
            _live_body(
                f'[model.providers."{bad_name}"]\nkind = "opencode"\n',
                _default_route([f"{bad_name}/model"]),
            ),
        )
        with pytest.raises(ValueError, match="model.providers"):
            load_config(bad_path)


@pytest.mark.parametrize(
    ("routes", "message"),
    [
        (
            '[model.routes]\nbogus = ["go/model"]\ndekstop = ["go/model"]'.replace(
                "dekstop", "default"
            ),
            "allowed route key",
        ),
        ("[model.routes]\ndefault = []", "must not be empty"),
        ('[model.routes]\ndefault = ["   "]', "blank"),
        ('[model.routes]\ndefault = ["go/model name"]', "whitespace"),
        ('[model.routes]\ndefault = ["go/model,local/other"]', "comma"),
        ('[model.routes]\ndefault = ["go/model>local/other"]', "'>'"),
        ('[model.routes]\ndefault = ["go/model", "go/model"]', "duplicate"),
        ('[model.routes]\ndefault = ["missing/model"]', "undefined provider"),
    ],
)
def test_invalid_routing_input_rejected(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    routes: str,
    message: str,
) -> None:
    monkeypatch.setenv("OPENCODE_API_KEY", "opencode-secret")
    config_path = _write_config(
        tmp_path / "factory.toml",
        _live_body(f"{_go_provider()}\n\n{_local_provider()}", routes),
    )
    with pytest.raises(ValueError, match=message):
        load_config(config_path)


def test_unknown_route_key_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENCODE_API_KEY", "opencode-secret")
    config_path = _write_config(
        tmp_path / "factory.toml",
        _live_body(
            _go_provider(),
            _default_route(["go/model"]) + 'bogus = ["go/model"]\n',
        ),
    )
    with pytest.raises(ValueError, match="allowed route key"):
        load_config(config_path)


def test_stage_coverage_validated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENCODE_API_KEY", "opencode-secret")
    missing_builder = _write_config(
        tmp_path / "missing.toml",
        _live_body(
            _go_provider(),
            "[model.routes]\n"
            'spec_gate = ["go/model"]\n'
            'planner = ["go/model"]\n'
            'verifier_repair = ["go/model"]\n',
        ),
    )
    with pytest.raises(ValueError, match="builder"):
        load_config(missing_builder)

    with_default = _write_config(
        tmp_path / "default.toml",
        _live_body(_go_provider(), _default_route(["go/model"])),
    )
    config = load_config(with_default)
    assert config.routes["default"] == ["go/model"]


def test_scripted_mode_ignores_live_routing_and_keys_and_runs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config_path = _write_config(
        tmp_path / "scripted.toml",
        """
[model]
mode = "scripted"
scenario = "default"

[model.providers.go]
kind = "opencode"

[model.providers.local]
kind = "openai_compatible"

[model.routes]
bogus = ["missing/model"]
default = []
""",
    )
    monkeypatch.setenv("FACTORY_CONFIG", str(config_path))
    monkeypatch.setenv("FACTORY_MODEL_ROUTE_DEFAULT", "go/model")
    monkeypatch.setenv("FACTORY_MODEL_ROUTE_BUILDER", "   ")
    monkeypatch.setenv("FACTORY_RUNS_DIR", str(tmp_path / "runs"))
    monkeypatch.setenv("FACTORY_SCRIPTED_FIXTURES_DIR", str(SCRIPTED_FIXTURES))

    config = load_config()
    assert config.model_mode == "scripted"
    assert config.model_alias == "scripted"
    assert config.providers == {}
    assert config.routes == {}
    assert config.secret_values() == ()

    exit_code = main(["validate", str(PINGPONG_DIR)])
    captured = capsys.readouterr()
    assert exit_code == 0, captured
    assert "status: pass" in captured.out


def test_model_alias_for_stage_covers_scripted_legacy_and_routed_modes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scripted_path = _write_config(
        tmp_path / "scripted.toml",
        '[model]\nmode = "scripted"\nscenario = "default"\n',
    )
    scripted = load_config(scripted_path)
    assert scripted.model_alias_for_stage("spec_gate") == "scripted"
    assert scripted.model_alias_for_stage("builder") == "scripted"
    assert scripted.routing_snapshot() == {"providers": {}, "routes": {}}

    legacy_path = _write_config(
        tmp_path / "legacy.toml",
        '[model]\nmode = "scripted"\nscenario = "default"\n',
    )
    monkeypatch.setenv("FACTORY_MODEL_MODE", "live")
    monkeypatch.setenv("FACTORY_LLM_MODEL", "legacy-alias")
    monkeypatch.setenv("FACTORY_LLM_BASE_URL", "http://localhost:9000/v1")
    legacy = load_config(legacy_path)
    assert legacy.model_alias_for_stage("spec_gate") == "legacy-alias"
    assert legacy.model_alias_for_stage("builder") == "legacy-alias"
    for key in (
        "FACTORY_MODEL_MODE",
        "FACTORY_LLM_MODEL",
        "FACTORY_LLM_BASE_URL",
    ):
        monkeypatch.delenv(key, raising=False)

    monkeypatch.setenv("OPENCODE_API_KEY", "opencode-secret")
    routed_path = _write_config(
        tmp_path / "routed.toml",
        _live_body(
            f"{_go_provider()}\n\n{_local_provider()}",
            "[model.routes]\n"
            'default = ["go/default-model"]\n'
            'spec_gate = ["go/spec-a", "local/spec-b"]\n'
            'builder = ["local/build-a", "go/build-b", "local/build-c"]\n',
        ),
    )
    routed = load_config(routed_path)
    assert routed.model_alias_for_stage("spec_gate") == "go/spec-a>local/spec-b"
    assert routed.model_alias_for_stage("builder") == ("local/build-a>go/build-b>local/build-c")
    assert routed.model_alias_for_stage("planner") == "go/default-model"
    snapshot = routed.routing_snapshot()
    assert snapshot["providers"] == {"go": "opencode", "local": "openai_compatible"}
    assert snapshot["routes"]["builder"] == [
        "local/build-a",
        "go/build-b",
        "local/build-c",
    ]
    assert "base_url" not in str(snapshot)
    assert "http://" not in str(snapshot)
    assert "opencode-secret" not in str(snapshot)
    assert "api_key_env" not in str(snapshot)


def test_scripted_mode_still_rejects_structural_table_type_errors(
    tmp_path: Path,
) -> None:
    config_path = _write_config(
        tmp_path / "bad-structure.toml",
        '[model]\nmode = "scripted"\nproviders = "not-a-table"\n',
    )
    with pytest.raises(ValueError, match="model.providers"):
        load_config(config_path)


def test_legacy_live_env_preserved(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config_path = _write_config(
        tmp_path / "factory.toml",
        '[model]\nmode = "scripted"\nscenario = "default"\n',
    )
    monkeypatch.setenv("FACTORY_MODEL_MODE", "live")
    monkeypatch.setenv("FACTORY_LLM_MODEL", "legacy-model")
    monkeypatch.setenv("FACTORY_LLM_BASE_URL", "http://localhost:9100/v1")
    monkeypatch.setenv("FACTORY_LLM_API_KEY", "legacy-secret")

    config = load_config(config_path)
    assert config.model_provider == "openai_compatible"
    assert config.model_alias == "legacy-model"
    assert config.base_url == "http://localhost:9100/v1"
    assert config.api_key == "legacy-secret"
    assert config.providers == {}
    assert config.routes == {}
    assert config.secret_values() == ("legacy-secret",)

    adapter, name = make_model_adapter(config)
    assert isinstance(adapter, OpenAICompatibleAdapter)
    assert name == "openai_compatible"
    assert adapter.base_url == "http://localhost:9100/v1"
    assert adapter.model == "legacy-model"
    assert adapter.api_key == "legacy-secret"


def test_legacy_opencode_provider_default_base_url_and_key_precedence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = _write_config(
        tmp_path / "factory.toml",
        '[model]\nmode = "scripted"\nscenario = "default"\n',
    )
    monkeypatch.setenv("FACTORY_MODEL_MODE", "live")
    monkeypatch.setenv("FACTORY_LLM_PROVIDER", "opencode")
    monkeypatch.setenv("FACTORY_LLM_MODEL", "opencode-go/deepseek-v4.1-flash")
    monkeypatch.setenv("OPENCODE_API_KEY", "opencode-key-value")
    monkeypatch.setenv("FACTORY_LLM_API_KEY", "legacy-key-value")

    config = load_config(config_path)
    assert config.model_provider == "opencode"
    assert config.model_alias == "opencode-go/deepseek-v4.1-flash"
    assert config.base_url == OPENCODE_DEFAULT_BASE_URL
    assert config.api_key == "opencode-key-value"
    assert "opencode-key-value" not in repr(config)

    adapter, name = make_model_adapter(config)
    assert isinstance(adapter, OpenCodeAdapter)
    assert name == "opencode"
    assert adapter.base_url == OPENCODE_DEFAULT_BASE_URL
    assert adapter.model == "opencode-go/deepseek-v4.1-flash"
    assert adapter.api_key == "opencode-key-value"

    monkeypatch.delenv("OPENCODE_API_KEY")
    fallback = load_config(config_path)
    assert fallback.api_key == "legacy-key-value"

    monkeypatch.setenv("OPENCODE_API_KEY", "  ")
    with pytest.raises(ValueError, match="OPENCODE_API_KEY"):
        load_config(config_path)

    monkeypatch.delenv("OPENCODE_API_KEY")
    monkeypatch.delenv("FACTORY_LLM_API_KEY")
    with pytest.raises(ValueError, match="OPENCODE_API_KEY"):
        load_config(config_path)


def test_legacy_opencode_provider_override_base_url_and_invalid_provider(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = _write_config(
        tmp_path / "factory.toml",
        '[model]\nmode = "live"\nscenario = "default"\n',
    )
    monkeypatch.setenv("FACTORY_LLM_PROVIDER", "opencode")
    monkeypatch.setenv("FACTORY_LLM_MODEL", "go-model")
    monkeypatch.setenv("FACTORY_LLM_BASE_URL", "http://localhost:9200/v1")
    monkeypatch.setenv("OPENCODE_API_KEY", "opencode-key")
    config = load_config(config_path)
    assert config.base_url == "http://localhost:9200/v1"

    monkeypatch.setenv("FACTORY_LLM_PROVIDER", "bogus")
    with pytest.raises(ValueError, match="FACTORY_LLM_PROVIDER"):
        load_config(config_path)


def test_route_env_overrides_replace_matching_route_and_preserve_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = _write_config(
        tmp_path / "factory.toml",
        _live_body(
            f"{_go_provider()}\n\n{_local_provider()}",
            "[model.routes]\n"
            'default = ["go/one", "local/two"]\n'
            'planner = ["go/planner"]\n'
            'spec_gate = ["go/spec"]\n'
            'builder = ["go/builder"]\n'
            'verifier_repair = ["go/verify"]\n',
        ),
    )
    monkeypatch.setenv("OPENCODE_API_KEY", "opencode-secret")
    monkeypatch.setenv("FACTORY_MODEL_ROUTE_BUILDER", "local/b-one,go/b-two,local/b-three")

    config = load_config(config_path)
    assert config.routes["builder"] == ["local/b-one", "go/b-two", "local/b-three"]
    assert config.routes["default"] == ["go/one", "local/two"]
    assert config.routes["planner"] == ["go/planner"]


def test_explicit_routing_suppresses_legacy_values_and_does_not_require_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = _write_config(
        tmp_path / "factory.toml",
        _live_body(
            _local_provider(api_key_env="PROVIDER_LOCAL_KEY"),
            _default_route(["local/model"]),
        ),
    )
    monkeypatch.setenv("PROVIDER_LOCAL_KEY", "provider-key-secret")
    config = load_config(config_path)
    assert config.providers["local"].api_key == "provider-key-secret"
    assert config.base_url is None
    assert config.api_key is None
    assert config.model_alias == ""
    assert config.model_provider == "openai_compatible"

    monkeypatch.setenv("FACTORY_LLM_MODEL", "legacy-model")
    monkeypatch.setenv("FACTORY_LLM_BASE_URL", "http://legacy.invalid/v1")
    monkeypatch.setenv("FACTORY_LLM_API_KEY", "legacy-secret")
    monkeypatch.setenv("FACTORY_LLM_PROVIDER", "opencode")
    suppressed = load_config(config_path)
    assert suppressed.providers["local"].api_key == "provider-key-secret"
    assert suppressed.base_url is None
    assert suppressed.api_key is None
    assert suppressed.model_alias == ""
    assert suppressed.model_provider == "openai_compatible"
    assert suppressed.routes["default"] == ["local/model"]

    override_only_path = _write_config(
        tmp_path / "override.toml",
        _live_body(_local_provider(api_key_env="PROVIDER_LOCAL_KEY")),
    )
    monkeypatch.setenv("FACTORY_MODEL_ROUTE_DEFAULT", "local/model")
    override_config = load_config(override_only_path)
    assert override_config.routes["default"] == ["local/model"]
    assert override_config.api_key is None
    assert override_config.base_url is None


@pytest.mark.parametrize("env_name", ["FACTORY_MODEL_ROUTE_DEFAULT", "FACTORY_MODEL_ROUTE_BUILDER"])
def test_blank_route_override_rejected_in_live_mode(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    env_name: str,
) -> None:
    config_path = _write_config(
        tmp_path / "factory.toml",
        _live_body(_go_provider(), _default_route(["go/model"])),
    )
    monkeypatch.setenv("OPENCODE_API_KEY", "opencode-secret")
    monkeypatch.setenv(env_name, "   ")
    with pytest.raises(ValueError, match=env_name):
        load_config(config_path)


def test_route_override_without_providers_rejected_naming_undefined_provider(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = _write_config(
        tmp_path / "factory.toml",
        '[model]\nmode = "live"\nscenario = "default"\n',
    )
    monkeypatch.setenv("FACTORY_LLM_MODEL", "legacy-model")
    monkeypatch.setenv("FACTORY_LLM_BASE_URL", "http://localhost:9000/v1")
    monkeypatch.setenv("FACTORY_LLM_API_KEY", "legacy-secret")
    monkeypatch.setenv("FACTORY_MODEL_ROUTE_DEFAULT", "go/model")

    with pytest.raises(ValueError, match="undefined provider") as exc:
        load_config(config_path)
    assert "go" in str(exc.value)
    assert "legacy-secret" not in str(exc.value)


def test_make_model_adapter_routed_config_builds_routing_adapter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from factory_harness.model import RoutingAdapter

    config_path = _write_config(
        tmp_path / "factory.toml",
        _live_body(_go_provider(), _default_route(["go/model"])),
    )
    monkeypatch.setenv("OPENCODE_API_KEY", "opencode-secret")
    config = load_config(config_path)
    adapter, name = make_model_adapter(config)
    assert isinstance(adapter, RoutingAdapter)
    assert name == "router"
    assert adapter.routes["default"] == ("go/model",)


@contextmanager
def _live_stub() -> Generator[tuple[str, list[dict[str, Any]]]]:
    spec_gate = json.loads(
        (SCRIPTED_FIXTURES / "default" / "spec_gate" / "1.json").read_text(encoding="utf-8")
    )["structured"]
    calls: list[dict[str, Any]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length))
            calls.append(
                {
                    "path": self.path,
                    "model": body.get("model"),
                    "authorization": self.headers.get("Authorization"),
                    "user_agent": self.headers.get("User-Agent"),
                    "session": self.headers.get("x-opencode-session"),
                }
            )
            payload = json.dumps(
                {
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "content": json.dumps(spec_gate),
                            },
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {"prompt_tokens": 11, "completion_tokens": 5},
                }
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        address = server.server_address
        host, port = str(address[0]), int(address[1])
        yield f"http://{host}:{port}/v1", calls
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_live_opencode_cli_sends_headers_session_prefix_and_redacts_all_artifacts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    secret = "opencode-cli-secret-value-9876"
    runs_dir = tmp_path / "runs"
    with _live_stub() as (base_url, calls):
        monkeypatch.setenv(
            "FACTORY_CONFIG",
            str(
                _write_config(
                    tmp_path / "factory.toml",
                    '[model]\nmode = "live"\nscenario = "default"\n',
                )
            ),
        )
        monkeypatch.setenv("FACTORY_RUNS_DIR", str(runs_dir))
        monkeypatch.setenv("FACTORY_SCRIPTED_FIXTURES_DIR", str(SCRIPTED_FIXTURES))
        monkeypatch.setenv("FACTORY_LLM_PROVIDER", "opencode")
        monkeypatch.setenv("FACTORY_LLM_MODEL", "opencode-go/stub-model")
        monkeypatch.setenv("FACTORY_LLM_BASE_URL", base_url)
        monkeypatch.setenv("OPENCODE_API_KEY", secret)

        exit_code = main(["validate", str(PINGPONG_DIR)])
        captured = capsys.readouterr()

    assert exit_code == 0, captured
    assert len(calls) == 1
    assert calls[0]["path"] == "/v1/chat/completions"
    assert calls[0]["model"] == "stub-model"
    assert calls[0]["authorization"] == f"Bearer {secret}"
    assert calls[0]["user_agent"] == f"service-factory/{FACTORY_VERSION}"
    assert calls[0]["session"].startswith("ses_")

    combined_output = captured.out + captured.err
    assert secret not in combined_output
    for path in sorted(runs_dir.rglob("*")):
        if path.is_file():
            assert secret.encode() not in path.read_bytes(), f"secret leaked in {path}"


def test_cli_invalid_routing_and_missing_active_key_fail_closed_without_artifacts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    secret = "cli-provider-secret-value"
    invalid_routing = _write_config(
        tmp_path / "invalid-routing.toml",
        _live_body(
            _go_provider(),
            _default_route(["missing/model"]),
        ),
    )
    monkeypatch.setenv("OPENCODE_API_KEY", secret)
    monkeypatch.setenv("FACTORY_SCRIPTED_FIXTURES_DIR", str(SCRIPTED_FIXTURES))
    for command in ("validate", "run"):
        runs_dir = tmp_path / f"runs-invalid-{command}"
        monkeypatch.setenv("FACTORY_CONFIG", str(invalid_routing))
        monkeypatch.setenv("FACTORY_RUNS_DIR", str(runs_dir))
        exit_code = main([command, str(PINGPONG_DIR)])
        captured = capsys.readouterr()
        assert exit_code != 0
        assert "error:" in captured.err
        assert "undefined provider" in captured.err
        assert secret not in captured.out + captured.err
        assert not runs_dir.exists()

    missing_key = _write_config(
        tmp_path / "missing-key.toml",
        _live_body(_go_provider(), _default_route(["go/model"])),
    )
    monkeypatch.delenv("OPENCODE_API_KEY")
    for command in ("validate", "run"):
        runs_dir = tmp_path / f"runs-key-{command}"
        monkeypatch.setenv("FACTORY_CONFIG", str(missing_key))
        monkeypatch.setenv("FACTORY_RUNS_DIR", str(runs_dir))
        exit_code = main([command, str(PINGPONG_DIR)])
        captured = capsys.readouterr()
        assert exit_code != 0
        assert "error:" in captured.err
        assert "OPENCODE_API_KEY" in captured.err
        assert not runs_dir.exists()

    incomplete = _write_config(
        tmp_path / "incomplete.toml",
        _live_body(
            _go_provider(),
            '[model.routes]\nspec_gate = ["go/model"]\n',
        ),
    )
    monkeypatch.setenv("OPENCODE_API_KEY", secret)
    for command in ("validate", "run"):
        runs_dir = tmp_path / f"runs-coverage-{command}"
        monkeypatch.setenv("FACTORY_CONFIG", str(incomplete))
        monkeypatch.setenv("FACTORY_RUNS_DIR", str(runs_dir))
        exit_code = main([command, str(PINGPONG_DIR)])
        captured = capsys.readouterr()
        assert exit_code != 0
        assert "builder" in captured.err
        assert secret not in captured.out + captured.err
        assert not runs_dir.exists()
