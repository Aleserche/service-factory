"""Factory configuration loading from config/factory.toml plus environment overrides."""

from __future__ import annotations

import os
import tomllib
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

from factory_harness.limits import RunLimits, StageLimits
from factory_harness.model import ModelAdapter, OpenAICompatibleAdapter, ScriptedAdapter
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

_ModelMode = Literal["scripted", "live"]
_MODEL_MODES: tuple[_ModelMode, ...] = ("scripted", "live")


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
    config_path: Path | None = None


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
    if not isinstance(scenario, str) or not scenario.strip():
        raise ValueError("model.scenario must be a non-empty string")
    return mode, scenario.strip()


def _env_path(env: Mapping[str, str], name: str, default: str) -> Path:
    value = env.get(name)
    if value is None:
        return Path(default)
    if not value.strip():
        raise ValueError(f"{name} must not be empty")
    return Path(value)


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
        normalized_scenario = scenario_env.strip()
        if not normalized_scenario:
            raise ValueError(f"{ENV_SCENARIO} must not be empty")
        scenario = normalized_scenario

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
        config_path=resolved_path,
    )


def make_model_adapter(config: FactoryConfig) -> tuple[ModelAdapter, str]:
    """Builds the configured model adapter and its bounded catalog name."""
    if config.model_mode == "scripted":
        return ScriptedAdapter(config.scripted_fixtures_dir), "scripted"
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
    "make_model_adapter",
]
