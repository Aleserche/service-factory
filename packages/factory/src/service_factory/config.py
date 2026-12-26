"""Factory configuration loading from config/factory.toml plus environment overrides."""

from __future__ import annotations

import os
import re
import tomllib
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

from factory_harness.faults import FaultController, FaultInjectingAdapter, load_fault_plan
from factory_harness.limits import RunLimits, StageLimits
from factory_harness.model import (
    OPENCODE_DEFAULT_BASE_URL,
    ModelAdapter,
    OpenAICompatibleAdapter,
    OpenCodeAdapter,
    RoutingAdapter,
    ScriptedAdapter,
)
from factory_harness.redaction import Redactor
from pydantic import BaseModel, ConfigDict, Field

DEFAULT_CONFIG_PATH = Path("config/factory.toml")
DEFAULT_RUNS_DIR = "runs"
DEFAULT_SCRIPTED_FIXTURES_DIR = "fixtures/scripted"
DEFAULT_SCENARIO = "default"

ENV_CONFIG = "FACTORY_CONFIG"
ENV_MODEL_MODE = "FACTORY_MODEL_MODE"
ENV_SCENARIO = "FACTORY_SCENARIO"
ENV_LLM_MODEL = "FACTORY_LLM_MODEL"
ENV_LLM_BASE_URL = "FACTORY_LLM_BASE_URL"
ENV_LLM_API_KEY = "FACTORY_LLM_API_KEY"
ENV_LLM_PROVIDER = "FACTORY_LLM_PROVIDER"
ENV_OPENCODE_API_KEY = "OPENCODE_API_KEY"
ENV_RUNS_DIR = "FACTORY_RUNS_DIR"
ENV_SCRIPTED_FIXTURES_DIR = "FACTORY_SCRIPTED_FIXTURES_DIR"
ENV_TARGET = "FACTORY_TARGET"
ENV_GITOPS_REPO = "FACTORY_GITOPS_REPO"
ENV_GITOPS_BRANCH = "FACTORY_GITOPS_BRANCH"
ENV_GITOPS_REMOTE = "FACTORY_GITOPS_REMOTE"
ENV_GITOPS_TOKEN = "FACTORY_GITOPS_TOKEN"
ENV_GITOPS_USER = "FACTORY_GITOPS_USER"
ENV_REGISTRY = "FACTORY_REGISTRY"
ENV_BUILDKIT_ADDR = "FACTORY_BUILDKIT_ADDR"
ENV_BUILDCTL_BIN = "FACTORY_BUILDCTL_BIN"
ENV_KUBECTL_BIN = "FACTORY_KUBECTL_BIN"
ENV_KUBECONFIG = "FACTORY_KUBECONFIG"
ENV_ARGOCD_URL = "FACTORY_ARGOCD_URL"
ENV_ARGOCD_TOKEN = "FACTORY_ARGOCD_TOKEN"
ENV_ARGOCD_APP = "FACTORY_ARGOCD_APP"
ENV_ARGOCD_VERIFY_TLS = "FACTORY_ARGOCD_VERIFY_TLS"
ENV_WAIT_READY_TIMEOUT_S = "FACTORY_WAIT_READY_TIMEOUT_S"
ENV_KAFKA_BOOTSTRAP_SERVERS = "KAFKA_BOOTSTRAP_SERVERS"
ENV_KAFKA_SECURITY_PROTOCOL = "KAFKA_SECURITY_PROTOCOL"
ENV_KAFKA_SASL_MECHANISM = "KAFKA_SASL_MECHANISM"
ENV_KAFKA_SASL_USERNAME = "KAFKA_SASL_USERNAME"
ENV_KAFKA_SASL_PASSWORD = "KAFKA_SASL_PASSWORD"

ROUTE_ENV_VARS: dict[str, str] = {
    "default": "FACTORY_MODEL_ROUTE_DEFAULT",
    "spec_gate": "FACTORY_MODEL_ROUTE_SPEC_GATE",
    "planner": "FACTORY_MODEL_ROUTE_PLANNER",
    "builder": "FACTORY_MODEL_ROUTE_BUILDER",
    "verifier_repair": "FACTORY_MODEL_ROUTE_VERIFIER_REPAIR",
}
MODEL_CALLING_STAGES: tuple[str, ...] = ("spec_gate", "planner", "builder", "verifier_repair")
ROUTE_KEYS: tuple[str, ...] = ("default", *MODEL_CALLING_STAGES)
PROVIDER_KINDS: tuple[str, ...] = ("openai_compatible", "opencode")
DEFAULT_API_KEY_ENV_BY_KIND: dict[str, str] = {
    "openai_compatible": ENV_LLM_API_KEY,
    "opencode": ENV_OPENCODE_API_KEY,
}

_ModelMode = Literal["scripted", "live"]
_MODEL_MODES: tuple[_ModelMode, ...] = ("scripted", "live")
_ProviderKind = Literal["openai_compatible", "opencode"]
_PROVIDER_KINDS: tuple[_ProviderKind, ...] = ("openai_compatible", "opencode")
_PROVIDER_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
_SCENARIO_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
_PROVIDER_ALLOWED_FIELDS = frozenset({"kind", "base_url", "api_key_env"})


def _validated_scenario(value: str, source: str) -> str:
    normalized = value.strip()
    if not normalized or not _SCENARIO_RE.fullmatch(normalized):
        raise ValueError(f"fault_scenario_invalid: {source} must be a lowercase scenario slug")
    return normalized


class ModelProviderConfig(BaseModel):
    """Validated provider definition; resolved API keys stay out of repr."""

    model_config = ConfigDict(extra="forbid")

    kind: _ProviderKind
    base_url: str
    api_key_env: str
    api_key: str | None = Field(default=None, repr=False)


class FactoryConfig(BaseModel):
    """Runtime configuration for the factory CLI and pipeline."""

    model_config = ConfigDict(extra="forbid")

    model_mode: Literal["scripted", "live"] = "scripted"
    model_provider: _ProviderKind = "openai_compatible"
    providers: dict[str, ModelProviderConfig] = Field(default_factory=dict)
    routes: dict[str, list[str]] = Field(default_factory=dict)
    scenario: str = DEFAULT_SCENARIO
    model_alias: str = "scripted"
    base_url: str | None = None
    api_key: str | None = Field(default=None, repr=False)
    limits: RunLimits = Field(default_factory=RunLimits)
    runs_dir: Path = Path(DEFAULT_RUNS_DIR)
    scripted_fixtures_dir: Path = Path(DEFAULT_SCRIPTED_FIXTURES_DIR)
    target_kind: Literal["local", "kubernetes"] = "local"
    gitops_repo: Path | None = None
    gitops_branch: str | None = None
    gitops_remote: str = "origin"
    gitops_token: str | None = Field(default=None, repr=False)
    gitops_user: str | None = None
    registry: str | None = None
    buildkit_addr: str | None = None
    buildctl_bin: str = "buildctl"
    kubectl_bin: str = "kubectl"
    kubeconfig: Path | None = None
    argocd_url: str | None = None
    argocd_token: str | None = Field(default=None, repr=False)
    argocd_app: str | None = None
    argocd_verify_tls: bool = True
    wait_ready_timeout_s: float = 300.0
    kafka_bootstrap_servers: str | None = Field(default=None, repr=False)
    kafka_security_protocol: str | None = None
    kafka_sasl_mechanism: str | None = None
    kafka_sasl_username: str | None = None
    kafka_sasl_password: str | None = Field(default=None, repr=False)
    config_path: Path | None = None

    @property
    def routing_configured(self) -> bool:
        """Whether explicit provider/route routing is configured."""
        return bool(self.providers or self.routes)

    def stage_route(self, stage: str) -> tuple[str, ...] | None:
        """Returns the effective ordered route chain for a stage, else default."""
        targets = self.routes.get(stage)
        if targets is None:
            targets = self.routes.get("default")
        return tuple(targets) if targets is not None else None

    def model_alias_for_stage(self, stage: str) -> str:
        """Returns canonical model identity passed to stage model requests."""
        if self.model_mode == "scripted" or not self.routing_configured:
            return self.model_alias
        targets = self.stage_route(stage)
        if targets is None:
            raise ValueError(
                "live routing is missing routes for stage "
                f"{stage!r} and no default route is configured"
            )
        return ">".join(targets)

    def routing_snapshot(self) -> dict[str, Any]:
        """Returns non-secret provider kinds and stage route chains for run config."""
        return {
            "providers": {name: provider.kind for name, provider in sorted(self.providers.items())},
            "routes": {key: list(self.routes[key]) for key in sorted(self.routes)},
        }

    def secret_values(self) -> tuple[str, ...]:
        """Returns configured secret/private values that must be redacted from outputs."""
        provider_keys = tuple(
            provider.api_key for provider in self.providers.values() if provider.api_key
        )
        candidates = (
            self.api_key,
            *provider_keys,
            self.gitops_token,
            self.argocd_token,
            self.kafka_sasl_password,
            self.kafka_sasl_username,
            self.kafka_bootstrap_servers,
            self.registry,
            self.buildkit_addr,
            self.argocd_url,
        )
        return tuple(value for value in candidates if value)


def _load_toml(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise FileNotFoundError(f"factory config not found: {path}")
    try:
        with path.open("rb") as handle:
            data = tomllib.load(handle)
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f"invalid factory config {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"invalid factory config {path}: root must be a table")
    return data


def _limits_from_toml(data: dict[str, Any]) -> RunLimits:
    raw_limits = data.get("limits")
    if raw_limits is None:
        return RunLimits()
    if not isinstance(raw_limits, dict):
        raise ValueError("[limits] must be a table")

    defaults = RunLimits()
    merged: dict[str, Any] = defaults.model_dump()
    merged["stages"] = {name: stage.model_dump() for name, stage in defaults.stages.items()}
    for key, value in raw_limits.items():
        if key == "stages":
            if not isinstance(value, dict):
                raise ValueError("[limits.stages] must be a table")
            for stage_name, stage_data in value.items():
                if not isinstance(stage_data, dict):
                    raise ValueError(f"[limits.stages.{stage_name}] must be a table")
                base_stage = merged["stages"].get(str(stage_name), StageLimits().model_dump())
                merged["stages"][str(stage_name)] = {**base_stage, **stage_data}
        else:
            merged[key] = value
    return RunLimits.model_validate(merged)


def _model_from_toml(data: dict[str, Any]) -> tuple[_ModelMode, str, dict[str, Any]]:
    raw_model = data.get("model", {})
    if not isinstance(raw_model, dict):
        raise ValueError("[model] must be a table")
    mode = raw_model.get("mode", "scripted")
    if mode not in _MODEL_MODES:
        raise ValueError("model.mode must be 'scripted' or 'live'")
    scenario = raw_model.get("scenario", DEFAULT_SCENARIO)
    if not isinstance(scenario, str):
        raise ValueError("fault_scenario_invalid: model.scenario must be a string")
    return mode, _validated_scenario(scenario, "model.scenario"), raw_model


def _validate_model_tables_shape(
    raw_model: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    providers_raw = raw_model.get("providers", {})
    if not isinstance(providers_raw, dict):
        raise ValueError("model.providers must be a table")
    for name, raw_provider in providers_raw.items():
        if not isinstance(raw_provider, dict):
            raise ValueError(f"model.providers.{name} must be a table")
    routes_raw = raw_model.get("routes", {})
    if not isinstance(routes_raw, dict):
        raise ValueError("model.routes must be a table")
    for name, raw_route in routes_raw.items():
        if not isinstance(raw_route, list) or any(not isinstance(item, str) for item in raw_route):
            raise ValueError(f"model.routes.{name} must be a list of strings")
    return providers_raw, routes_raw


def _parse_provider(name: str, raw: dict[str, Any]) -> tuple[ModelProviderConfig, bool]:
    if not _PROVIDER_NAME_RE.fullmatch(name):
        raise ValueError(f"model.providers name {name!r} must match [a-z0-9][a-z0-9_-]*")
    unknown = sorted(set(raw) - _PROVIDER_ALLOWED_FIELDS)
    if unknown:
        raise ValueError(
            f"model.providers.{name} contains unsupported field {unknown[0]!r}; "
            "provider keys must come from environment variables named by api_key_env"
        )
    kind = raw.get("kind")
    if not isinstance(kind, str) or kind not in _PROVIDER_KINDS:
        raise ValueError(f"model.providers.{name}.kind must be 'openai_compatible' or 'opencode'")
    raw_base_url = raw.get("base_url")
    if raw_base_url is not None and not isinstance(raw_base_url, str):
        raise ValueError(f"model.providers.{name}.base_url must be a string")
    base_url = raw_base_url.strip() if isinstance(raw_base_url, str) else ""
    if kind == "openai_compatible":
        if not base_url:
            raise ValueError(
                f"model.providers.{name} requires base_url for openai_compatible providers"
            )
    else:
        if raw_base_url is not None and not base_url:
            raise ValueError(f"model.providers.{name}.base_url must not be blank")
        base_url = base_url or OPENCODE_DEFAULT_BASE_URL

    raw_env = raw.get("api_key_env")
    explicit_env = raw_env is not None
    if explicit_env:
        if not isinstance(raw_env, str) or not raw_env.strip():
            raise ValueError(
                f"model.providers.{name}.api_key_env must be a non-blank environment variable name"
            )
        api_key_env = raw_env.strip()
    else:
        api_key_env = DEFAULT_API_KEY_ENV_BY_KIND[kind]
    provider = ModelProviderConfig(kind=kind, base_url=base_url, api_key_env=api_key_env)
    return provider, explicit_env


def _validate_route_target(route_key: str, target: Any) -> str:
    if not isinstance(target, str):
        raise ValueError(f"route {route_key} targets must be strings")
    if not target or not target.strip():
        raise ValueError(f"route {route_key} target must not be blank")
    if any(character.isspace() for character in target) or "," in target or ">" in target:
        raise ValueError(
            f"route {route_key} target {target!r} must not contain whitespace, comma or '>'"
        )
    if "/" not in target:
        raise ValueError(f"route {route_key} target {target!r} must be provider/model")
    provider, model = target.split("/", 1)
    if not provider or not model:
        raise ValueError(f"route {route_key} target {target!r} must be provider/model")
    if not _PROVIDER_NAME_RE.fullmatch(provider):
        raise ValueError(
            f"route {route_key} target {target!r} has invalid provider name {provider!r}"
        )
    return target


def _parse_route_targets(route_key: str, raw_targets: Any, source: str) -> list[str]:
    if not isinstance(raw_targets, list):
        raise ValueError(f"{source} route {route_key} must be a non-empty list")
    if not raw_targets:
        raise ValueError(f"{source} route {route_key} must not be empty")
    targets = [_validate_route_target(route_key, target) for target in raw_targets]
    if len(set(targets)) != len(targets):
        duplicate = next(target for target in targets if targets.count(target) > 1)
        raise ValueError(f"route {route_key} contains duplicate target {duplicate!r}")
    return targets


def _parse_routes(raw_routes: dict[str, Any]) -> dict[str, list[str]]:
    routes: dict[str, list[str]] = {}
    for key, raw_value in raw_routes.items():
        if key not in ROUTE_KEYS:
            allowed = ", ".join(ROUTE_KEYS)
            raise ValueError(f"model.routes.{key} is not an allowed route key; allowed: {allowed}")
        routes[key] = _parse_route_targets(key, raw_value, "model.routes")
    return routes


def _apply_route_env_overrides(
    env: Mapping[str, str], routes: dict[str, list[str]]
) -> tuple[dict[str, list[str]], bool]:
    merged = {key: list(value) for key, value in routes.items()}
    override_found = False
    for route_key, env_name in ROUTE_ENV_VARS.items():
        if env_name not in env:
            continue
        raw_value = env[env_name]
        if not raw_value.strip():
            raise ValueError(f"{env_name} must not be blank")
        merged[route_key] = _parse_route_targets(route_key, raw_value.split(","), env_name)
        override_found = True
    return merged, override_found


def _validate_route_references(
    providers: Mapping[str, ModelProviderConfig], routes: Mapping[str, list[str]]
) -> set[str]:
    referenced: set[str] = set()
    for route_key, targets in routes.items():
        for target in targets:
            provider_name = target.split("/", 1)[0]
            if provider_name not in providers:
                raise ValueError(
                    f"route {route_key} target {target!r} references undefined provider "
                    f"{provider_name!r}"
                )
            referenced.add(provider_name)
    return referenced


def _validate_stage_coverage(routes: Mapping[str, list[str]]) -> None:
    if "default" in routes:
        return
    missing = [stage for stage in MODEL_CALLING_STAGES if stage not in routes]
    if missing:
        raise ValueError(
            "live routing is missing routes for model-calling stage(s) "
            f"{', '.join(missing)} and no default route is configured"
        )


def _resolve_provider_keys(
    env: Mapping[str, str],
    providers: dict[str, tuple[ModelProviderConfig, bool]],
    referenced: set[str],
) -> dict[str, ModelProviderConfig]:
    resolved: dict[str, ModelProviderConfig] = {}
    for name, (provider, explicit_env) in providers.items():
        api_key: str | None = None
        if name in referenced:
            raw_key = env.get(provider.api_key_env)
            value = raw_key.strip() if isinstance(raw_key, str) and raw_key.strip() else None
            if provider.kind == "opencode" and value is None:
                raise ValueError(
                    f"active opencode provider {name!r} requires environment variable "
                    f"{provider.api_key_env}"
                )
            if provider.kind == "openai_compatible" and explicit_env and value is None:
                raise ValueError(
                    f"provider {name!r} requires environment variable {provider.api_key_env}"
                )
            api_key = value
        resolved[name] = provider.model_copy(update={"api_key": api_key})
    return resolved


def _env_path(env: Mapping[str, str], name: str, default: str) -> Path:
    value = env.get(name)
    if value is None:
        return Path(default)
    if not value.strip():
        raise ValueError(f"{name} must not be empty")
    return Path(value)


def _optional_env_text(env: Mapping[str, str], name: str) -> str | None:
    value = env.get(name)
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


def _optional_env_path(env: Mapping[str, str], name: str) -> Path | None:
    value = _optional_env_text(env, name)
    return Path(value) if value is not None else None


def _optional_env_positive_float(env: Mapping[str, str], name: str, default: float) -> float:
    value = _optional_env_text(env, name)
    if value is None:
        return default
    try:
        parsed = float(value)
    except ValueError as exc:
        raise ValueError(f"{name} must be a positive number") from exc
    if parsed <= 0:
        raise ValueError(f"{name} must be a positive number")
    return parsed


def _env_bool(env: Mapping[str, str], name: str, default: bool) -> bool:
    value = _optional_env_text(env, name)
    if value is None:
        return default
    normalized = value.lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"{name} must be a boolean (true/false)")


def load_config(config_path: str | Path | None = None) -> FactoryConfig:
    """Loads factory configuration from TOML and environment overrides."""
    env = os.environ
    data: dict[str, Any] = {}
    resolved_path: Path | None = None

    if config_path is not None:
        explicit_path = Path(config_path)
        data = _load_toml(explicit_path)
        resolved_path = explicit_path
    elif env.get(ENV_CONFIG):
        env_path = Path(env[ENV_CONFIG])
        data = _load_toml(env_path)
        resolved_path = env_path
    else:
        default_path = DEFAULT_CONFIG_PATH
        if default_path.is_file():
            data = _load_toml(default_path)
            resolved_path = default_path

    mode, scenario, raw_model = _model_from_toml(data)
    mode_env = env.get(ENV_MODEL_MODE)
    if mode_env is not None:
        normalized_mode = mode_env.strip()
        if normalized_mode == "scripted" or normalized_mode == "live":
            mode = normalized_mode
        else:
            raise ValueError(f"{ENV_MODEL_MODE} must be 'scripted' or 'live'")

    scenario_env = env.get(ENV_SCENARIO)
    if scenario_env is not None:
        scenario = _validated_scenario(scenario_env, ENV_SCENARIO)

    target_kind: Literal["local", "kubernetes"] = "local"
    target_env = env.get(ENV_TARGET)
    if target_env is not None:
        normalized_target = target_env.strip()
        if normalized_target not in {"local", "kubernetes"}:
            raise ValueError(f"{ENV_TARGET} must be 'local' or 'kubernetes'")
        target_kind = normalized_target  # type: ignore[assignment]

    limits = _limits_from_toml(data)
    runs_dir = _env_path(env, ENV_RUNS_DIR, DEFAULT_RUNS_DIR)
    fixtures_dir = _env_path(env, ENV_SCRIPTED_FIXTURES_DIR, DEFAULT_SCRIPTED_FIXTURES_DIR)
    lab_fields: dict[str, Any] = {
        "gitops_repo": _optional_env_path(env, ENV_GITOPS_REPO),
        "gitops_branch": _optional_env_text(env, ENV_GITOPS_BRANCH),
        "gitops_remote": _optional_env_text(env, ENV_GITOPS_REMOTE) or "origin",
        "gitops_token": _optional_env_text(env, ENV_GITOPS_TOKEN),
        "gitops_user": _optional_env_text(env, ENV_GITOPS_USER),
        "registry": _optional_env_text(env, ENV_REGISTRY),
        "buildkit_addr": _optional_env_text(env, ENV_BUILDKIT_ADDR),
        "buildctl_bin": _optional_env_text(env, ENV_BUILDCTL_BIN) or "buildctl",
        "kubectl_bin": _optional_env_text(env, ENV_KUBECTL_BIN) or "kubectl",
        "kubeconfig": _optional_env_path(env, ENV_KUBECONFIG),
        "argocd_url": _optional_env_text(env, ENV_ARGOCD_URL),
        "argocd_token": _optional_env_text(env, ENV_ARGOCD_TOKEN),
        "argocd_app": _optional_env_text(env, ENV_ARGOCD_APP),
        "argocd_verify_tls": _env_bool(env, ENV_ARGOCD_VERIFY_TLS, True),
        "wait_ready_timeout_s": _optional_env_positive_float(env, ENV_WAIT_READY_TIMEOUT_S, 300.0),
        "kafka_bootstrap_servers": _optional_env_text(env, ENV_KAFKA_BOOTSTRAP_SERVERS),
        "kafka_security_protocol": _optional_env_text(env, ENV_KAFKA_SECURITY_PROTOCOL),
        "kafka_sasl_mechanism": _optional_env_text(env, ENV_KAFKA_SASL_MECHANISM),
        "kafka_sasl_username": _optional_env_text(env, ENV_KAFKA_SASL_USERNAME),
        "kafka_sasl_password": _optional_env_text(env, ENV_KAFKA_SASL_PASSWORD),
    }

    providers_raw, routes_raw = _validate_model_tables_shape(raw_model)
    model_provider: _ProviderKind = "openai_compatible"
    model_alias = "scripted"
    base_url: str | None = None
    api_key: str | None = None
    providers: dict[str, ModelProviderConfig] = {}
    routes: dict[str, list[str]] = {}

    if mode == "scripted":
        # Structural table shape is validated above; live routing and keys are ignored.
        pass
    else:
        for env_name in ROUTE_ENV_VARS.values():
            if env_name in env and not env[env_name].strip():
                raise ValueError(f"{env_name} must not be blank")
        non_blank_route_override = any(
            env_name in env and bool(env[env_name].strip()) for env_name in ROUTE_ENV_VARS.values()
        )
        routing_configured = bool(providers_raw) or bool(routes_raw) or non_blank_route_override
        if routing_configured:
            parsed_providers: dict[str, tuple[ModelProviderConfig, bool]] = {}
            for name, raw_provider in providers_raw.items():
                parsed_providers[name] = _parse_provider(name, raw_provider)
            parsed_routes = _parse_routes(routes_raw)
            effective_routes, _ = _apply_route_env_overrides(env, parsed_routes)
            referenced = _validate_route_references(
                {name: provider for name, (provider, _explicit) in parsed_providers.items()},
                effective_routes,
            )
            _validate_stage_coverage(effective_routes)
            providers = _resolve_provider_keys(env, parsed_providers, referenced)
            routes = effective_routes
            model_alias = ""
        else:
            provider_env = env.get(ENV_LLM_PROVIDER)
            if provider_env is not None:
                normalized_provider = provider_env.strip()
                if normalized_provider not in _PROVIDER_KINDS:
                    raise ValueError(
                        f"{ENV_LLM_PROVIDER} must be 'openai_compatible' or 'opencode'"
                    )
                model_provider = normalized_provider  # type: ignore[assignment]
            found_alias = (env.get(ENV_LLM_MODEL) or "").strip()
            if not found_alias:
                raise ValueError(f"live model mode requires {ENV_LLM_MODEL}")
            model_alias = found_alias
            if model_provider == "opencode":
                found_base_url = (env.get(ENV_LLM_BASE_URL) or "").strip()
                base_url = found_base_url or OPENCODE_DEFAULT_BASE_URL
                if ENV_OPENCODE_API_KEY in env:
                    opencode_key = env[ENV_OPENCODE_API_KEY]
                    if not opencode_key.strip():
                        raise ValueError(
                            f"opencode live model mode requires {ENV_OPENCODE_API_KEY}"
                        )
                    api_key = opencode_key
                else:
                    legacy_key = env.get(ENV_LLM_API_KEY)
                    if legacy_key is not None and legacy_key.strip():
                        api_key = legacy_key
                    else:
                        raise ValueError(
                            f"opencode live model mode requires {ENV_OPENCODE_API_KEY} "
                            f"or {ENV_LLM_API_KEY}"
                        )
            else:
                found_base_url = (env.get(ENV_LLM_BASE_URL) or "").strip()
                if not found_base_url:
                    raise ValueError(f"live model mode requires {ENV_LLM_BASE_URL}")
                base_url = found_base_url
                api_key = env.get(ENV_LLM_API_KEY) or None

    return FactoryConfig(
        model_mode=mode,
        model_provider=model_provider,
        providers=providers,
        routes=routes,
        scenario=scenario,
        model_alias=model_alias,
        base_url=base_url,
        api_key=api_key,
        limits=limits,
        runs_dir=runs_dir,
        scripted_fixtures_dir=fixtures_dir,
        target_kind=target_kind,
        **lab_fields,
        config_path=resolved_path,
    )


def make_config_redactor(config: FactoryConfig) -> Redactor:
    """Builds the single redaction boundary for all factory outputs."""

    return Redactor(secret_values=list(config.secret_values()))


def _fault_plan_path(config: FactoryConfig) -> Path | None:
    candidate = Path(config.scripted_fixtures_dir).parent / "faults" / f"{config.scenario}.yaml"
    return candidate if candidate.is_file() else None


def validate_scripted_scenario(config: FactoryConfig) -> None:
    """Fails closed on invalid or missing scripted scenario before run state is created."""
    if not _SCENARIO_RE.fullmatch(config.scenario):
        raise ValueError("fault_scenario_invalid: scenario must be a lowercase slug")
    if config.model_mode == "scripted":
        scenario_dir = Path(config.scripted_fixtures_dir) / config.scenario
        if not scenario_dir.is_dir():
            raise ValueError(
                f"fault_scenario_invalid: scripted scenario not found: {config.scenario}"
            )


def make_model_adapter(config: FactoryConfig) -> tuple[ModelAdapter, str]:
    """Builds the configured adapter; scripted runs wrap a matching FaultPlan when present."""
    if not _SCENARIO_RE.fullmatch(config.scenario):
        raise ValueError("fault_scenario_invalid: scenario must be a lowercase slug")
    plan_path = _fault_plan_path(config)
    if config.model_mode == "scripted":
        adapter: ModelAdapter = ScriptedAdapter(config.scripted_fixtures_dir)
        adapter_name = "scripted"
        if plan_path is not None:
            plan = load_fault_plan(plan_path, expected_scenario=config.scenario)
            return FaultInjectingAdapter(adapter, FaultController(plan)), "fault_injecting"
        return adapter, adapter_name
    if plan_path is not None:
        raise ValueError("fault_plan_invalid: fault injection requires scripted model mode")
    if config.providers or config.routes:
        adapters: dict[str, ModelAdapter] = {}
        referenced = {
            target.split("/", 1)[0]
            for targets in config.routes.values()
            for target in targets
            if "/" in target
        }
        for name in sorted(referenced):
            provider = config.providers.get(name)
            if provider is None:
                raise ValueError(f"route references undefined provider {name!r}")
            if provider.kind == "opencode":
                adapters[name] = OpenCodeAdapter(
                    base_url=provider.base_url or OPENCODE_DEFAULT_BASE_URL,
                    model="",
                    api_key=provider.api_key or "",
                )
            else:
                if not provider.base_url:
                    raise ValueError(f"provider {name!r} requires base_url")
                adapters[name] = OpenAICompatibleAdapter(
                    base_url=provider.base_url,
                    model="",
                    api_key=provider.api_key or "",
                )
        return RoutingAdapter(config.routes, adapters), "router"
    if not config.model_alias:
        raise ValueError(f"live model mode requires {ENV_LLM_MODEL}")
    if config.model_provider == "opencode":
        adapter = OpenCodeAdapter(
            base_url=config.base_url or OPENCODE_DEFAULT_BASE_URL,
            model=config.model_alias,
            api_key=config.api_key or "",
        )
        return adapter, "opencode"
    if not config.base_url:
        raise ValueError(f"live model mode requires {ENV_LLM_BASE_URL}")
    adapter = OpenAICompatibleAdapter(
        base_url=config.base_url,
        model=config.model_alias,
        api_key=config.api_key or "",
    )
    return adapter, "openai_compatible"


__all__ = [
    "DEFAULT_CONFIG_PATH",
    "MODEL_CALLING_STAGES",
    "OPENCODE_DEFAULT_BASE_URL",
    "ROUTE_ENV_VARS",
    "ROUTE_KEYS",
    "FactoryConfig",
    "ModelProviderConfig",
    "load_config",
    "make_config_redactor",
    "make_model_adapter",
    "validate_scripted_scenario",
]
