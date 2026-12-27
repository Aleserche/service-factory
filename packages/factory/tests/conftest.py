from __future__ import annotations

import os
import socket
import time
from collections.abc import Callable, Iterator

import pytest
from confluent_kafka.admin import AdminClient
from testcontainers.core.container import DockerContainer

ENV_KEYS: tuple[str, ...] = (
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
    "FACTORY_GITOPS_REPO",
    "FACTORY_GITOPS_BRANCH",
    "FACTORY_GITOPS_REMOTE",
    "FACTORY_GITOPS_TOKEN",
    "FACTORY_GITOPS_USER",
    "FACTORY_REGISTRY",
    "FACTORY_BUILDKIT_ADDR",
    "FACTORY_BUILDCTL_BIN",
    "FACTORY_KUBECTL_BIN",
    "FACTORY_KUBECONFIG",
    "FACTORY_ARGOCD_URL",
    "FACTORY_ARGOCD_TOKEN",
    "FACTORY_ARGOCD_APP",
    "FACTORY_ARGOCD_VERIFY_TLS",
    "FACTORY_WAIT_READY_TIMEOUT_S",
    "FACTORY_SHARED_CHART_DIR",
    "KAFKA_BOOTSTRAP_SERVERS",
    "KAFKA_SECURITY_PROTOCOL",
    "KAFKA_SASL_MECHANISM",
    "KAFKA_SASL_USERNAME",
    "KAFKA_SASL_PASSWORD",
    "FACTORY_PRICING_FILE",
    "FACTORY_ACCEPTANCE_FILE",
)


@pytest.fixture(autouse=True)
def _shared_factory_env_cleanup(monkeypatch: pytest.MonkeyPatch) -> None:
    """Clears ambient factory/lab/Kafka env while staying cwd-neutral."""

    for key in ENV_KEYS:
        monkeypatch.delenv(key, raising=False)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_until(predicate: Callable[[], bool], *, timeout_s: float = 45.0) -> None:
    deadline = time.monotonic() + timeout_s
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        try:
            if predicate():
                return
            last_error = None
        except Exception as exc:  # pragma: no cover - broker readiness probe
            last_error = exc
        time.sleep(0.5)
    if last_error is not None:
        raise TimeoutError("Kafka broker did not become ready") from last_error
    raise TimeoutError("Kafka broker did not become ready")


def _start_kafka_container() -> tuple[DockerContainer, str]:
    port = _free_port()
    environment = {
        "KAFKA_NODE_ID": "1",
        "KAFKA_PROCESS_ROLES": "broker,controller",
        "KAFKA_LISTENERS": "HOST://:9092,CONTROLLER://:9093",
        "KAFKA_ADVERTISED_LISTENERS": f"HOST://127.0.0.1:{port}",
        "KAFKA_LISTENER_SECURITY_PROTOCOL_MAP": "HOST:PLAINTEXT,CONTROLLER:PLAINTEXT",
        "KAFKA_INTER_BROKER_LISTENER_NAME": "HOST",
        "KAFKA_CONTROLLER_LISTENER_NAMES": "CONTROLLER",
        "KAFKA_CONTROLLER_QUORUM_VOTERS": "1@localhost:9093",
        "KAFKA_OFFSETS_TOPIC_REPLICATION_FACTOR": "1",
        "KAFKA_TRANSACTION_STATE_LOG_REPLICATION_FACTOR": "1",
        "KAFKA_TRANSACTION_STATE_LOG_MIN_ISR": "1",
        "KAFKA_GROUP_INITIAL_REBALANCE_DELAY_MS": "0",
        "KAFKA_NUM_PARTITIONS": "1",
        "KAFKA_AUTO_CREATE_TOPICS_ENABLE": "true",
        "KAFKA_LOG_DIRS": "/var/lib/kafka/data",
    }
    container = DockerContainer("apache/kafka:4.3.2").with_bind_ports(9092, port)
    for key, value in environment.items():
        container = container.with_env(key, value)
    container.start()
    bootstrap = f"127.0.0.1:{port}"
    try:
        _wait_until(lambda: _broker_ready(bootstrap))
    except Exception:
        container.stop()
        raise
    return container, bootstrap


def _broker_ready(bootstrap: str) -> bool:
    admin = AdminClient({"bootstrap.servers": bootstrap})
    metadata = admin.list_topics(timeout=1.0)
    return len(metadata.brokers) > 0


@pytest.fixture(scope="session")
def kafka_bootstrap() -> Iterator[str]:
    configured = os.environ.get("KAFKA_BOOTSTRAP_SERVERS", "").strip()
    if configured:
        yield configured
        return
    container, bootstrap = _start_kafka_container()
    try:
        yield bootstrap
    finally:
        container.stop()
