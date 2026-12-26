"""Chart parity contract between generated deploy/k8s manifests and the lab shared chart."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import yaml

DEFAULT_SHARED_CHART_DIR = Path(__file__).resolve().parents[5] / "fixtures" / "lab_shared_chart"

_RANGE_RE = re.compile(
    r"\{\{-?\s*range\s+\$key,\s*\$value\s*:=\s*\.Values\.config\s*-?\}\}\n"
    r"(.*?)\{\{-?\s*end\s*-?\}\}",
    re.DOTALL,
)
_DASHBOARD_JSON_RE = re.compile(
    r"\{\{\s*\.Values\.dashboard\s*\|\s*toJson\s*\|\s*indent\s+(\d+)\s*\}\}"
)
_SCALAR_RE = re.compile(r"\{\{\s*\.Values\.([A-Za-z0-9_.]+)\s*\}\}")


def resolve_shared_chart_dir(chart_dir: str | Path | None = None) -> Path:
    """Resolves the configured lab shared chart directory, falling back to the fixture."""

    if chart_dir is not None:
        return Path(chart_dir)
    configured = os.environ.get("FACTORY_SHARED_CHART_DIR", "").strip()
    return Path(configured) if configured else DEFAULT_SHARED_CHART_DIR


def _load_yaml(path: Path) -> dict[str, Any]:
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(document, dict):
        raise ValueError(f"{path.name} is not a YAML object")
    return document


def load_generated_manifests(workspace: Path, service_name: str) -> dict[str, dict[str, Any]]:
    """Loads generated deploy/k8s manifests keyed by logical manifest kind."""

    del service_name
    deploy_dir = workspace / "deploy" / "k8s"
    expected = {
        "deployment": "deployment.yaml",
        "service": "service.yaml",
        "configmap": "configmap.yaml",
        "dashboard": "dashboard-configmap.yaml",
    }
    manifests: dict[str, dict[str, Any]] = {}
    for key, filename in expected.items():
        path = deploy_dir / filename
        if not path.is_file():
            raise ValueError(f"missing generated manifest: deploy/k8s/{filename}")
        manifests[key] = _load_yaml(path)
    return manifests


def _manifest_drift(
    manifests: dict[str, dict[str, Any]],
    service_name: str,
    expected_dashboard: dict[str, Any],
    *,
    image_validator: Callable[[str], bool],
    image_error: str,
) -> list[str]:
    problems: list[str] = []
    prefix = service_name.upper().replace("-", "_")
    labels = {
        "app.kubernetes.io/name": service_name,
        "app.kubernetes.io/component": "api",
    }

    deployment = manifests["deployment"]
    metadata = deployment.get("metadata", {})
    spec = deployment.get("spec", {})
    template = spec.get("template", {})
    pod_metadata = template.get("metadata", {})
    pod_spec = template.get("spec", {})
    containers = pod_spec.get("containers", [])
    container = containers[0] if isinstance(containers, list) and containers else {}
    _require(deployment.get("apiVersion") == "apps/v1", "deployment apiVersion", problems)
    _require(deployment.get("kind") == "Deployment", "deployment kind", problems)
    _require(metadata.get("name") == service_name, "deployment name", problems)
    _require(
        all(metadata.get("labels", {}).get(k) == v for k, v in labels.items()),
        "deployment labels",
        problems,
    )
    _require(spec.get("replicas") == 1, "deployment replicas=1", problems)
    _require(
        spec.get("selector", {}).get("matchLabels") == labels,
        "deployment selector labels",
        problems,
    )
    _require(
        all(pod_metadata.get("labels", {}).get(k) == v for k, v in labels.items()),
        "deployment pod labels",
        problems,
    )
    annotations = pod_metadata.get("annotations", {})
    _require(annotations.get("prometheus.io/scrape") == "true", "scrape annotation", problems)
    _require(annotations.get("prometheus.io/port") == "8000", "scrape port annotation", problems)
    _require(
        annotations.get("prometheus.io/path") == "/metrics", "scrape path annotation", problems
    )
    _require(
        pod_spec.get("securityContext", {}).get("runAsNonRoot") is True, "pod non-root", problems
    )
    _require(
        pod_spec.get("securityContext", {}).get("runAsUser") == 10001, "pod uid 10001", problems
    )
    _require(container.get("name") == "api", "container name api", problems)
    _require(
        image_validator(str(container.get("image", ""))),
        image_error,
        problems,
    )
    ports = container.get("ports", [])
    _require(
        any(
            isinstance(port, dict)
            and port.get("name") == "http"
            and port.get("containerPort") == 8000
            for port in ports
        )
        if isinstance(ports, list)
        else False,
        "container port 8000",
        problems,
    )
    env_from = container.get("envFrom", [])
    _require(
        any(
            isinstance(item, dict)
            and item.get("configMapRef", {}).get("name") == f"{service_name}-config"
            for item in env_from
        )
        if isinstance(env_from, list)
        else False,
        "configMapRef envFrom",
        problems,
    )
    _require(
        any(
            isinstance(item, dict) and item.get("secretRef", {}).get("name") == "kafka-connection"
            for item in env_from
        )
        if isinstance(env_from, list)
        else False,
        "kafka-connection secretRef",
        problems,
    )
    readiness = container.get("readinessProbe", {}).get("httpGet", {})
    liveness = container.get("livenessProbe", {}).get("httpGet", {})
    _require(readiness.get("path") == "/health/ready", "readiness probe path", problems)
    _require(readiness.get("port") == 8000, "readiness probe port", problems)
    _require(liveness.get("path") == "/health/live", "liveness probe path", problems)
    _require(liveness.get("port") == 8000, "liveness probe port", problems)
    _require(
        container.get("securityContext", {}).get("allowPrivilegeEscalation") is False,
        "allowPrivilegeEscalation false",
        problems,
    )
    _require(
        container.get("securityContext", {}).get("runAsNonRoot") is True,
        "container non-root",
        problems,
    )
    _require(
        container.get("securityContext", {}).get("runAsUser") == 10001,
        "container uid 10001",
        problems,
    )

    service = manifests["service"]
    service_spec = service.get("spec", {})
    _require(service.get("apiVersion") == "v1", "service apiVersion", problems)
    _require(service.get("kind") == "Service", "service kind", problems)
    _require(service.get("metadata", {}).get("name") == service_name, "service name", problems)
    _require(service_spec.get("type") == "ClusterIP", "service type ClusterIP", problems)
    _require(service_spec.get("selector") == labels, "service selector labels", problems)
    service_ports = service_spec.get("ports", [])
    _require(
        any(
            isinstance(port, dict)
            and port.get("name") == "http"
            and port.get("port") == 80
            and port.get("targetPort") == 8000
            for port in service_ports
        )
        if isinstance(service_ports, list)
        else False,
        "service port 80 -> 8000",
        problems,
    )

    configmap = manifests["configmap"]
    _require(configmap.get("apiVersion") == "v1", "configmap apiVersion", problems)
    _require(configmap.get("kind") == "ConfigMap", "configmap kind", problems)
    _require(
        configmap.get("metadata", {}).get("name") == f"{service_name}-config",
        "configmap name",
        problems,
    )
    _require(
        all(configmap.get("metadata", {}).get("labels", {}).get(k) == v for k, v in labels.items()),
        "configmap labels",
        problems,
    )
    data = configmap.get("data", {})
    _require(data.get(f"{prefix}_API_HOST") == "0.0.0.0", "config API_HOST", problems)
    _require(data.get(f"{prefix}_API_PORT") == "8000", "config API_PORT", problems)
    _require(data.get(f"{prefix}_LOG_LEVEL") == "INFO", "config LOG_LEVEL", problems)

    dashboard_cm = manifests["dashboard"]
    _require(dashboard_cm.get("apiVersion") == "v1", "dashboard configmap apiVersion", problems)
    _require(dashboard_cm.get("kind") == "ConfigMap", "dashboard configmap kind", problems)
    _require(
        dashboard_cm.get("metadata", {}).get("name") == f"{service_name}-dashboard",
        "dashboard configmap name",
        problems,
    )
    dashboard_labels = dashboard_cm.get("metadata", {}).get("labels", {})
    _require(
        all(dashboard_labels.get(k) == v for k, v in labels.items()),
        "dashboard labels",
        problems,
    )
    _require(dashboard_labels.get("grafana_dashboard") == "1", "grafana_dashboard label", problems)
    dashboard_data = dashboard_cm.get("data", {})
    dashboard_key = f"{service_name}-dashboard.json"
    _require(dashboard_key in dashboard_data, "dashboard data key", problems)
    try:
        embedded = json.loads(str(dashboard_data.get(dashboard_key, "")))
        _require(embedded == expected_dashboard, "dashboard JSON parity", problems)
    except json.JSONDecodeError, TypeError:
        problems.append("dashboard JSON missing or invalid")
    return problems


def _require(condition: bool, message: str, problems: list[str]) -> None:
    if not condition:
        problems.append(message)


def generated_manifest_drift(workspace: Path, service_name: str) -> list[str]:
    """Checks generated Deployment, Service, probes, scrape, config and dashboard fields."""

    try:
        manifests = load_generated_manifests(workspace, service_name)
        dashboard_file = workspace / "dashboards" / f"{service_name}.json"
        expected_dashboard = json.loads(dashboard_file.read_text(encoding="utf-8"))
    except (OSError, ValueError, yaml.YAMLError, json.JSONDecodeError) as exc:
        return [str(exc)]
    if not isinstance(expected_dashboard, dict):
        return ["dashboard JSON is not an object"]
    return _manifest_drift(
        manifests,
        service_name,
        expected_dashboard,
        image_validator=lambda image: image.startswith(f"factory/{service_name}:placeholder"),
        image_error="placeholder image",
    )


def _lookup_value(values: dict[str, Any], dotted: str) -> Any:
    current: Any = values
    for part in dotted.split("."):
        if not isinstance(current, dict) or part not in current:
            raise ValueError(f"shared chart references missing value: {dotted}")
        current = current[part]
    return current


def _render_fixture_template(text: str, values: dict[str, Any]) -> str:
    config = values.get("config", {})

    def replace_range(match: re.Match[str]) -> str:
        if not isinstance(config, dict):
            raise ValueError("shared chart config value is not a mapping")
        inner = match.group(1)
        rendered_lines: list[str] = []
        for key in sorted(config):
            line = inner.replace("{{ $key }}", str(key)).replace(
                "{{ $value | quote }}", json.dumps(str(config[key]))
            )
            rendered_lines.append(line.rstrip("\n"))
        return "\n".join(rendered_lines) + "\n"

    text = _RANGE_RE.sub(replace_range, text)

    def replace_dashboard(match: re.Match[str]) -> str:
        indent = int(match.group(1))
        dashboard = values.get("dashboard")
        if not isinstance(dashboard, dict):
            raise ValueError("shared chart dashboard value is not a mapping")
        rendered = json.dumps(dashboard, indent=2, sort_keys=True)
        return "\n".join(" " * indent + line for line in rendered.splitlines())

    text = _DASHBOARD_JSON_RE.sub(replace_dashboard, text)

    def replace_scalar(match: re.Match[str]) -> str:
        value = _lookup_value(values, match.group(1))
        if isinstance(value, bool):
            return "true" if value else "false"
        if isinstance(value, (dict, list)):
            raise ValueError(f"unsupported shared chart value expression: {match.group(1)}")
        return str(value)

    text = _SCALAR_RE.sub(replace_scalar, text)
    if "{{" in text or "}}" in text:
        raise ValueError("unsupported shared chart template syntax")
    return text


def render_shared_chart(chart_dir: Path, values: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Renders the shared chart with Helm when present, else the fixture mini-renderer."""

    chart_dir = Path(chart_dir)
    templates_dir = chart_dir / "templates"
    if not templates_dir.is_dir():
        raise ValueError(f"missing shared chart templates: {templates_dir}")
    helm_bin = shutil.which("helm")
    documents: list[dict[str, Any]] = []
    if helm_bin:
        with tempfile.TemporaryDirectory(prefix="factory-parity-helm-") as temp_dir:
            values_file = Path(temp_dir) / "values.yaml"
            values_file.write_text(json.dumps(values, indent=2, sort_keys=True), encoding="utf-8")
            completed = subprocess.run(
                [helm_bin, "template", "parity", str(chart_dir), "-f", str(values_file)],
                capture_output=True,
                text=True,
                check=False,
                timeout=30,
            )
            if completed.returncode != 0:
                raise ValueError("helm template failed for shared chart")
            for document in yaml.safe_load_all(completed.stdout):
                if isinstance(document, dict):
                    documents.append(document)
    else:
        templates = {
            "deployment": "deployment.yaml",
            "service": "service.yaml",
            "configmap": "configmap.yaml",
            "dashboard": "dashboard-configmap.yaml",
        }
        for filename in templates.values():
            path = templates_dir / filename
            if not path.is_file():
                raise ValueError(f"missing shared chart template: {filename}")
            rendered_text = _render_fixture_template(path.read_text(encoding="utf-8"), values)
            document = yaml.safe_load(rendered_text)
            if not isinstance(document, dict):
                raise ValueError(f"shared chart template did not render an object: {filename}")
            documents.append(document)
    manifests: dict[str, dict[str, Any]] = {}
    for document in documents:
        kind = document.get("kind")
        name = str(document.get("metadata", {}).get("name", ""))
        if kind == "Deployment":
            manifests["deployment"] = document
        elif kind == "Service":
            manifests["service"] = document
        elif kind == "ConfigMap" and name.endswith("-dashboard"):
            manifests["dashboard"] = document
        elif kind == "ConfigMap":
            manifests["configmap"] = document
    missing = {"deployment", "service", "configmap", "dashboard"} - set(manifests)
    if missing:
        raise ValueError("shared chart rendered missing manifests: " + ", ".join(sorted(missing)))
    return manifests


def _sample_chart_values(service_name: str) -> tuple[dict[str, Any], str, str]:
    sample_tag = "sha-" + "0" * 64
    sample_digest = "sha256:" + "0" * 64
    repository = "registry.invalid/factory"
    prefix = service_name.upper().replace("-", "_")
    values: dict[str, Any] = {
        "serviceName": service_name,
        "image": {
            "repository": repository,
            "tag": sample_tag,
            "digest": sample_digest,
        },
        "config": {
            f"{prefix}_API_HOST": "0.0.0.0",
            f"{prefix}_API_PORT": "8000",
            f"{prefix}_LOG_LEVEL": "INFO",
        },
        "dashboard": {
            "uid": f"{service_name.replace('-', '_')}-overview",
            "title": service_name,
            "schemaVersion": 39,
            "version": 1,
            "tags": [service_name, "factory"],
            "refresh": "30s",
            "panels": [
                {
                    "id": 1,
                    "type": "timeseries",
                    "title": "HTTP requests",
                    "gridPos": {"h": 8, "w": 12, "x": 0, "y": 0},
                    "targets": [
                        {
                            "refId": "A",
                            "expr": (
                                f'sum(rate(http_requests_total{{service="{service_name}"}}[5m]))'
                            ),
                        }
                    ],
                }
            ],
        },
    }
    return values, sample_tag, sample_digest


def shared_chart_drift(chart_dir: str | Path | None = None) -> list[str]:
    """Renders and validates the lab-owned shared chart against the required contract."""

    chart_dir = resolve_shared_chart_dir(chart_dir)
    problems: list[str] = []
    chart_file = chart_dir / "Chart.yaml"
    values_file = chart_dir / "values.yaml"
    if not chart_file.is_file():
        return [f"missing shared chart Chart.yaml: {chart_dir}"]
    if not values_file.is_file():
        return [f"missing shared chart values.yaml: {chart_dir}"]
    try:
        chart = _load_yaml(chart_file)
        values_declared = _load_yaml(values_file)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        return [str(exc)]
    _require(chart.get("name") == "golden-path-service", "shared chart name", problems)
    _require(
        isinstance(values_declared.get("serviceName"), str),
        "shared chart serviceName value",
        problems,
    )
    image_declared = values_declared.get("image")
    _require(isinstance(image_declared, dict), "shared chart image values", problems)
    if isinstance(image_declared, dict):
        for key in ("repository", "tag", "digest"):
            _require(key in image_declared, f"shared chart image.{key} value", problems)
    _require(
        isinstance(values_declared.get("config"), dict),
        "shared chart config value",
        problems,
    )
    _require(
        isinstance(values_declared.get("dashboard"), dict),
        "shared chart dashboard value",
        problems,
    )
    sample_values, sample_tag, sample_digest = _sample_chart_values("sample-service")
    try:
        manifests = render_shared_chart(chart_dir, sample_values)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        return [*problems, f"shared chart render failed: {exc}"]
    repository = str(sample_values["image"]["repository"])
    rendered_drift = _manifest_drift(
        manifests,
        "sample-service",
        sample_values["dashboard"],
        image_validator=lambda image: all(
            part in image for part in (repository, sample_tag, sample_digest)
        ),
        image_error="shared chart image tag/digest reference",
    )
    return [*problems, *[f"shared chart rendered: {item}" for item in rendered_drift]]


def chart_parity_drift(
    workspace: Path,
    service_name: str,
    chart_dir: str | Path | None = None,
) -> list[str]:
    """Returns parity drift between generated manifests and the shared chart contract."""

    resolved_chart = resolve_shared_chart_dir(chart_dir)
    problems = [
        *generated_manifest_drift(workspace, service_name),
        *shared_chart_drift(resolved_chart),
    ]
    try:
        generated = load_generated_manifests(workspace, service_name)
        expected_dashboard = json.loads(
            (workspace / "dashboards" / f"{service_name}.json").read_text(encoding="utf-8")
        )
        config = generated["configmap"].get("data")
        if not isinstance(config, dict) or not isinstance(expected_dashboard, dict):
            raise ValueError("generated config/dashboard missing")
        sample_tag = "sha-" + "1" * 64
        sample_digest = "sha256:" + "1" * 64
        repository = "registry.invalid/factory"
        chart_values = {
            "serviceName": service_name,
            "image": {
                "repository": repository,
                "tag": sample_tag,
                "digest": sample_digest,
            },
            "config": config,
            "dashboard": expected_dashboard,
        }
        rendered = render_shared_chart(resolved_chart, chart_values)
        problems.extend(
            f"shared chart rendered with release values: {item}"
            for item in _manifest_drift(
                rendered,
                service_name,
                expected_dashboard,
                image_validator=lambda image: all(
                    part in image for part in (repository, sample_tag, sample_digest)
                ),
                image_error="shared chart image tag/digest reference",
            )
        )
    except (OSError, ValueError, yaml.YAMLError, json.JSONDecodeError) as exc:
        problems.append(f"shared chart release-values render failed: {exc}")
    return problems


__all__ = [
    "DEFAULT_SHARED_CHART_DIR",
    "chart_parity_drift",
    "generated_manifest_drift",
    "load_generated_manifests",
    "render_shared_chart",
    "resolve_shared_chart_dir",
    "shared_chart_drift",
]
