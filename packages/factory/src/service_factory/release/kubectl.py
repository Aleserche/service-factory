"""Read-only kubectl client and localhost port-forward handle for KubernetesTarget."""

from __future__ import annotations

import json
import re
import socket
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from factory_harness.redaction import Redactor

from service_factory.release.process import CommandResult, run_command, safe_environment

_DNS_LABEL_RE = re.compile(r"^[a-z0-9](?:[-a-z0-9]*[a-z0-9])?$")
_SHA256_RE = re.compile(r"sha256:[0-9a-f]{64}")
_ALLOWED_READ_VERBS = frozenset({"get", "port-forward"})


class KubectlClientError(RuntimeError):
    """Raised when a read-only kubectl operation or port-forward fails."""


class PortForwardHandle(Protocol):
    """Handle to a running localhost port-forward process."""

    local_port: int

    def close(self) -> None: ...


class KubectlClient(Protocol):
    """Read-only cluster inspection and localhost port-forward seam."""

    def read_deployment_state(
        self, *, namespace: str, service: str, timeout_s: float
    ) -> dict[str, Any]: ...

    def read_configmap(
        self, *, namespace: str, name: str, timeout_s: float
    ) -> dict[str, Any] | None: ...

    def open_port_forward(
        self, *, namespace: str, service: str, local_port: int, timeout_s: float
    ) -> PortForwardHandle: ...


def _validate_k8s_name(value: str, label: str) -> str:
    if not _DNS_LABEL_RE.fullmatch(value):
        raise KubectlClientError(f"invalid Kubernetes {label}")
    return value


def _image_digests_from_pods(pods_document: dict[str, Any]) -> list[str]:
    """Extracts observed digests only from Running containers with an imageID."""

    digests: set[str] = set()
    items = pods_document.get("items")
    if not isinstance(items, list):
        return []
    for item in items:
        if not isinstance(item, dict):
            continue
        status = item.get("status")
        if not isinstance(status, dict) or status.get("phase") != "Running":
            continue
        statuses = status.get("containerStatuses")
        if not isinstance(statuses, list):
            continue
        for container_status in statuses:
            if not isinstance(container_status, dict):
                continue
            state = container_status.get("state")
            running = state.get("running") if isinstance(state, dict) else None
            if not isinstance(running, dict) or not running:
                continue
            image_id = container_status.get("imageID")
            if isinstance(image_id, str):
                digests.update(_SHA256_RE.findall(image_id))
    return sorted(digests)


@dataclass
class CliPortForwardHandle:
    """Port-forward handle backed by a kubectl subprocess."""

    local_port: int
    process: subprocess.Popen[str]
    _closed: bool = False

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=5.0)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=5.0)
        output = self.process.stdout
        if output is not None:
            try:
                output.close()
            except OSError:
                pass


class KubectlCliClient:
    """Kubectl implementation restricted to get reads and port-forward only."""

    def __init__(
        self,
        *,
        kubeconfig: str | Path,
        kubectl_bin: str = "kubectl",
        redactor: Redactor | None = None,
    ) -> None:
        self.kubeconfig = Path(kubeconfig)
        self.kubectl_bin = kubectl_bin
        self.redactor = redactor or Redactor()

    def _base_args(self, namespace: str) -> list[str]:
        _validate_k8s_name(namespace, "namespace")
        return [
            self.kubectl_bin,
            "--kubeconfig",
            str(self.kubeconfig),
            "--namespace",
            namespace,
        ]

    def _read_only_result(
        self,
        *,
        namespace: str,
        args: list[str],
        timeout_s: float,
        display: str,
    ) -> CommandResult:
        if not args or args[0] not in _ALLOWED_READ_VERBS:
            raise KubectlClientError("kubectl operation is not read-only")
        return run_command(
            [*self._base_args(namespace), *args],
            env=safe_environment(),
            timeout_s=timeout_s,
            redactor=self.redactor,
            display=display,
        )

    def _get_json(
        self,
        *,
        namespace: str,
        resource: str,
        name_args: list[str],
        timeout_s: float,
    ) -> dict[str, Any]:
        args = ["get", resource, *name_args, "-o", "json"]
        display = f"kubectl --kubeconfig [KUBECONFIG] -n {namespace} get {resource} -o json"
        result = self._read_only_result(
            namespace=namespace,
            args=args,
            timeout_s=timeout_s,
            display=display,
        )
        if not result.ok:
            raise KubectlClientError(
                f"kubectl get {resource} failed with exit code {result.exit_code}"
            )
        try:
            document = json.loads(result.stdout)
        except json.JSONDecodeError as exc:
            raise KubectlClientError(f"kubectl get {resource} returned invalid JSON") from exc
        if not isinstance(document, dict):
            raise KubectlClientError(f"kubectl get {resource} returned non-object JSON")
        return document

    def read_deployment_state(
        self, *, namespace: str, service: str, timeout_s: float
    ) -> dict[str, Any]:
        """Reads deployment ready replicas and running pod image digests via kubectl get."""

        _validate_k8s_name(service, "service")
        deployment = self._get_json(
            namespace=namespace,
            resource="deployment",
            name_args=[service],
            timeout_s=timeout_s,
        )
        pods = self._get_json(
            namespace=namespace,
            resource="pods",
            name_args=["-l", f"app.kubernetes.io/name={service}"],
            timeout_s=timeout_s,
        )
        status = deployment.get("status")
        raw_ready = status.get("readyReplicas", 0) if isinstance(status, dict) else 0
        if isinstance(raw_ready, bool) or not isinstance(raw_ready, int):
            raw_ready = 0
        return {
            "ready_replicas": raw_ready,
            "running_image_digests": _image_digests_from_pods(pods),
        }

    def read_configmap(
        self, *, namespace: str, name: str, timeout_s: float
    ) -> dict[str, Any] | None:
        """Reads one ConfigMap via kubectl get; returns None when absent."""

        _validate_k8s_name(name, "configmap")
        args = ["get", "configmap", name, "-o", "json"]
        display = f"kubectl --kubeconfig [KUBECONFIG] -n {namespace} get configmap -o json"
        result = self._read_only_result(
            namespace=namespace,
            args=args,
            timeout_s=timeout_s,
            display=display,
        )
        if not result.ok:
            lowered = result.output.lower()
            if "notfound" in lowered or "not found" in lowered:
                return None
            raise KubectlClientError(
                f"kubectl get configmap failed with exit code {result.exit_code}"
            )
        try:
            document = json.loads(result.stdout)
        except json.JSONDecodeError as exc:
            raise KubectlClientError("kubectl get configmap returned invalid JSON") from exc
        return document if isinstance(document, dict) else None

    def open_port_forward(
        self, *, namespace: str, service: str, local_port: int, timeout_s: float
    ) -> PortForwardHandle:
        """Starts `kubectl port-forward svc/<service> <local_port>:80` on localhost."""

        _validate_k8s_name(service, "service")
        args = [
            "port-forward",
            f"svc/{service}",
            f"{local_port}:80",
            "--address",
            "127.0.0.1",
        ]
        argv = [*self._base_args(namespace), *args]
        if args[0] not in _ALLOWED_READ_VERBS:
            raise KubectlClientError("kubectl operation is not allowed")
        try:
            process = subprocess.Popen(
                argv,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                text=True,
                env=safe_environment(),
            )
        except OSError as exc:
            raise KubectlClientError("kubectl port-forward failed to start") from exc
        deadline = time.monotonic() + max(1.0, timeout_s)
        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise KubectlClientError("kubectl port-forward exited before listening")
            try:
                with socket.create_connection(("127.0.0.1", local_port), timeout=0.2):
                    return CliPortForwardHandle(local_port=local_port, process=process)
            except OSError:
                time.sleep(0.1)
        process.terminate()
        try:
            process.wait(timeout=3.0)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=3.0)
        raise KubectlClientError("kubectl port-forward did not become ready")


__all__ = [
    "CliPortForwardHandle",
    "KubectlCliClient",
    "KubectlClient",
    "KubectlClientError",
    "PortForwardHandle",
]
