#!/usr/bin/env python3
"""One-command offline PingPong demo and sanitized publication."""

from __future__ import annotations

import argparse
import contextlib
import io
import os
import re
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

from confluent_kafka.admin import AdminClient
from factory_harness.redaction import Redactor
from factory_harness.state.store import RunStore
from service_factory.approvals import ApprovalArtifact, compute_run_digests
from service_factory.cli import main as cli_main
from service_factory.config import load_config, make_config_redactor
from service_factory.publication import (
    publish_run_snapshot,
    require_clean_published_tree,
)
from service_factory.release.scope import target_scope_digest

DEMO_SPEC = Path("specs") / "pingpong"
DEMO_APPROVAL = Path("approvals") / "pingpong-demo.json"
DEMO_PUBLISHED = Path("docs") / "runs" / "pingpong"
DEFAULT_DECIDED_AT = "2026-12-26T00:00:00Z"

_ENV_KEYS_TO_CLEAR = (
    "FACTORY_CONFIG",
    "FACTORY_MODEL_MODE",
    "FACTORY_SCENARIO",
    "FACTORY_LLM_MODEL",
    "FACTORY_LLM_BASE_URL",
    "FACTORY_LLM_API_KEY",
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
    "KAFKA_SECURITY_PROTOCOL",
    "KAFKA_SASL_MECHANISM",
    "KAFKA_SASL_USERNAME",
    "KAFKA_SASL_PASSWORD",
)
_RUN_ID_RE = re.compile(r"^run_id:\s*(\S+)\s*$", re.MULTILINE)


class DemoError(RuntimeError):
    """Raised when the demo cannot complete or publish safely."""


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _broker_ready(bootstrap: str) -> bool:
    admin = AdminClient({"bootstrap.servers": bootstrap, "log_level": 0})
    metadata = admin.list_topics(timeout=1.0)
    return len(metadata.brokers) > 0


def _start_kafka(ownership_label: str) -> str:
    port = _free_port()
    name = f"sf-demo-kafka-{os.getpid()}-{port}"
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
    command = [
        "docker",
        "run",
        "-d",
        "--rm",
        "--name",
        name,
        "--label",
        ownership_label,
        "-p",
        f"127.0.0.1:{port}:9092",
    ]
    for key, value in environment.items():
        command.extend(["-e", f"{key}={value}"])
    command.append("apache/kafka:4.3.2")
    bootstrap = f"127.0.0.1:{port}"
    started = subprocess.run(command, capture_output=True, text=True, check=False)
    if started.returncode != 0:
        detail = (started.stderr or started.stdout).strip().splitlines()
        message = detail[-1] if detail else f"exit {started.returncode}"
        raise DemoError(f"failed to start local Kafka container: {message}")
    deadline = time.monotonic() + 60.0
    while time.monotonic() < deadline:
        try:
            if _broker_ready(bootstrap):
                return bootstrap
        except Exception:
            pass
        time.sleep(0.5)
    raise TimeoutError("Kafka broker did not become ready")


def _remove_owned_kafka(ownership_label: str) -> None:
    # The daemon may have created a container even if the Docker client was interrupted.
    owned = subprocess.run(
        ["docker", "ps", "--all", "--quiet", "--no-trunc", "--filter", f"label={ownership_label}"],
        capture_output=True,
        text=True,
        check=False,
    )
    if owned.returncode != 0:
        return
    container_ids = [
        container_id
        for container_id in owned.stdout.splitlines()
        if re.fullmatch(r"[0-9a-f]{64}", container_id)
    ]
    if container_ids:
        subprocess.run(["docker", "rm", "-f", *container_ids], capture_output=True, check=False)


@contextlib.contextmanager
def _kafka_broker() -> Iterator[str]:
    ownership_label = f"service-factory.kafka-owner={uuid4().hex}"
    try:
        bootstrap = _start_kafka(ownership_label)
        yield bootstrap
    finally:
        with contextlib.suppress(OSError):
            _remove_owned_kafka(ownership_label)


def _configure_offline_env(repo_root: Path, *, kafka_bootstrap: str | None = None) -> None:
    for key in _ENV_KEYS_TO_CLEAR:
        os.environ.pop(key, None)
    if kafka_bootstrap is not None:
        os.environ["KAFKA_BOOTSTRAP_SERVERS"] = kafka_bootstrap
    else:
        os.environ.pop("KAFKA_BOOTSTRAP_SERVERS", None)
    os.environ["FACTORY_CONFIG"] = str(repo_root / "config" / "factory.toml")
    os.environ["FACTORY_MODEL_MODE"] = "scripted"
    os.environ["FACTORY_SCENARIO"] = "default"
    os.environ["FACTORY_TARGET"] = "local"
    os.environ["FACTORY_RUNS_DIR"] = str(repo_root / "runs")
    os.environ["FACTORY_SCRIPTED_FIXTURES_DIR"] = str(repo_root / "fixtures" / "scripted")


def _invoke_cli(argv: list[str]) -> tuple[int, str, str]:
    out = io.StringIO()
    err = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli_main(argv)
    return code, out.getvalue(), err.getvalue()


def _run_id_from(output: str) -> str:
    match = _RUN_ID_RE.search(output)
    if match is None:
        raise DemoError("factory output did not include a run_id")
    return match.group(1)


def _load_report(run_dir: Path) -> dict[str, Any]:
    path = run_dir / "report.json"
    if not path.is_file():
        raise DemoError("run did not produce report.json")
    import json

    try:
        report = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise DemoError("report.json is unreadable") from exc
    if not isinstance(report, dict):
        raise DemoError("report.json is not an object")
    return report


def record_demo_approval(repo_root: Path, *, decided_at: str = DEFAULT_DECIDED_AT) -> Path:
    """Records the committed replay approval from deterministic digests."""
    _configure_offline_env(repo_root)
    os.chdir(repo_root)
    code, out, err = _invoke_cli(["run", str(DEMO_SPEC)])
    if code != 0:
        raise DemoError(f"failed to prepare demo approval run: {err or out}")
    run_id = _run_id_from(out)
    run_dir = repo_root / "runs" / run_id
    with RunStore(run_dir / "state.sqlite3") as store:
        digests = compute_run_digests(store, run_dir, run_id)
    artifact = ApprovalArtifact.model_validate(
        {
            "schema_version": "2",
            "target_scope_digest": target_scope_digest(load_config()),
            "decision": "yes",
            **digests.model_dump(mode="json"),
            "approver": "DemoApproval",
            "decided_at": decided_at,
            "note": "recorded replay approval for the offline demo",
        }
    )
    target = repo_root / DEMO_APPROVAL
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(artifact.model_dump_json(indent=2) + "\n", encoding="utf-8")
    return target


def run_demo(
    repo_root: Path,
    *,
    kafka_bootstrap: str | None = None,
    publish: bool = False,
) -> dict[str, Any]:
    """Runs the offline demo against LocalTarget and publishes sanitized evidence."""
    repo_root = repo_root.resolve()
    approval = repo_root / DEMO_APPROVAL
    if not approval.is_file():
        raise DemoError(f"committed demo approval fixture is missing: {DEMO_APPROVAL}")
    os.chdir(repo_root)

    def execute(bootstrap: str | None) -> tuple[Path, str, dict[str, Any]]:
        _configure_offline_env(repo_root, kafka_bootstrap=bootstrap)
        code, out, err = _invoke_cli(["run", str(DEMO_SPEC)])
        if code != 0:
            raise DemoError(f"demo run failed before approval: {err or out}")
        run_id = _run_id_from(out)
        run_dir = repo_root / "runs" / run_id

        code, out, err = _invoke_cli(["approve", run_id, "--from-artifact", str(approval)])
        if code != 0:
            raise DemoError("demo approval fixture was rejected (refresh it if digests drifted)")

        code, out, err = _invoke_cli(["run", "--resume", run_id])
        if code != 0:
            raise DemoError(f"demo run failed after approval: {err or out}")
        report = _load_report(run_dir)
        if report.get("overall") != "pass":
            raise DemoError("demo report overall status is not pass")
        gates = report.get("gates")
        if not isinstance(gates, list) or any(
            not isinstance(gate, dict) or gate.get("status") != "pass" for gate in gates
        ):
            raise DemoError("demo did not pass every required gate")
        manual_edits = report.get("manual_edits")
        if not isinstance(manual_edits, dict) or manual_edits.get("count") != 0:
            raise DemoError("demo report contains unexplained manual edits")
        return run_dir, run_id, report

    if kafka_bootstrap is not None:
        run_dir, run_id, report = execute(kafka_bootstrap)
    else:
        with _kafka_broker() as bootstrap:
            run_dir, run_id, report = execute(bootstrap)

    if publish:
        config = load_config()
        redactor: Redactor = make_config_redactor(config)
        destination = repo_root / DEMO_PUBLISHED
        publish_run_snapshot(run_dir, destination, redactor=redactor, require_pass=True)
        require_clean_published_tree(destination)
    return {"run_id": run_id, "run_dir": run_dir, "report": report}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=Path(__file__).resolve().parents[1],
        help="repository root (defaults to the checkout containing this script)",
    )
    parser.add_argument(
        "--record-approval",
        action="store_true",
        help="refresh the committed replay approval fixture instead of running the demo",
    )
    parser.add_argument(
        "--decided-at",
        default=DEFAULT_DECIDED_AT,
        help="fixed RFC 3339 UTC approval timestamp used with --record-approval",
    )
    parser.add_argument(
        "--publish",
        action="store_true",
        help="replace committed docs/runs/pingpong with sanitized copies of this run",
    )
    parser.add_argument(
        "--kafka-bootstrap",
        help="optional existing localhost Kafka bootstrap for debugging; "
        "by default a container is started",
    )
    args = parser.parse_args(argv)
    repo_root = args.repo_root.resolve()
    try:
        if args.record_approval:
            target = record_demo_approval(repo_root, decided_at=args.decided_at)
            print(f"recorded approval fixture: {target.relative_to(repo_root)}")
            return 0
        result = run_demo(repo_root, kafka_bootstrap=args.kafka_bootstrap, publish=args.publish)
    except Exception as exc:
        redactor = Redactor()
        print(redactor.redact_text(f"error: {exc}"), file=sys.stderr)
        return 1
    report = result["report"]
    print(f"run_id: {result['run_id']}")
    print(f"overall: {report.get('overall')}")
    print(f"gates: {len(report.get('gates') or [])} passed")
    print(f"run_dir: {result['run_dir']}")
    if args.publish:
        print(f"published: {DEMO_PUBLISHED.as_posix()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
