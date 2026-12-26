"""LocalTarget: Docker image build + localhost-only Compose release and checks."""

from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import httpx
from confluent_kafka import Consumer
from factory_harness.digests import sha256_bytes
from factory_harness.limits import LimitExceeded, LimitTracker
from factory_harness.redaction import Redactor
from factory_harness.tools.policy import FileDigest
from prometheus_client.parser import text_string_to_metric_families

from service_factory.release.target import (
    BuildImageResult,
    DeployResult,
    ObservabilityResult,
    ReadyResult,
    SmokeCheckResult,
    SmokeResult,
)
from service_factory.render.spec_surfaces import success_response
from service_factory.spec.models import (
    HttpSmokeCheck,
    KafkaEventCheck,
    NormalizedSpec,
)

_DOCKER_ENV_KEYS = (
    "PATH",
    "HOME",
    "TMPDIR",
    "TMP",
    "TEMP",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "USER",
    "LOGNAME",
    "DOCKER_HOST",
    "DOCKER_TLS_VERIFY",
    "DOCKER_CERT_PATH",
    "DOCKER_CONFIG",
    "XDG_RUNTIME_DIR",
)
_METRIC_NAME_RE = re.compile(r"^([a-zA-Z_:][a-zA-Z0-9_:]*)(?:\{|[ ])")
_DASHBOARD_METRIC_RE = re.compile(r"\b([a-zA-Z_][a-zA-Z0-9_]*)\s*(?:\{|\[)")
_DASHBOARD_SELECTOR_RE = re.compile(r"([a-zA-Z_][a-zA-Z0-9_]*)\s*\{([^}]*)\}")
_DASHBOARD_MATCHER_RE = re.compile(r'([a-zA-Z_][a-zA-Z0-9_]*)\s*=\s*"([^"]*)"')
_SHA256_RE = re.compile(r"^sha256:[0-9a-f]{64}$")


@dataclass(frozen=True)
class _CommandOutcome:
    display: str
    exit_code: int
    output: str
    timed_out: bool
    artifact: FileDigest


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _docker_environment() -> dict[str, str]:
    env = {key: os.environ[key] for key in _DOCKER_ENV_KEYS if key in os.environ}
    env.setdefault("PATH", "/usr/local/bin:/usr/bin:/bin")
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def _substitute_templates(value: Any, run_marker: str, captures: dict[str, Any]) -> Any:
    if isinstance(value, str):
        text = value.replace("${run_marker}", run_marker)
        for name, captured in captures.items():
            text = text.replace("${" + name + "}", str(captured))
        return text
    if isinstance(value, dict):
        return {
            key: _substitute_templates(item, run_marker, captures) for key, item in value.items()
        }
    if isinstance(value, list):
        return [_substitute_templates(item, run_marker, captures) for item in value]
    return value


def _json_path(data: Any, path: str) -> Any:
    current = data
    raw = path[2:] if path.startswith("$.") else path
    if not raw:
        return current
    for part in raw.split("."):
        if isinstance(current, dict) and part in current:
            current = current[part]
        elif isinstance(current, list) and part.isdigit() and int(part) < len(current):
            current = current[int(part)]
        else:
            raise KeyError(path)
    return current


def _parse_compose_ps(text: str) -> list[dict[str, Any]]:
    stripped = text.strip()
    if not stripped:
        return []
    try:
        parsed = json.loads(stripped)
    except json.JSONDecodeError:
        parsed = None
    if isinstance(parsed, list):
        return [item for item in parsed if isinstance(item, dict)]
    if isinstance(parsed, dict):
        return [parsed]
    rows: list[dict[str, Any]] = []
    for line in stripped.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(item, dict):
            rows.append(item)
    return rows


def _compose_container_ready(container: dict[str, Any]) -> bool:
    state = str(container.get("State") or container.get("state") or "").lower()
    health = str(container.get("Health") or container.get("health") or "").lower()
    if health:
        return health == "healthy"
    return state == "running"


def _parse_metric_samples(text: str) -> list[dict[str, Any]]:
    samples: list[dict[str, Any]] = []
    for family in text_string_to_metric_families(text):
        for sample in family.samples:
            samples.append(
                {
                    "name": sample.name,
                    "labels": dict(sample.labels),
                    "value": float(sample.value),
                }
            )
    return samples


def _metric_names_from_text(text: str) -> set[str]:
    names: set[str] = set()
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        match = _METRIC_NAME_RE.match(stripped)
        if match:
            names.add(match.group(1))
    return names


def _has_sample(
    samples: list[dict[str, Any]],
    name: str,
    labels: dict[str, str],
    *,
    minimum: float = 0.0,
) -> bool:
    for sample in samples:
        if sample["name"] != name:
            continue
        if all(str(sample["labels"].get(key)) == value for key, value in labels.items()):
            if float(sample["value"]) >= minimum:
                return True
    return False


def _dashboard_expressions(document: dict[str, Any]) -> list[str]:
    panels = document.get("panels")
    if not isinstance(panels, list) or not panels:
        raise ValueError("dashboard has no panels")
    expressions: list[str] = []
    for panel in panels:
        if not isinstance(panel, dict):
            raise ValueError("dashboard panel is not an object")
        targets = panel.get("targets")
        if not isinstance(targets, list) or not targets:
            raise ValueError("dashboard panel has no targets")
        for target in targets:
            if not isinstance(target, dict) or not isinstance(target.get("expr"), str):
                raise ValueError("dashboard target has no expr")
            expr = target["expr"].strip()
            if not expr:
                raise ValueError("dashboard target expr is empty")
            expressions.append(expr)
    return expressions


def _dashboard_metric_names(expressions: list[str]) -> list[str]:
    names: set[str] = set()
    for expression in expressions:
        for match in _DASHBOARD_METRIC_RE.finditer(expression):
            names.add(match.group(1))
    return sorted(names)


def _dashboard_selectors(expressions: list[str]) -> list[tuple[str, dict[str, str]]]:
    selectors: list[tuple[str, dict[str, str]]] = []
    for expression in expressions:
        for match in _DASHBOARD_SELECTOR_RE.finditer(expression):
            metric = match.group(1)
            matchers = {
                item.group(1): item.group(2)
                for item in _DASHBOARD_MATCHER_RE.finditer(match.group(2))
            }
            selectors.append((metric, matchers))
    return selectors


def _selector_matches(samples: list[dict[str, Any]], metric: str, labels: dict[str, str]) -> bool:
    for sample in samples:
        if sample["name"] != metric:
            continue
        sample_labels = sample["labels"]
        if all(str(sample_labels.get(key)) == value for key, value in labels.items()):
            return True
    return False


class LocalTarget:
    """ReleaseTarget backed by docker build and localhost-only Docker Compose."""

    target_kind: Literal["local", "kubernetes"] = "local"

    def __init__(
        self,
        *,
        workspace: str | Path,
        run_dir: str | Path,
        run_id: str,
        spec: NormalizedSpec,
        limits: LimitTracker,
        redactor: Redactor,
    ) -> None:
        self.workspace = Path(workspace).resolve()
        self.run_dir = Path(run_dir).resolve()
        self.run_id = run_id
        self.spec = spec
        self.limits = limits
        self.redactor = redactor
        self.api_port = _free_port()
        self.kafka_port = _free_port()
        self.consumer_port = _free_port()
        self.project_name = self._project_name(spec.service_name, run_id)
        self.image_tag = self._image_tag(spec.service_name, run_id)
        self._deployed = False
        self._built = False
        self._evidence_dir = self.run_dir / "evidence" / "attempt-0"
        self._evidence_dir.mkdir(parents=True, exist_ok=True)
        endpoint_values = [
            f"127.0.0.1:{self.kafka_port}",
            f"127.0.0.1:{self.api_port}",
            f"127.0.0.1:{self.consumer_port}",
            "127.0.0.1:9092",
            "kafka:19092",
        ]
        self._endpoint_redactor = Redactor(secret_values=endpoint_values)

    @staticmethod
    def _project_name(service_name: str, run_id: str) -> str:
        safe_service = re.sub(r"[^a-z0-9_-]+", "-", service_name.lower())
        suffix = sha256_bytes(run_id.encode("utf-8"))[-12:]
        return f"sf-{safe_service[:40]}-{suffix}"

    @staticmethod
    def _image_tag(service_name: str, run_id: str) -> str:
        safe_service = re.sub(r"[^a-z0-9_.-]+", "-", service_name.lower())
        suffix = sha256_bytes(run_id.encode("utf-8"))[-12:]
        return f"{safe_service}:factory-{suffix}"

    def _redact(self, text: str) -> str:
        return self.redactor.redact_text(self._endpoint_redactor.redact_text(text))

    def _redact_value(self, value: Any) -> Any:
        return self.redactor.redact_value(self._endpoint_redactor.redact_value(value))

    def _command_timeout(self, stage: str) -> float:
        self.limits.check_wall_clock(stage)
        remaining = self.limits.remaining_wall_clock(stage)
        if remaining <= 0:
            raise LimitExceeded("wall_clock", "release wall-clock limit reached")
        configured = float(self.limits.limits.tool_timeout_s)
        if configured <= 0:
            raise LimitExceeded("wall_clock", "tool timeout budget exhausted")
        return min(remaining, configured)

    def _run_command(
        self,
        argv: list[str],
        *,
        cwd: Path,
        env_extra: dict[str, str] | None = None,
        timeout_s: float,
        log_name: str,
    ) -> _CommandOutcome:
        env = _docker_environment()
        if env_extra:
            env.update(env_extra)
        try:
            completed = subprocess.run(
                argv,
                cwd=cwd,
                env=env,
                capture_output=True,
                text=True,
                timeout=max(0.5, timeout_s),
                check=False,
            )
            raw = completed.stdout + completed.stderr
            exit_code = completed.returncode
            timed_out = False
        except subprocess.TimeoutExpired as exc:
            stdout = (
                exc.stdout
                if isinstance(exc.stdout, str)
                else (exc.stdout or b"").decode("utf-8", errors="replace")
            )
            stderr = (
                exc.stderr
                if isinstance(exc.stderr, str)
                else (exc.stderr or b"").decode("utf-8", errors="replace")
            )
            raw = f"{stdout}{stderr}\ncommand timed out after {timeout_s:.1f}s"
            exit_code = -1
            timed_out = True
        display = self._redact(" ".join(argv))
        output = self._redact(raw)
        target = self._evidence_dir / log_name
        target.write_text(f"$ {display}\n{output}", encoding="utf-8")
        artifact = FileDigest(
            path=target.relative_to(self.run_dir).as_posix(),
            sha256=sha256_bytes(target.read_bytes()),
        )
        return _CommandOutcome(
            display=display,
            exit_code=exit_code,
            output=output,
            timed_out=timed_out,
            artifact=artifact,
        )

    def _compose_argv(self) -> list[str]:
        return [
            "docker",
            "compose",
            "-p",
            self.project_name,
            "-f",
            str(self.workspace / "compose.yaml"),
        ]

    def _compose_env(self) -> dict[str, str]:
        return {
            "SERVICE_IMAGE": self.image_tag,
            "API_HOST_PORT": str(self.api_port),
            "KAFKA_HOST_PORT": str(self.kafka_port),
            "CONSUMER_METRICS_PORT": str(self.consumer_port),
        }

    def build_image(self) -> BuildImageResult:
        """Builds the service image and records its sha256 image digest."""

        self.limits.check_wall_clock("release_verify")
        iidfile = self._evidence_dir / "image.iid"
        if iidfile.exists():
            iidfile.unlink()
        argv = [
            "docker",
            "build",
            "--tag",
            self.image_tag,
            "--iidfile",
            str(iidfile),
            str(self.workspace),
        ]
        outcome = self._run_command(
            argv,
            cwd=self.workspace,
            timeout_s=self._command_timeout("release_verify"),
            log_name="G6-container_build.log",
        )
        digest: str | None = None
        if iidfile.is_file():
            digest = iidfile.read_text(encoding="utf-8").strip() or None
        if outcome.exit_code == 0 and (digest is None or not _SHA256_RE.fullmatch(digest)):
            inspect = self._run_command(
                ["docker", "image", "inspect", "--format", "{{.Id}}", self.image_tag],
                cwd=self.workspace,
                timeout_s=min(30.0, self._command_timeout("release_verify")),
                log_name="G6-image_inspect.log",
            )
            candidate = inspect.output.strip().splitlines()[-1] if inspect.output.strip() else ""
            if _SHA256_RE.fullmatch(candidate):
                digest = candidate
        ok = (
            outcome.exit_code == 0
            and not outcome.timed_out
            and bool(digest and _SHA256_RE.fullmatch(digest))
        )
        if ok:
            self._built = True
        facts: dict[str, Any] = {
            "build_ok": ok,
            "timed_out": outcome.timed_out,
        }
        if not ok:
            facts["error"] = "container image build failed"
        return BuildImageResult(
            ok=ok,
            image_digest=digest if ok else None,
            image_tag=self.image_tag,
            command=outcome.display,
            exit_code=outcome.exit_code,
            facts=self._redact_value(facts),
            artifacts=[outcome.artifact],
        )

    def deploy(self, build: BuildImageResult) -> DeployResult:
        """Starts the generated service and localhost Kafka via Docker Compose."""

        self.limits.check_wall_clock("release_verify")
        if not build.ok:
            return DeployResult(
                ok=False,
                target_kind="local",
                command="",
                exit_code=None,
                facts={"error": "build failed; deploy not attempted"},
            )
        argv = [*self._compose_argv(), "up", "-d", "--no-build"]
        self._deployed = True
        outcome = self._run_command(
            argv,
            cwd=self.workspace,
            env_extra=self._compose_env(),
            timeout_s=self._command_timeout("release_verify"),
            log_name="G7-deploy.log",
        )
        ok = outcome.exit_code == 0 and not outcome.timed_out
        return DeployResult(
            ok=ok,
            target_kind="local",
            command=outcome.display,
            exit_code=outcome.exit_code,
            facts=self._redact_value(
                {
                    "deploy_ok": ok,
                    "timed_out": outcome.timed_out,
                    **({} if ok else {"error": "docker compose up failed"}),
                }
            ),
            artifacts=[outcome.artifact],
        )

    def wait_ready(self, build: BuildImageResult, deploy: DeployResult) -> ReadyResult:
        """Waits for compose health and /health/ready (plus consumer metrics if needed)."""

        self.limits.check_wall_clock("release_verify")
        if not deploy.ok:
            return ReadyResult(
                ok=False,
                command="",
                exit_code=None,
                facts={"healthy": False, "error": "deploy failed; readiness not checked"},
            )
        needs_consumer = any(event.role == "consumed" for event in self.spec.events)
        timeout_s = min(
            self.limits.remaining_wall_clock("release_verify"),
            max(float(self.limits.limits.smoke_timeout_s), 60.0),
        )
        deadline = time.monotonic() + timeout_s
        api_ready = False
        consumer_ready = not needs_consumer
        containers: list[dict[str, Any]] = []
        last_ps_exit = -1
        last_error = ""
        client = httpx.Client(timeout=2.0, trust_env=False)
        try:
            while True:
                self.limits.check_wall_clock("release_verify")
                ps = self._run_command(
                    [*self._compose_argv(), "ps", "--format", "json"],
                    cwd=self.workspace,
                    env_extra=self._compose_env(),
                    timeout_s=min(20.0, max(1.0, deadline - time.monotonic())),
                    log_name="G7-compose_ps.log",
                )
                last_ps_exit = ps.exit_code
                containers = _parse_compose_ps(ps.output)
                compose_ok = bool(
                    ps.exit_code == 0
                    and containers
                    and all(_compose_container_ready(item) for item in containers)
                )
                try:
                    response = client.get(f"http://127.0.0.1:{self.api_port}/health/ready")
                    data = response.json() if response.status_code == 200 else {}
                    checks = data.get("checks") if isinstance(data, dict) else {}
                    api_ready = bool(
                        response.status_code == 200
                        and isinstance(data, dict)
                        and data.get("status") == "ok"
                        and isinstance(checks, dict)
                        and checks.get("kafka") is True
                    )
                except Exception as exc:
                    api_ready = False
                    last_error = type(exc).__name__
                if needs_consumer and api_ready:
                    try:
                        metrics_response = client.get(
                            f"http://127.0.0.1:{self.consumer_port}/metrics"
                        )
                        consumer_ready = metrics_response.status_code == 200
                    except Exception:
                        consumer_ready = False
                if compose_ok and api_ready and consumer_ready:
                    healthy = True
                    break
                if time.monotonic() >= deadline:
                    healthy = False
                    break
                time.sleep(0.5)
        finally:
            client.close()

        container_summary = [
            {
                "service": str(item.get("Service") or item.get("service") or ""),
                "state": str(item.get("State") or item.get("state") or ""),
                "health": str(item.get("Health") or item.get("health") or ""),
            }
            for item in containers
        ]
        compose_ok = bool(
            last_ps_exit == 0
            and containers
            and all(_compose_container_ready(item) for item in containers)
        )
        healthy = bool(compose_ok and api_ready and consumer_ready)
        self._write_ready_log(
            healthy=healthy,
            api_ready=api_ready,
            consumer_ready=consumer_ready,
            needs_consumer=needs_consumer,
            containers=container_summary,
            last_error=last_error,
        )
        log_path = self._evidence_dir / "G7-ready.log"
        artifact = FileDigest(
            path=log_path.relative_to(self.run_dir).as_posix(),
            sha256=sha256_bytes(log_path.read_bytes()),
        )
        facts: dict[str, Any] = {
            "healthy": healthy,
            "api_ready": api_ready,
            "consumer_ready": consumer_ready,
            "containers": container_summary,
        }
        if not healthy:
            facts["error"] = last_error or "target did not become ready before timeout"
        return ReadyResult(
            ok=healthy,
            command="deterministic:wait_ready (/health/ready + compose health)",
            exit_code=0 if healthy else 1,
            facts=self._redact_value(facts),
            artifacts=[artifact],
        )

    def _write_ready_log(
        self,
        *,
        healthy: bool,
        api_ready: bool,
        consumer_ready: bool,
        needs_consumer: bool,
        containers: list[dict[str, Any]],
        last_error: str,
    ) -> None:
        payload = {
            "healthy": healthy,
            "api_ready": api_ready,
            "consumer_ready": consumer_ready,
            "consumer_required": needs_consumer,
            "containers": containers,
            "last_error": last_error,
        }
        text = json.dumps(payload, indent=2, sort_keys=True) + "\n"
        (self._evidence_dir / "G7-ready.log").write_text(self._redact(text), encoding="utf-8")

    def _http_check(
        self,
        check: HttpSmokeCheck,
        *,
        run_marker: str,
        captures: dict[str, Any],
    ) -> tuple[SmokeCheckResult, dict[str, Any]]:
        body = _substitute_templates(check.request_body, run_marker, captures)
        facts: dict[str, Any] = {
            "method": check.method.upper(),
            "path": check.path,
            "expected_status": check.expect_status,
        }
        try:
            timeout = min(
                self.limits.limits.smoke_timeout_s,
                max(0.5, self.limits.remaining_wall_clock("release_verify")),
            )
            with httpx.Client(timeout=timeout, trust_env=False) as client:
                response = client.request(
                    check.method.upper(),
                    f"http://127.0.0.1:{self.api_port}{check.path}",
                    json=body,
                )
            facts["status_code"] = response.status_code
            if response.status_code != check.expect_status:
                facts["error"] = "unexpected HTTP status"
                return (
                    SmokeCheckResult(
                        check_id=check.id,
                        check_type="http_smoke",
                        passed=False,
                        facts=self._redact_value(facts),
                    ),
                    captures,
                )
            try:
                data = response.json()
            except ValueError:
                facts["error"] = "response is not JSON"
                return (
                    SmokeCheckResult(
                        check_id=check.id,
                        check_type="http_smoke",
                        passed=False,
                        facts=self._redact_value(facts),
                    ),
                    captures,
                )
            if not isinstance(data, dict):
                facts["error"] = "response JSON is not an object"
                return (
                    SmokeCheckResult(
                        check_id=check.id,
                        check_type="http_smoke",
                        passed=False,
                        facts=self._redact_value(facts),
                    ),
                    captures,
                )
            matched_fields: dict[str, Any] = {}
            for field_name, expected in check.expect_json_fields.items():
                actual = data.get(field_name)
                matched_fields[field_name] = actual
                if actual != expected:
                    facts["error"] = f"response field mismatch: {field_name}"
                    facts["fields"] = matched_fields
                    return (
                        SmokeCheckResult(
                            check_id=check.id,
                            check_type="http_smoke",
                            passed=False,
                            facts=self._redact_value(facts),
                        ),
                        captures,
                    )
            captured: dict[str, Any] = {}
            for name, path in check.capture.items():
                captured[name] = _json_path(data, path)
            merged = dict(captures)
            merged.update(captured)
            facts["fields"] = matched_fields
            facts["captures"] = captured
            return (
                SmokeCheckResult(
                    check_id=check.id,
                    check_type="http_smoke",
                    passed=True,
                    facts=self._redact_value(facts),
                ),
                merged,
            )
        except Exception as exc:
            facts["error"] = f"http smoke failed: {type(exc).__name__}"
            return (
                SmokeCheckResult(
                    check_id=check.id,
                    check_type="http_smoke",
                    passed=False,
                    facts=self._redact_value(facts),
                ),
                captures,
            )

    def _kafka_check(
        self,
        check: KafkaEventCheck,
        *,
        run_marker: str,
        captures: dict[str, Any],
    ) -> SmokeCheckResult:
        event = next((item for item in self.spec.events if item.name == check.event), None)
        facts: dict[str, Any] = {
            "event": check.event,
            "topic": event.topic if event is not None else "",
        }
        if event is None:
            facts["error"] = "unknown event"
            return SmokeCheckResult(
                check_id=check.id,
                check_type="kafka_event",
                passed=False,
                facts=self._redact_value(facts),
            )
        resolved_key = _substitute_templates(check.key, run_marker, captures) if check.key else None
        facts["key"] = resolved_key
        timeout_s = min(
            float(check.timeout_s),
            max(0.1, self.limits.remaining_wall_clock("release_verify")),
        )
        consumer = Consumer(
            {
                "bootstrap.servers": f"127.0.0.1:{self.kafka_port}",
                "group.id": f"factory-smoke-{uuid.uuid4().hex}",
                "enable.auto.commit": False,
                "auto.offset.reset": "earliest",
                "enable.partition.eof": False,
            }
        )
        deadline = time.monotonic() + timeout_s
        try:
            consumer.subscribe([event.topic])
            while time.monotonic() < deadline:
                self.limits.check_wall_clock("release_verify")
                message = consumer.poll(0.5)
                if message is None:
                    continue
                error = message.error()
                if error is not None:
                    continue
                raw_key = message.key()
                key_text = (
                    raw_key.decode("utf-8", errors="replace") if raw_key is not None else None
                )
                raw_value = message.value() or b""
                try:
                    envelope = json.loads(raw_value.decode("utf-8"))
                except UnicodeDecodeError, json.JSONDecodeError:
                    continue
                if not isinstance(envelope, dict):
                    continue
                if envelope.get("event_type") != check.event:
                    continue
                if resolved_key is not None and key_text != resolved_key:
                    continue
                matched: dict[str, Any] = {}
                matches = True
                for path, expected in check.match.items():
                    resolved_expected = _substitute_templates(expected, run_marker, captures)
                    try:
                        actual = _json_path(envelope, path)
                    except KeyError:
                        matches = False
                        matched[path] = None
                        break
                    matched[path] = actual
                    if actual != resolved_expected:
                        matches = False
                        break
                if not matches:
                    continue
                facts.update(
                    {
                        "topic": message.topic(),
                        "observed_key": key_text,
                        "observed_event_type": envelope.get("event_type"),
                        "envelope_sha256": sha256_bytes(raw_value),
                        "matched": matched,
                    }
                )
                return SmokeCheckResult(
                    check_id=check.id,
                    check_type="kafka_event",
                    passed=True,
                    facts=self._redact_value(facts),
                )
            facts["error"] = "matching Kafka event not observed before timeout"
            return SmokeCheckResult(
                check_id=check.id,
                check_type="kafka_event",
                passed=False,
                facts=self._redact_value(facts),
            )
        except LimitExceeded:
            raise
        except Exception as exc:
            facts["error"] = f"kafka smoke failed: {type(exc).__name__}"
            return SmokeCheckResult(
                check_id=check.id,
                check_type="kafka_event",
                passed=False,
                facts=self._redact_value(facts),
            )
        finally:
            consumer.close()

    def smoke(self, build: BuildImageResult, ready: ReadyResult) -> SmokeResult:
        """Executes all spec DoD smoke checks with a unique run marker."""

        self.limits.check_wall_clock("release_verify")
        run_marker = f"sf-{self.run_id}"
        if not ready.ok:
            checks = [
                SmokeCheckResult(
                    check_id=check.id,
                    check_type=check.type,
                    passed=False,
                    facts={"skipped": True, "reason": "target not ready"},
                )
                for check in self.spec.dod
            ]
            self._write_smoke_log(run_marker, checks)
            log = self._evidence_dir / "G8-smoke.log"
            artifact = FileDigest(
                path=log.relative_to(self.run_dir).as_posix(),
                sha256=sha256_bytes(log.read_bytes()),
            )
            return SmokeResult(
                ok=False,
                run_marker=run_marker,
                checks=checks,
                command="deterministic:smoke",
                exit_code=1,
                facts={"all_passed": False},
                artifacts=[artifact],
            )
        results: list[SmokeCheckResult] = []
        captures: dict[str, Any] = {}
        prior_failed = False
        for check in self.spec.dod:
            if prior_failed:
                results.append(
                    SmokeCheckResult(
                        check_id=check.id,
                        check_type=check.type,
                        passed=False,
                        facts={"skipped": True, "reason": "previous smoke check failed"},
                    )
                )
                continue
            if isinstance(check, HttpSmokeCheck):
                result, captures = self._http_check(check, run_marker=run_marker, captures=captures)
            elif isinstance(check, KafkaEventCheck):
                result = self._kafka_check(check, run_marker=run_marker, captures=captures)
            else:  # pragma: no cover - discriminated union exhaustiveness
                result = SmokeCheckResult(
                    check_id=check.id,
                    check_type="http_smoke",
                    passed=False,
                    facts={"error": "unsupported DoD check"},
                )
            results.append(result)
            if not result.passed:
                prior_failed = True
        all_passed = bool(results) and all(item.passed for item in results)
        self._write_smoke_log(run_marker, results)
        log = self._evidence_dir / "G8-smoke.log"
        artifact = FileDigest(
            path=log.relative_to(self.run_dir).as_posix(),
            sha256=sha256_bytes(log.read_bytes()),
        )
        facts = {
            "run_marker": run_marker,
            "all_passed": all_passed,
            "checks": [item.model_dump(mode="json") for item in results],
        }
        return SmokeResult(
            ok=all_passed,
            run_marker=run_marker,
            checks=results,
            command="deterministic:smoke",
            exit_code=0 if all_passed else 1,
            facts=self._redact_value(facts),
            artifacts=[artifact],
        )

    def _write_smoke_log(self, run_marker: str, checks: list[SmokeCheckResult]) -> None:
        payload = {
            "run_marker": run_marker,
            "checks": [item.model_dump(mode="json") for item in checks],
        }
        text = json.dumps(payload, indent=2, sort_keys=True) + "\n"
        (self._evidence_dir / "G8-smoke.log").write_text(self._redact(text), encoding="utf-8")

    def _required_series_spec(self) -> list[dict[str, Any]]:
        required: list[dict[str, Any]] = []
        exercised_routes: set[tuple[str, str]] = set()
        checked_events: set[str] = set()
        for check in self.spec.dod:
            if isinstance(check, HttpSmokeCheck):
                exercised_routes.add((check.method.upper(), check.path))
            elif isinstance(check, KafkaEventCheck):
                checked_events.add(check.event)
        for operation in self.spec.api:
            success_status, _schema = success_response(operation)
            method = operation.method.upper()
            exercised = (method, operation.path) in exercised_routes
            minimum = 1.0 if exercised else 0.0
            required.append(
                {
                    "name": "http_requests_total",
                    "labels": {
                        "service": self.spec.service_name,
                        "route": operation.path,
                        "method": method,
                        "status": str(success_status),
                    },
                    "minimum": minimum,
                }
            )
            required.append(
                {
                    "name": "http_request_duration_seconds_count",
                    "labels": {
                        "service": self.spec.service_name,
                        "route": operation.path,
                        "method": method,
                    },
                    "minimum": minimum,
                }
            )
        for event in self.spec.events:
            required.append(
                {
                    "name": (
                        "events_produced_total"
                        if event.role == "produced"
                        else "events_consumed_total"
                    ),
                    "labels": {
                        "service": self.spec.service_name,
                        "topic": event.topic,
                        "event": event.name,
                    },
                    "minimum": 1.0 if event.name in checked_events else 0.0,
                }
            )
        return required

    def observability_check(
        self,
        build: BuildImageResult,
        ready: ReadyResult,
        smoke: SmokeResult,
    ) -> ObservabilityResult:
        """Checks /metrics required series and validates the generated dashboard JSON."""

        self.limits.check_wall_clock("release_verify")
        required = self._required_series_spec()
        needs_consumer = any(event.role == "consumed" for event in self.spec.events)
        endpoints = [("api", f"http://127.0.0.1:{self.api_port}/metrics")]
        if needs_consumer:
            endpoints.append(("consumer", f"http://127.0.0.1:{self.consumer_port}/metrics"))
        samples: list[dict[str, Any]] = []
        observed_names: set[str] = set()
        endpoint_errors: list[str] = []
        missing: list[dict[str, Any]] = []
        deadline = time.monotonic() + min(
            10.0, max(0.5, self.limits.remaining_wall_clock("release_verify"))
        )
        client = httpx.Client(timeout=3.0, trust_env=False)
        try:
            while True:
                samples = []
                observed_names = set()
                endpoint_errors = []
                for source, url in endpoints:
                    try:
                        response = client.get(url)
                        if response.status_code != 200:
                            endpoint_errors.append(f"{source}: HTTP {response.status_code}")
                            continue
                        text = response.text
                        observed_names.update(_metric_names_from_text(text))
                        for sample in _parse_metric_samples(text):
                            sample["source"] = source
                            samples.append(sample)
                    except Exception as exc:
                        endpoint_errors.append(f"{source}: {type(exc).__name__}")
                missing = [
                    {"name": item["name"], "labels": item["labels"]}
                    for item in required
                    if not _has_sample(
                        samples,
                        item["name"],
                        item["labels"],
                        minimum=float(item["minimum"]),
                    )
                ]
                if not missing or time.monotonic() >= deadline:
                    break
                time.sleep(0.25)
        finally:
            client.close()
        series_present = not missing and not endpoint_errors

        dashboard_path = self.workspace / "dashboards" / f"{self.spec.service_name}.json"
        dashboard_queries: list[str] = []
        dashboard_missing: list[str] = []
        invalid_selectors: list[dict[str, Any]] = []
        dashboard_valid = False
        dashboard_error: str | None = None
        try:
            document = json.loads(dashboard_path.read_text(encoding="utf-8"))
            if not isinstance(document, dict):
                raise ValueError("dashboard root is not an object")
            expressions = _dashboard_expressions(document)
            selectors = _dashboard_selectors(expressions)
            dashboard_queries = sorted(
                {metric for metric, _labels in selectors}
                or set(_dashboard_metric_names(expressions))
            )
            dashboard_missing = sorted(set(dashboard_queries) - observed_names)
            invalid_selectors = [
                {"metric": metric, "labels": labels}
                for metric, labels in selectors
                if metric not in observed_names or not _selector_matches(samples, metric, labels)
            ]
            dashboard_valid = (
                bool(dashboard_queries) and not dashboard_missing and not invalid_selectors
            )
            if not dashboard_queries:
                dashboard_error = "dashboard has no metric queries"
            elif dashboard_missing:
                dashboard_error = "dashboard queries reference missing series"
            elif invalid_selectors:
                dashboard_error = "dashboard queries reference missing label series"
        except Exception as exc:
            dashboard_error = f"dashboard invalid: {type(exc).__name__}"
        passed = bool(series_present and dashboard_valid and smoke.ok)
        facts: dict[str, Any] = {
            "target_kind": "local",
            "required_series_present": series_present,
            "required_series": [
                {"name": item["name"], "labels": item["labels"]} for item in required
            ],
            "missing_series": missing,
            "observed_series": sorted(observed_names),
            "dashboard_valid": dashboard_valid,
            "dashboard_queries": dashboard_queries,
            "dashboard_missing_series": dashboard_missing,
            "dashboard_invalid_selectors": invalid_selectors,
        }
        if endpoint_errors:
            facts["errors"] = endpoint_errors
        if dashboard_error:
            facts["dashboard_error"] = dashboard_error
        self._write_observability_log(facts)
        log = self._evidence_dir / "G9-observability.log"
        artifact = FileDigest(
            path=log.relative_to(self.run_dir).as_posix(),
            sha256=sha256_bytes(log.read_bytes()),
        )
        return ObservabilityResult(
            ok=passed,
            command="deterministic:observability_check",
            exit_code=0 if passed else 1,
            facts=self._redact_value(facts),
            artifacts=[artifact],
        )

    def _write_observability_log(self, facts: dict[str, Any]) -> None:
        text = json.dumps(facts, indent=2, sort_keys=True) + "\n"
        (self._evidence_dir / "G9-observability.log").write_text(
            self._redact(text), encoding="utf-8"
        )

    def cleanup(self) -> list[str]:
        """Collects redacted service logs and tears down compose resources; returns errors."""

        errors: list[str] = []
        if self._deployed:
            try:
                self._run_command(
                    [*self._compose_argv(), "logs", "--no-color", "--no-log-prefix"],
                    cwd=self.workspace,
                    env_extra=self._compose_env(),
                    timeout_s=30.0,
                    log_name="service.log",
                )
            except Exception as exc:
                errors.append(f"docker compose logs failed: {type(exc).__name__}")
            try:
                down = self._run_command(
                    [*self._compose_argv(), "down", "--volumes", "--remove-orphans"],
                    cwd=self.workspace,
                    env_extra=self._compose_env(),
                    timeout_s=60.0,
                    log_name="release-cleanup.log",
                )
                if down.exit_code != 0 or down.timed_out:
                    errors.append(f"docker compose down failed with exit code {down.exit_code}")
            except Exception as exc:
                errors.append(f"docker compose down failed: {type(exc).__name__}")
            self._deployed = False
        if self._built:
            try:
                removed = self._run_command(
                    ["docker", "image", "rm", "-f", self.image_tag],
                    cwd=self.workspace,
                    timeout_s=30.0,
                    log_name="release-image-cleanup.log",
                )
                if removed.exit_code != 0 or removed.timed_out:
                    errors.append(f"docker image remove failed with exit code {removed.exit_code}")
            except Exception as exc:
                errors.append(f"docker image remove failed: {type(exc).__name__}")
            self._built = False
        return errors


__all__ = ["LocalTarget"]
