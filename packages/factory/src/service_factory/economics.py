"""Factory-side wiring for per-run economic reports."""

from __future__ import annotations

import os
from pathlib import Path

from factory_harness.economics.aggregation import load_acceptance_file
from factory_harness.economics.pricing import PricingCatalog, load_pricing_catalog
from factory_harness.economics.report import write_economics_files
from factory_harness.redaction import Redactor
from factory_harness.state.store import RunStore

ENV_PRICING_FILE = "FACTORY_PRICING_FILE"
ENV_ACCEPTANCE_FILE = "FACTORY_ACCEPTANCE_FILE"


def _optional_env_path(name: str) -> Path | None:
    value = os.environ.get(name)
    if value is None:
        return None
    stripped = value.strip()
    if not stripped:
        raise ValueError(f"{name} must not be blank")
    return Path(stripped)


def load_configured_pricing() -> PricingCatalog | None:
    path = _optional_env_path(ENV_PRICING_FILE)
    return load_pricing_catalog(path) if path is not None else None


def load_configured_acceptance() -> dict[str, dict[str, object]] | None:
    path = _optional_env_path(ENV_ACCEPTANCE_FILE)
    return load_acceptance_file(path) if path is not None else None


def write_run_economics(
    run_dir: str | Path,
    store: RunStore,
    run_id: str,
    redactor: Redactor,
) -> tuple[Path, Path]:
    """Writes this run's economics.json/economics.md using optional external inputs."""
    pricing = load_configured_pricing()
    acceptance = load_configured_acceptance()
    return write_economics_files(
        run_dir,
        store,
        run_id,
        pricing=pricing,
        acceptance=acceptance,
        redactor=redactor,
    )


__all__ = [
    "ENV_ACCEPTANCE_FILE",
    "ENV_PRICING_FILE",
    "load_configured_acceptance",
    "load_configured_pricing",
    "write_run_economics",
]
