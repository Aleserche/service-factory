"""Deterministic verifier gates G3-G5 with subprocess evidence and JUnit counts."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape as xml_escape

from factory_harness.digests import sha256_bytes
from factory_harness.limits import LimitExceeded, LimitTracker
from factory_harness.redaction import Redactor
from factory_harness.state.envelope import utc_now
from factory_harness.state.store import RunStore
from factory_harness.tools.policy import FileDigest
from factory_harness.trace import record_trace_event

from service_factory.gates.evidence import GateEvidence, write_gate_evidence_file
from service_factory.gates.identity import gate_input_digest
from service_factory.gates.isolation import GateRooms, gate_room_lifecycle, gate_room_path
from service_factory.gates.reuse import find_reusable_gate
from service_factory.gates.source_manifest import scan_gate_source

_CITED_FILE_RE = re.compile(r"(?:src|tests)/[A-Za-z0-9_./-]+\.py")
_OUTPUT_EXCERPT_CHARS = 4000
_VERIFIER_DIAGNOSTICS_CHARS = 4000
_FACTORY_CONTRACT_TEST_NODES: tuple[str, ...] = (
    "tests.integration.test_contract::test_http_kafka_event_contract_schema",
    "tests.integration.test_runtime_surfaces::test_kafka_publish_waits_for_per_record_ack",
    "tests.integration.test_runtime_surfaces::"
    "test_kafka_publish_isolated_from_foreign_pending_record",
    "tests.integration.test_runtime_surfaces::test_kafka_publish_reports_delivery_failure",
    "tests.integration.test_runtime_surfaces::test_kafka_publish_times_out_with_bounded_deadline",
    "tests.integration.test_runtime_surfaces::test_kafka_publish_creates_exactly_one_record",
    "tests.integration.test_runtime_surfaces::"
    "test_kafka_publish_services_callbacks_through_poll_loop",
    "tests.integration.test_runtime_surfaces::test_kafka_publish_close_flushes_and_stops_poller",
    "tests.integration.test_runtime_surfaces::test_ready_rejects_unusable_output_topic",
    "tests.integration.test_runtime_surfaces::"
    "test_kafka_poller_failure_fails_pending_readiness_and_new_publishes",
    "tests.integration.test_runtime_surfaces::"
    "test_ready_uses_one_bounded_metadata_call_without_topic_lookup",
    "tests.integration.test_runtime_surfaces::"
    "test_kafka_publish_counts_late_acknowledgement_in_callback",
    "tests.integration.test_runtime_surfaces::"
    "test_http_liveness_metrics_and_overload_are_bounded_under_publish_load",
    "tests.integration.test_runtime_surfaces::"
    "test_http_request_size_enforced_before_parsing_including_chunked_and_bad_length",
    "tests.integration.test_runtime_surfaces::"
    "test_readiness_timeout_is_bounded_and_liveness_stays_responsive",
    "tests.integration.test_runtime_surfaces::"
    "test_publish_gate_cancellation_holds_permit_until_worker_finishes",
    "tests.integration.test_runtime_surfaces::test_http_publish_failure_reason_metric_and_trace_id",
    "tests.integration.test_runtime_surfaces::test_logging_redacts_broker_endpoints",
    "tests.integration.test_runtime_surfaces::test_http_metric_labels_are_bounded",
    "tests.integration.test_runtime_surfaces::test_http_internal_errors_are_recorded",
    "tests.integration.test_runtime_surfaces::"
    "test_http_response_waits_for_publish_and_publishes_once",
    "tests.integration.test_runtime_surfaces::test_http_exception_headers_are_preserved",
    "tests.integration.test_runtime_surfaces::test_served_openapi_matches_generated_contract",
    "tests.integration.test_runtime_surfaces::"
    "test_env_example_loads_without_blank_validation_failure",
)

_PYTEST_INFRA_MARKERS: tuple[str, ...] = (
    "command timed out",
    "timed out",
    "timeoutexpired",
    "no module named",
    "modulenotfounderror",
    "error collecting",
    "errors during collection",
    "error during collection",
    "interrupted:",
    "importerror while loading conftest",
    "importerror while importing test module",
    "no tests ran",
    "collected 0 items",
    "error: usage:",
    "unrecognized arguments:",
    "internalerror",
    "connectionrefusederror",
    "connection refused",
)


def pytest_has_infrastructure_failure(text: str) -> bool:
    lowered = text.lower()
    return (
        any(marker in lowered for marker in _PYTEST_INFRA_MARKERS)
        or re.search(r"(?m)^[ \t]*ERROR[ \t]+\S+", text) is not None
        or re.search(r"(?im)^=+\s*errors\s*=+$", text) is not None
        or re.search(r"(?im)\berror at (?:setup|teardown) of\b", text) is not None
    )


@dataclass(frozen=True)
class CommandResult:
    argv: tuple[str, ...]
    display: str
    exit_code: int
    output: str
    timed_out: bool


_SASL_GATE_ENV_KEYS: tuple[str, ...] = (
    "KAFKA_SASL_MECHANISM",
    "KAFKA_SASL_USERNAME",
    "KAFKA_SASL_PASSWORD",
)

_ALLOWED_GATE_ENV_KEYS: tuple[str, ...] = (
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
    "KAFKA_BOOTSTRAP_SERVERS",
)


def _environment(workspace: Path) -> dict[str, str]:
    """Builds a minimal gate subprocess environment without factory secrets."""

    env = {key: os.environ[key] for key in _ALLOWED_GATE_ENV_KEYS if key in os.environ}
    # The generated integration harness only wires a plaintext broker from
    # KAFKA_BOOTSTRAP_SERVERS. When the factory's external Kafka uses SASL/TLS,
    # omit it from G3-G5 gate subprocesses so the integration gate starts its
    # local plaintext testcontainer instead of failing against an authenticated
    # listener. An explicit PLAINTEXT broker stays available.
    protocol = os.environ.get("KAFKA_SECURITY_PROTOCOL", "").strip().upper()
    authenticated = protocol.startswith(("SASL", "SSL", "TLS")) or any(
        os.environ.get(key, "").strip() for key in _SASL_GATE_ENV_KEYS
    )
    if authenticated:
        env.pop("KAFKA_BOOTSTRAP_SERVERS", None)
    existing = env.get("PYTHONPATH")
    source_path = str(workspace / "src")
    env["PYTHONPATH"] = f"{source_path}{os.pathsep}{existing}" if existing else source_path
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env.setdefault("PATH", "/usr/local/bin:/usr/bin:/bin")
    return env


def _static_quality_specs() -> list[tuple[list[str], str]]:
    """Ordered G3 command specification shared by execution and input identity."""

    return [
        (
            [sys.executable, "-m", "ruff", "format", "--check", "--no-cache", "."],
            "python -m ruff format --check --no-cache .",
        ),
        (
            [sys.executable, "-m", "ruff", "check", "--no-cache", "."],
            "python -m ruff check --no-cache .",
        ),
        (
            [sys.executable, "-m", "ty", "check", "--python", sys.executable, "src", "tests"],
            "python -m ty check src tests",
        ),
    ]


def _gate_definitions() -> dict[str, dict[str, Any]]:
    """Gate definitions whose G3 command list comes from the executed specification."""

    return {
        "G3": {
            "gate_id": "G3",
            "name": "static_quality",
            "commands": [
                {"argv": list(argv), "display": display}
                for argv, display in _static_quality_specs()
            ],
        },
        "G4": {
            "gate_id": "G4",
            "name": "unit_tests",
            "target": "tests/unit",
            "require_contract": False,
        },
        "G5": {
            "gate_id": "G5",
            "name": "integration_tests",
            "target": "tests/integration",
            "require_contract": True,
            "required_contract_test_nodes": list(_FACTORY_CONTRACT_TEST_NODES),
        },
    }


def _normalize_workspace_text(text: str, workspace: Path, evidence_workspace: Path) -> str:
    source = str(workspace)
    target = str(evidence_workspace)
    if source == target:
        return text
    return text.replace(source, target)


def _junit_xml_parse_ok(junit_path: Path) -> bool:
    try:
        ET.parse(junit_path)
    except OSError, ET.ParseError, LookupError, ValueError:
        return False
    return True


def _normalize_junit_xml_text(xml_text: str, workspace: Path, evidence_workspace: Path) -> str:
    if str(workspace) == str(evidence_workspace):
        return xml_text
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError, LookupError, ValueError:
        escape_map = {'"': "&quot;", "'": "&apos;"}
        source = str(workspace)
        escaped_source = xml_escape(source, escape_map)
        escaped_target = xml_escape(str(evidence_workspace), escape_map)
        if escaped_source != source:
            xml_text = xml_text.replace(escaped_source, escaped_target)
        return xml_text.replace(source, escaped_target)
    for element in root.iter():
        if element.text is not None:
            element.text = _normalize_workspace_text(element.text, workspace, evidence_workspace)
        if element.tail is not None:
            element.tail = _normalize_workspace_text(element.tail, workspace, evidence_workspace)
        for key, value in list(element.attrib.items()):
            element.attrib[key] = _normalize_workspace_text(value, workspace, evidence_workspace)
    return ET.tostring(root, encoding="unicode")


def _unparsed_junit_facts() -> dict[str, Any]:
    return {
        "parse_ok": False,
        "tests": 0,
        "passed": 0,
        "failed": 0,
        "errors": 0,
        "skipped": 0,
        "test_names": [],
        "passed_names": [],
        "messages": "",
        "failure_details": [],
    }


def _run_command(
    argv: list[str],
    *,
    display: str,
    cwd: Path,
    env: dict[str, str],
    timeout_s: float,
    redactor: Redactor,
    canonical_workspace: Path | None = None,
) -> CommandResult:
    evidence_workspace = canonical_workspace if canonical_workspace is not None else cwd
    try:
        completed = subprocess.run(
            argv,
            cwd=cwd,
            env=env,
            capture_output=True,
            text=True,
            timeout=max(0.1, timeout_s),
            check=False,
        )
        raw_output = completed.stdout + completed.stderr
        output = redactor.redact_text(
            _normalize_workspace_text(raw_output, cwd, evidence_workspace)
        )
        return CommandResult(
            argv=tuple(argv),
            display=display,
            exit_code=completed.returncode,
            output=output,
            timed_out=False,
        )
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
        raw_output = f"{stdout}{stderr}\ncommand timed out after {timeout_s:.1f}s"
        output = redactor.redact_text(
            _normalize_workspace_text(raw_output, cwd, evidence_workspace)
        )
        return CommandResult(
            argv=tuple(argv),
            display=display,
            exit_code=-1,
            output=output,
            timed_out=True,
        )


def _cited_files(text: str, workspace: Path) -> list[str]:
    found: set[str] = set()
    for match in _CITED_FILE_RE.finditer(text):
        candidate = match.group(0).rstrip(".")
        if (workspace / candidate).is_file():
            found.add(candidate)
    return sorted(found)


def _attempt_evidence_dir(run_dir: Path, attempt: int) -> Path:
    directory = run_dir / "evidence" / f"attempt-{attempt}"
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def _artifact(run_dir: Path, path: Path) -> FileDigest:
    relative = path.relative_to(run_dir).as_posix()
    return FileDigest(path=relative, sha256=sha256_bytes(path.read_bytes()))


def _write_log(
    run_dir: Path,
    gate_id: str,
    name: str,
    content: str,
    redactor: Redactor,
    attempt: int,
) -> Path:
    evidence_dir = _attempt_evidence_dir(run_dir, attempt)
    path = evidence_dir / f"{gate_id}-{name}.log"
    path.write_text(redactor.redact_text(content), encoding="utf-8")
    return path


def _bounded_diagnostics(
    text: str,
    *,
    limit: int = _VERIFIER_DIAGNOSTICS_CHARS,
) -> str:
    if len(text) <= limit:
        return text
    marker = "\n[truncated]"
    return text[: max(0, limit - len(marker))] + marker


def _static_failure_diagnostics(results: list[CommandResult], redactor: Redactor) -> str:
    chunks = (
        f"$ {result.display}\n{redactor.redact_text(result.output).strip()}"
        for result in results
        if result.exit_code != 0 or result.timed_out
    )
    return _bounded_diagnostics("\n".join(chunks))


def _pytest_failure_diagnostics(
    junit_facts: dict[str, Any],
    redactor: Redactor,
) -> list[dict[str, str]] | None:
    records: list[dict[str, str]] = []
    for item in junit_facts["failure_details"]:
        test_id = item["test"]
        if not test_id or item["kind"] != "failure":
            return None
        message = item["message"]
        assertions = []
        for line in item["body"].splitlines():
            match = re.match(r"^E(?:\s+|$)(.*)", line.strip())
            if match and match[1]:
                assertions.append(match[1])
        detail = "\n".join(part for part in (message, "\n".join(assertions)) if part)
        if not detail:
            return None
        records.append(
            {"test": redactor.redact_text(test_id), "detail": redactor.redact_text(detail)}
        )
    if len(json.dumps(records)) > _VERIFIER_DIAGNOSTICS_CHARS:
        return None
    return records


def _timeout_for_gate(limits: LimitTracker, stage: str) -> float:
    limits.check_wall_clock(stage)
    remaining = limits.remaining_wall_clock(stage)
    if remaining <= 0:
        raise LimitExceeded("wall_clock", "verifier wall-clock limit reached")
    configured = limits.limits.tool_timeout_s
    if configured <= 0:
        raise LimitExceeded("wall_clock", "tool timeout budget exhausted")
    return min(remaining, configured)


def _gate_static_quality(
    *,
    workspace: Path,
    run_dir: Path,
    limits: LimitTracker,
    redactor: Redactor,
    attempt: int,
    input_digest: str = "",
    canonical_workspace: Path | None = None,
) -> GateEvidence:
    stage = "verifier_repair"
    started_at = utc_now()
    evidence_workspace = canonical_workspace if canonical_workspace is not None else workspace
    env = _environment(workspace)
    specs = _static_quality_specs()
    run_kwargs: dict[str, Any] = {}
    if canonical_workspace is not None:
        run_kwargs["canonical_workspace"] = canonical_workspace
    results: list[CommandResult] = []
    for argv, display in specs:
        timeout_s = _timeout_for_gate(limits, stage)
        results.append(
            _run_command(
                argv,
                display=display,
                cwd=workspace,
                env=env,
                timeout_s=timeout_s,
                redactor=redactor,
                **run_kwargs,
            )
        )
    combined_output = "\n".join(f"$ {result.display}\n{result.output}" for result in results)
    log_path = _write_log(run_dir, "G3", "static_quality", combined_output, redactor, attempt)
    all_passed = all(result.exit_code == 0 and not result.timed_out for result in results)
    combined_exit = next((result.exit_code for result in results if result.exit_code != 0), 0)
    facts: dict[str, Any] = {
        "commands": [
            {
                "command": result.display,
                "exit_code": result.exit_code,
                "timed_out": result.timed_out,
            }
            for result in results
        ],
        "output_excerpt": combined_output[-_OUTPUT_EXCERPT_CHARS:],
        "diagnostics": _static_failure_diagnostics(results, redactor),
        "cited_files": _cited_files(combined_output, evidence_workspace),
        "input_digest": input_digest,
    }
    finished_at = utc_now()
    return GateEvidence(
        gate_id="G3",
        name="static_quality",
        status="pass" if all_passed else "fail",
        required=True,
        started_at=started_at,
        finished_at=finished_at,
        command=" && ".join(result.display for result in results),
        exit_code=combined_exit,
        facts=facts,
        artifacts=[_artifact(run_dir, log_path)],
    )


def _parse_junit(junit_path: Path) -> dict[str, Any]:
    try:
        root = ET.parse(junit_path).getroot()
    except OSError, ET.ParseError, LookupError, ValueError:
        return _unparsed_junit_facts()
    suites = [root] if root.tag == "testsuite" else list(root.findall("testsuite"))
    if not suites and root.tag == "testsuites":
        suites = list(root.findall("testsuite"))
    total_tests = total_failures = total_errors = total_skipped = 0
    names: list[str] = []
    passed_names: list[str] = []
    messages: list[str] = []
    failure_details: list[dict[str, Any]] = []
    for suite in suites:
        total_tests += int(suite.attrib.get("tests", 0))
        total_failures += int(suite.attrib.get("failures", 0))
        total_errors += int(suite.attrib.get("errors", 0))
        total_skipped += int(suite.attrib.get("skipped", 0))
        for case in suite.findall("testcase"):
            classname = case.attrib.get("classname", "")
            name = case.attrib.get("name", "")
            test_id = f"{classname}::{name}" if classname else name
            names.append(test_id)
            if all(case.find(tag) is None for tag in ("failure", "error", "skipped")):
                passed_names.append(test_id)
            for tag in ("failure", "error"):
                for node in case.findall(tag):
                    raw_message = node.attrib.get("message") or ""
                    raw_body = node.text or ""
                    text = raw_message + "\n" + raw_body
                    messages.append(text)
                    failure_details.append(
                        {
                            "test": test_id,
                            "kind": tag,
                            "message": raw_message.strip(),
                            "body": raw_body.strip(),
                        }
                    )
    passed = max(0, total_tests - total_failures - total_errors - total_skipped)
    return {
        "parse_ok": True,
        "tests": total_tests,
        "passed": passed,
        "failed": total_failures,
        "errors": total_errors,
        "skipped": total_skipped,
        "test_names": names,
        "passed_names": passed_names,
        "messages": "\n".join(messages),
        "failure_details": failure_details,
    }


def _gate_pytest(
    *,
    gate_id: str,
    name: str,
    target: str,
    require_contract: bool,
    required_contract_test_nodes: tuple[str, ...] = (),
    workspace: Path,
    run_dir: Path,
    limits: LimitTracker,
    redactor: Redactor,
    attempt: int,
    input_digest: str = "",
    canonical_workspace: Path | None = None,
) -> GateEvidence:
    stage = "verifier_repair"
    started_at = utc_now()
    evidence_workspace = canonical_workspace if canonical_workspace is not None else workspace
    evidence_dir = _attempt_evidence_dir(run_dir, attempt)
    junit_path = evidence_dir / f"{gate_id}-{name}.xml"
    if junit_path.exists():
        junit_path.unlink()
    env = _environment(workspace)
    argv = [
        sys.executable,
        "-m",
        "pytest",
        target,
        "-q",
        "--junitxml",
        str(junit_path),
        "-p",
        "no:cacheprovider",
    ]
    junit_relative = f"evidence/attempt-{attempt}/{gate_id}-{name}.xml"
    display = f"python -m pytest {target} -q --junitxml {junit_relative}"
    timeout_s = _timeout_for_gate(limits, stage)
    run_kwargs: dict[str, Any] = {}
    if canonical_workspace is not None:
        run_kwargs["canonical_workspace"] = canonical_workspace
    result = _run_command(
        argv,
        display=display,
        cwd=workspace,
        env=env,
        timeout_s=timeout_s,
        redactor=redactor,
        **run_kwargs,
    )
    log_path = _write_log(
        run_dir,
        gate_id,
        name,
        f"$ {display}\n{result.output}",
        redactor,
        attempt,
    )
    artifacts: list[FileDigest] = [_artifact(run_dir, log_path)]
    junit_facts: dict[str, Any]
    if junit_path.is_file():
        original_junit_parse_ok = _junit_xml_parse_ok(junit_path)
        raw_junit_text = junit_path.read_text(encoding="utf-8", errors="replace")
        junit_text = _normalize_junit_xml_text(raw_junit_text, workspace, evidence_workspace)
        redacted_xml = redactor.redact_text(junit_text)
        junit_path.write_text(redacted_xml, encoding="utf-8")
        junit_facts = (
            _parse_junit(junit_path) if original_junit_parse_ok else _unparsed_junit_facts()
        )
        artifacts.append(_artifact(run_dir, junit_path))
    else:
        junit_facts = _unparsed_junit_facts()
    names = [str(item).lower() for item in junit_facts["test_names"]]
    passed_names = {str(item).lower() for item in junit_facts["passed_names"]}
    required_nodes = sorted({str(item).lower() for item in required_contract_test_nodes})
    present_contract_nodes = [node for node in required_nodes if node in passed_names]
    contract_tests = sum(1 for item in names if "schema" in item or "contract" in item)
    http_tests = sum(1 for item in names if "http" in item)
    kafka_tests = sum(
        1 for item in names if "kafka" in item or "consumer" in item or "producer" in item
    )
    combined_text = result.output + "\n" + str(junit_facts.get("messages", ""))
    passed = int(junit_facts["passed"])
    failed = int(junit_facts["failed"])
    errors = int(junit_facts["errors"])
    skipped = int(junit_facts["skipped"])
    parse_ok = bool(junit_facts["parse_ok"])
    criteria = (
        result.exit_code == 0
        and not result.timed_out
        and parse_ok
        and passed > 0
        and failed == 0
        and errors == 0
        and skipped == 0
    )
    if require_contract:
        criteria = (
            criteria
            and contract_tests >= 1
            and http_tests >= 1
            and kafka_tests >= 1
            and all(node in passed_names for node in required_nodes)
        )
    diagnostics = (
        _pytest_failure_diagnostics(junit_facts, redactor)
        if not pytest_has_infrastructure_failure(result.output)
        else None
    )
    facts: dict[str, Any] = {
        "tests": int(junit_facts["tests"]),
        "passed": passed,
        "failed": failed,
        "errors": errors,
        "skipped": skipped,
        "parse_ok": parse_ok,
        "timed_out": result.timed_out,
        "http_tests": http_tests,
        "kafka_tests": kafka_tests,
        "contract_schema_tests": contract_tests,
        "junit": junit_relative if junit_path.is_file() else None,
        "output_excerpt": result.output[-_OUTPUT_EXCERPT_CHARS:],
        "diagnostics": diagnostics,
        "cited_files": _cited_files(combined_text, evidence_workspace),
        "input_digest": input_digest,
    }
    if required_contract_test_nodes:
        facts["contract_test_nodes"] = present_contract_nodes
    return GateEvidence(
        gate_id=gate_id,
        name=name,
        status="pass" if criteria else "fail",
        required=True,
        started_at=started_at,
        finished_at=utc_now(),
        command=display,
        exit_code=result.exit_code,
        facts=facts,
        artifacts=artifacts,
    )


def _execute_gate(
    gate_id: str,
    *,
    definition: dict[str, Any],
    workspace: Path,
    run_dir: Path,
    limits: LimitTracker,
    redactor: Redactor,
    attempt: int,
    input_digest: str,
    canonical_workspace: Path | None = None,
) -> GateEvidence:
    kwargs: dict[str, Any] = {
        "workspace": workspace,
        "run_dir": run_dir,
        "limits": limits,
        "redactor": redactor,
        "attempt": attempt,
        "input_digest": input_digest,
    }
    if canonical_workspace is not None:
        kwargs["canonical_workspace"] = canonical_workspace
    if gate_id == "G3":
        return _gate_static_quality(**kwargs)
    return _gate_pytest(
        gate_id=gate_id,
        name=definition["name"],
        target=definition["target"],
        require_contract=definition["require_contract"],
        required_contract_test_nodes=tuple(definition.get("required_contract_test_nodes", ())),
        **kwargs,
    )


def _persist_gate(
    gate: GateEvidence,
    *,
    run_dir: Path,
    store: RunStore,
    run_id: str,
    redactor: Redactor,
    attempt: int,
) -> None:
    write_gate_evidence_file(run_dir, gate, redactor, attempt=attempt)
    store.record_gate_evidence(
        run_id,
        gate_id=gate.gate_id,
        name=gate.name,
        status=gate.status,
        required=gate.required,
        started_at=gate.started_at,
        finished_at=gate.finished_at,
        command=gate.command,
        exit_code=gate.exit_code,
        facts=gate.facts,
        artifacts=[artifact.model_dump(mode="json") for artifact in gate.artifacts],
    )


def _trace_gate_reuse(
    store: RunStore,
    run_id: str,
    *,
    redactor: Redactor,
    attempt: int,
    input_digest: str,
) -> None:
    record_trace_event(
        store,
        run_id,
        {
            "stage": "verifier_repair",
            "attempt": attempt + 1,
            "event": "gate_reused",
            "status": "pass",
            "payload_digest": input_digest,
        },
        redactor=redactor,
    )


def _execute_gate_with_span(
    gate_id: str,
    *,
    store: RunStore,
    run_id: str,
    parallel_group: str,
    definition: dict[str, Any],
    workspace: Path,
    run_dir: Path,
    limits: LimitTracker,
    redactor: Redactor,
    attempt: int,
    input_digest: str,
    canonical_workspace: Path | None = None,
) -> GateEvidence:
    span_id = store.start_operation_span(
        run_id,
        stage="verifier_repair",
        operation="gate",
        name=gate_id,
        parallel_group=parallel_group,
    )
    started = time.monotonic()
    try:
        gate = _execute_gate(
            gate_id,
            definition=definition,
            workspace=workspace,
            run_dir=run_dir,
            limits=limits,
            redactor=redactor,
            attempt=attempt,
            input_digest=input_digest,
            canonical_workspace=canonical_workspace,
        )
    except BaseException:
        store.finish_operation_span(
            span_id,
            status="error",
            duration_ms=max(0, int(round((time.monotonic() - started) * 1000))),
        )
        raise
    store.finish_operation_span(
        span_id,
        status=gate.status,
        duration_ms=max(0, int(round((time.monotonic() - started) * 1000))),
    )
    return gate


def _run_verifier_gates_serial(
    *,
    workspace: Path,
    run_dir: Path,
    store: RunStore,
    run_id: str,
    limits: LimitTracker,
    redactor: Redactor,
    attempt: int,
) -> list[GateEvidence]:
    definitions = _gate_definitions()
    gates: list[GateEvidence] = []
    group_span_id = store.start_operation_span(
        run_id,
        stage="verifier_repair",
        operation="gate_group",
        name=f"attempt-{attempt}",
    )
    parallel_group = f"verifier-attempt-{attempt}-g{group_span_id}"
    store.set_operation_span_parallel_group(group_span_id, parallel_group)
    group_started = time.monotonic()
    group_status = "ok"
    try:
        for gate_id in ("G3", "G4", "G5"):
            source = scan_gate_source(workspace)
            input_digest = gate_input_digest(
                workspace=workspace,
                gate_id=gate_id,
                gate_definition=definitions[gate_id],
                environment=_environment(workspace),
                source_snapshot=source,
            )
            reusable = (
                find_reusable_gate(
                    store=store,
                    run_dir=run_dir,
                    run_id=run_id,
                    gate_id=gate_id,
                    input_digest=input_digest,
                )
                if source.cacheable
                else None
            )
            if reusable is not None:
                gates.append(reusable)
                _trace_gate_reuse(
                    store, run_id, redactor=redactor, attempt=attempt, input_digest=input_digest
                )
                continue
            gate = _execute_gate_with_span(
                gate_id,
                store=store,
                run_id=run_id,
                parallel_group=parallel_group,
                definition=definitions[gate_id],
                workspace=workspace,
                run_dir=run_dir,
                limits=limits,
                redactor=redactor,
                attempt=attempt,
                input_digest=input_digest,
            )
            _persist_gate(
                gate,
                run_dir=run_dir,
                store=store,
                run_id=run_id,
                redactor=redactor,
                attempt=attempt,
            )
            gates.append(gate)
        return gates
    except BaseException:
        group_status = "error"
        raise
    finally:
        store.finish_operation_span(
            group_span_id,
            status=group_status,
            duration_ms=max(0, int(round((time.monotonic() - group_started) * 1000))),
        )


def run_verifier_gates(
    *,
    workspace: Path,
    run_dir: Path,
    store: RunStore,
    run_id: str,
    limits: LimitTracker,
    redactor: Redactor,
    attempt: int = 0,
    parallel_gates: bool = True,
) -> list[GateEvidence]:
    """Runs independent verifier gates and finalizes evidence in G3–G5 order."""

    run_serial = partial(
        _run_verifier_gates_serial,
        workspace=workspace,
        run_dir=run_dir,
        store=store,
        run_id=run_id,
        limits=limits,
        redactor=redactor,
        attempt=attempt,
    )
    if not parallel_gates:
        return run_serial()

    with gate_room_lifecycle(run_dir) as gate_rooms:
        if gate_rooms is not None:
            gates = _run_verifier_gates_parallel(
                gate_rooms=gate_rooms,
                workspace=workspace,
                run_dir=run_dir,
                store=store,
                run_id=run_id,
                limits=limits,
                redactor=redactor,
                attempt=attempt,
            )
            if gates is not None:
                return gates

    # Parallel setup failed before any gate ran or reuse was recorded.
    return run_serial()


def _run_verifier_gates_parallel(
    *,
    gate_rooms: GateRooms,
    workspace: Path,
    run_dir: Path,
    store: RunStore,
    run_id: str,
    limits: LimitTracker,
    redactor: Redactor,
    attempt: int,
) -> list[GateEvidence] | None:
    snapshot = scan_gate_source(workspace)
    if not snapshot.cacheable:
        return None

    definitions = _gate_definitions()
    environment = _environment(workspace)
    input_digests: dict[str, str] = {}
    reusable: dict[str, GateEvidence | None] = {}
    for gate_id, definition in definitions.items():
        input_digest = gate_input_digest(
            workspace=workspace,
            gate_id=gate_id,
            gate_definition=definition,
            environment=environment,
            source_snapshot=snapshot,
        )
        input_digests[gate_id] = input_digest
        reusable[gate_id] = find_reusable_gate(
            store=store, run_dir=run_dir, run_id=run_id, gate_id=gate_id, input_digest=input_digest
        )

    rooms: dict[str, Path] = {}
    for gate_id, stored_gate in reusable.items():
        if stored_gate is not None:
            continue
        room = gate_room_path(run_dir, gate_id, workspace)
        if not gate_rooms.prepare(workspace, snapshot, room):
            return None
        rooms[gate_id] = room

    executor: ThreadPoolExecutor | None = None
    parallel_group = ""
    group_span_id: int | None = None
    group_started = time.monotonic()
    group_status = "ok"
    if rooms:
        group_span_id = store.start_operation_span(
            run_id,
            stage="verifier_repair",
            operation="gate_group",
            name=f"attempt-{attempt}",
        )
        parallel_group = f"verifier-attempt-{attempt}-g{group_span_id}"
        store.set_operation_span_parallel_group(group_span_id, parallel_group)
    try:
        futures: dict[str, Future[GateEvidence]] = {}
        if rooms:
            executor = ThreadPoolExecutor(max_workers=len(rooms))
            for gate_id, room in rooms.items():
                futures[gate_id] = executor.submit(
                    _execute_gate_with_span,
                    gate_id,
                    store=store,
                    run_id=run_id,
                    parallel_group=parallel_group,
                    definition=definitions[gate_id],
                    workspace=room,
                    run_dir=run_dir,
                    limits=limits,
                    redactor=redactor,
                    attempt=attempt,
                    input_digest=input_digests[gate_id],
                    canonical_workspace=workspace,
                )

        gates: list[GateEvidence] = []
        # Persist each ordered result before waiting for a later gate.
        for gate_id, gate in reusable.items():
            if gate is not None:
                _trace_gate_reuse(
                    store,
                    run_id,
                    redactor=redactor,
                    attempt=attempt,
                    input_digest=input_digests[gate_id],
                )
            else:
                gate = futures[gate_id].result()
                _persist_gate(
                    gate,
                    run_dir=run_dir,
                    store=store,
                    run_id=run_id,
                    redactor=redactor,
                    attempt=attempt,
                )
            gates.append(gate)
        return gates
    except BaseException:
        group_status = "error"
        raise
    finally:
        if executor is not None:
            executor.shutdown(wait=True, cancel_futures=True)
        if group_span_id is not None:
            store.finish_operation_span(
                group_span_id,
                status=group_status,
                duration_ms=max(0, int(round((time.monotonic() - group_started) * 1000))),
            )


__all__ = ["CommandResult", "run_verifier_gates"]
