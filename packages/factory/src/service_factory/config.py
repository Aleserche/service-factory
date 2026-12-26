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
from factory_harness.model import ModelAdapter, OpenAICompatibleAdapter, ScriptedAdapter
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

_ModelMode = Literal["scripted", "live"]
_MODEL_MODES: tuple[_ModelMode, ...] = ("scripted", "live")
_SCENARIO_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")


def _validated_scenario(value: str, source: str) -> str:
    normalized = value.strip()
    if not normalized or not _SCENARIO_RE.fullmatch(normalized):
        raise ValueError(f"fault_scenario_invalid: {source} must be a lowercase scenario slug")
    return normalized


class FactoryConfig(BaseModel):
    """Runtime configuration for the factory CLI and pipeline."""

    model_config = ConfigDict(extra="forbid")

    model_mode: Literal["scripted", "live"] = "scripted"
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

    def secret_values(self) -> tuple[str, ...]:
        """Returns configured secret/private values that must be redacted from outputs."""
        candidates = (
            self.api_key,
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


def _model_from_toml(data: dict[str, Any]) -> tuple[_ModelMode, str]:
    raw_model = data.get("model", {})
    if not isinstance(raw_model, dict):
        raise ValueError("[model] must be a table")
    mode = raw_model.get("mode", "scripted")
    if mode not in _MODEL_MODES:
        raise ValueError("model.mode must be 'scripted' or 'live'")
    scenario = raw_model.get("scenario", DEFAULT_SCENARIO)
    if not isinstance(scenario, str):
        raise ValueError("fault_scenario_invalid: model.scenario must be a string")
    return mode, _validated_scenario(scenario, "model.scenario")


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

    mode, scenario = _model_from_toml(data)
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

    model_alias = "scripted"
    base_url: str | None = None
    api_key: str | None = None
    if mode == "live":
        found_alias = (env.get(ENV_LLM_MODEL) or "").strip()
        if not found_alias:
            raise ValueError(f"live model mode requires {ENV_LLM_MODEL}")
        found_base_url = (env.get(ENV_LLM_BASE_URL) or "").strip()
        if not found_base_url:
            raise ValueError(f"live model mode requires {ENV_LLM_BASE_URL}")
        model_alias = found_alias
        base_url = found_base_url
        api_key = env.get(ENV_LLM_API_KEY) or None

    return FactoryConfig(
        model_mode=mode,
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
    if not config.model_alias:
        raise ValueError(f"live model mode requires {ENV_LLM_MODEL}")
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
    "FactoryConfig",
    "load_config",
    "make_config_redactor",
    "make_model_adapter",
    "validate_scripted_scenario",
]
