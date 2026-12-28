"""Deterministic golden-path rendering."""

from service_factory.render.renderer import (
    CONTRACT_TEST_REL,
    RUNTIME_TEST_REL,
    TEMPLATES_DIR,
    RenderError,
    RenderResult,
    render_contract_test_source,
    render_runtime_test_source,
    render_workspace,
)

__all__ = [
    "CONTRACT_TEST_REL",
    "RUNTIME_TEST_REL",
    "TEMPLATES_DIR",
    "RenderError",
    "RenderResult",
    "render_contract_test_source",
    "render_runtime_test_source",
    "render_workspace",
]
