"""Canonical release-target action scope documents and digests for approvals."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from factory_harness.digests import canonical_sha256

if TYPE_CHECKING:
    from service_factory.config import FactoryConfig

SCOPE_SCHEMA_VERSION = "1"

LOCAL_TARGET_ACTIONS: tuple[str, ...] = (
    "build_image",
    "deploy_local_compose",
    "wait_ready",
    "smoke",
    "observability_check",
)
KUBERNETES_TARGET_ACTIONS: tuple[str, ...] = (
    "build_and_push_image",
    "commit_gitops",
    "push_gitops_branch",
    "read_argocd_status",
    "wait_ready",
    "smoke",
    "observability_check",
)


def _optional_text(value: str | None) -> str | None:
    if value is None:
        return None
    return value if value != "" else None


def _resolved_path(value: Path | None) -> str | None:
    if value is None or str(value) == "":
        return None
    return str(Path(value).resolve())


def _resolved_path_value(value: Path | None) -> Path | None:
    if value is None or str(value) == "":
        return None
    return Path(value).resolve()


def resolve_target_scope_config(config: FactoryConfig) -> FactoryConfig:
    """Returns a copy with scoped repository and kubeconfig paths resolved once."""

    return config.model_copy(
        update={
            "gitops_repo": _resolved_path_value(config.gitops_repo),
            "kubeconfig": _resolved_path_value(config.kubeconfig),
        }
    )


def target_scope_redaction_values(config: FactoryConfig) -> tuple[str, ...]:
    """Returns configured scoped values that must not leak into approval metadata."""

    values: list[str] = []

    def add(value: str | None) -> None:
        if value is None:
            return
        text = str(value)
        if text and text not in values:
            values.append(text)

    def add_path(value: Path | None) -> None:
        if value is None or str(value) == "":
            return
        add(str(value))
        add(_resolved_path(value))

    if config.registry:
        add(config.registry)
        add(config.registry.rstrip("/"))
    add(config.buildkit_addr)
    add_path(config.gitops_repo)
    add(config.gitops_branch)
    add(config.gitops_remote)
    add(config.argocd_url)
    add(config.argocd_app)
    add_path(config.kubeconfig)
    return tuple(values)


def _path_text(value: Path | None) -> str | None:
    if value is None or str(value) == "":
        return None
    return str(value)


def _kubernetes_parameters_resolved(config: FactoryConfig) -> dict[str, str | None]:
    registry = _optional_text(config.registry)
    kafka_endpoint = _optional_text(config.kafka_bootstrap_servers)
    return {
        "registry": registry.rstrip("/") if registry is not None else None,
        "buildkit_addr": _optional_text(config.buildkit_addr),
        "gitops_repo": _path_text(config.gitops_repo),
        "gitops_branch": _optional_text(config.gitops_branch),
        "gitops_remote": _optional_text(config.gitops_remote),
        "argocd_url": _optional_text(config.argocd_url),
        "argocd_app": _optional_text(config.argocd_app),
        "kubeconfig": _path_text(config.kubeconfig),
        "kafka_endpoint_digest": canonical_sha256(kafka_endpoint) if kafka_endpoint else None,
    }


def _target_scope_document_resolved(config: FactoryConfig) -> dict[str, Any]:
    if config.target_kind == "kubernetes":
        return {
            "schema_version": SCOPE_SCHEMA_VERSION,
            "target_kind": "kubernetes",
            "actions": list(KUBERNETES_TARGET_ACTIONS),
            "parameters": _kubernetes_parameters_resolved(config),
        }
    return {
        "schema_version": SCOPE_SCHEMA_VERSION,
        "target_kind": "local",
        "actions": list(LOCAL_TARGET_ACTIONS),
        "parameters": {},
    }


def target_scope_document(config: FactoryConfig) -> dict[str, Any]:
    """Returns the canonical approval scope document for the configured release target."""

    return _target_scope_document_resolved(resolve_target_scope_config(config))


def target_scope_digest(config: FactoryConfig) -> str:
    """Returns the canonical SHA-256 digest of the configured target action scope."""

    return canonical_sha256(target_scope_document(config))


def resolved_target_scope_digest(config: FactoryConfig) -> str:
    """Hashes a config whose scoped paths were already resolved once."""

    return canonical_sha256(_target_scope_document_resolved(config))


__all__ = [
    "KUBERNETES_TARGET_ACTIONS",
    "LOCAL_TARGET_ACTIONS",
    "SCOPE_SCHEMA_VERSION",
    "resolve_target_scope_config",
    "resolved_target_scope_digest",
    "target_scope_digest",
    "target_scope_document",
    "target_scope_redaction_values",
]
