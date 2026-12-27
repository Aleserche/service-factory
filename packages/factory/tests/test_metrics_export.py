from __future__ import annotations

import json
import os
import socket
import threading
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx
import pytest
from build_helpers import (
    ECHO_CHAIN_DIR,
    PINGPONG_DIR,
    REPO_ROOT,
    StaticReleaseTarget,
    clean_factory_env,
    configure_scripted,
    run_id_from_output,
    run_row,
)
from factory_harness.metrics.run_export import render_run_metrics
from factory_harness.redaction import Redactor
from prometheus_client.parser import text_string_to_metric_families
from service_factory.cli import main
from service_factory.gates.evidence import GateEvidence
from service_factory.metrics_export import (
    ENV_PUSHGATEWAY_URL,
    PUSHGATEWAY_TTL_SECONDS,
    export_run_metrics,
)
from service_factory.pipeline import build as build_module
from service_factory.pipeline import resume as resume_module

RUN_ID = "20261227T120000Z-demo-a1b2c3"


@pytest.fixture(autouse=True)
def _environment(monkeypatch: pytest.MonkeyPatch) -> None:
    clean_factory_env(monkeypatch)
    monkeypatch.delenv(ENV_PUSHGATEWAY_URL, raising=False)
    monkeypatch.chdir(REPO_ROOT)


def _economics_document(run_id: str) -> dict[str, Any]:
    return {
        "schema_version": "1",
        "run_id": run_id,
        "mode": "scripted",
        "factory_version": "0.4.2",
        "service_name": "demo",
        "status": "completed",
        "model": {"ids": ["model-a"], "providers": ["scripted"]},
        "outcome": {"success": True, "gates": {"G1": "pass"}},
        "acceptance": {"status": "unavailable"},
        "measurement": {"physical_request_count_status": "verified"},
        "wall_clock": {"value": 1.5, "status": "measured"},
        "totals": {
            "usage": {"input_tokens": {"value": 10, "status": "measured"}},
            "cost": {"accounted": {"value": 0.01, "status": "estimated"}},
        },
        "stages": {},
        "context": {},
        "cost": {"accounted": {"value": 0.01, "status": "estimated"}},
    }


def _set_mtime(path: Path, timestamp: float) -> None:
    os.utime(path, (timestamp, timestamp))


def _write_economics(
    run_dir: Path,
    *,
    run_id: str | None = None,
    document: Any | None = None,
) -> None:
    run_dir.mkdir(parents=True, exist_ok=True)
    if document is None:
        document = _economics_document(run_id or run_dir.name)
    (run_dir / "economics.json").write_text(json.dumps(document), encoding="utf-8")


def _recording_transport(
    requests: list[httpx.Request],
    *,
    status_code: int = 202,
    handler: Any | None = None,
) -> httpx.MockTransport:
    def default_handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if handler is not None:
            return handler(request)
        return httpx.Response(status_code)

    return httpx.MockTransport(default_handler)


@dataclass(frozen=True)
class _RecordedRequest:
    method: str
    path: str
    body: bytes
    content_type: str


class _FakePushgateway:
    def __init__(self) -> None:
        self.requests: list[_RecordedRequest] = []
        self.status = 202
        self._lock = threading.Lock()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_PUT(self) -> None:  # noqa: N802 - stdlib handler naming
                self._record()

            def do_DELETE(self) -> None:  # noqa: N802 - stdlib handler naming
                self._record()

            def _record(self) -> None:
                length = int(self.headers.get("Content-Length") or "0")
                body = self.rfile.read(length) if length else b""
                with outer._lock:
                    outer.requests.append(
                        _RecordedRequest(
                            method=self.command,
                            path=self.path,
                            body=body,
                            content_type=self.headers.get("Content-Type") or "",
                        )
                    )
                self.send_response(outer.status)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, format: str, *args: Any) -> None:
                del format, args

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}"

    def __enter__(self) -> _FakePushgateway:
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)


@contextmanager
def _fake_gateway() -> Generator[_FakePushgateway]:
    with _FakePushgateway() as gateway:
        yield gateway


def _passing_verifier_gates() -> list[GateEvidence]:
    pytest_facts = {
        "tests": 1,
        "passed": 1,
        "failed": 0,
        "errors": 0,
        "skipped": 0,
        "parse_ok": True,
        "junit": "junit.xml",
    }
    return [
        GateEvidence(
            gate_id=gate_id,
            name=name,
            status="pass",
            started_at="2026-12-26T00:00:00Z",
            finished_at="2026-12-26T00:00:01Z",
            exit_code=0,
            facts=facts,
        )
        for gate_id, name, facts in (
            ("G3", "static_quality", {"commands": [{"exit_code": 0, "timed_out": False}]}),
            ("G4", "unit_tests", pytest_facts),
            (
                "G5",
                "integration_tests",
                {**pytest_facts, "http_tests": 1, "kafka_tests": 1, "contract_schema_tests": 1},
            ),
        )
    ]


def _record_passing_verifier_gates(**kwargs: Any) -> list[GateEvidence]:
    gates = _passing_verifier_gates()
    store = kwargs["store"]
    run_id = kwargs["run_id"]
    for gate in gates:
        store.record_gate_evidence(
            run_id,
            gate_id=gate.gate_id,
            name=gate.name,
            status=gate.status,
            required=True,
            started_at=gate.started_at,
            finished_at=gate.finished_at,
            command="gate",
            exit_code=gate.exit_code,
            facts=gate.facts,
            artifacts=[],
        )
    return gates


def _closed_local_url() -> str:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    return f"http://127.0.0.1:{port}"


def test_export_noop_when_env_unset_or_blank(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_dir = tmp_path / "runs" / RUN_ID
    _write_economics(run_dir)
    requests: list[httpx.Request] = []

    for value in (None, "", "   "):
        if value is None:
            monkeypatch.delenv(ENV_PUSHGATEWAY_URL, raising=False)
        else:
            monkeypatch.setenv(ENV_PUSHGATEWAY_URL, value)
        with httpx.Client(transport=_recording_transport(requests)) as client:
            assert (
                export_run_metrics(run_dir, redactor=Redactor(), client=client, now=1000.0) is None
            )
    assert requests == []


def test_cli_noop_with_blank_url_emits_no_warning(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure_scripted(monkeypatch, tmp_path, scenario="echo-chain")
    monkeypatch.setenv(ENV_PUSHGATEWAY_URL, "   ")
    code = main(["run", str(ECHO_CHAIN_DIR)])
    captured = capsys.readouterr()
    assert code == 0, captured
    assert "status: paused_for_approval" in captured.out
    assert "warning:" not in captured.err


def test_export_pushes_rendered_metrics_and_cleans_only_expired_sibling_groups(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runs_dir = tmp_path / "runs"
    now = 1_800_000_000.0
    run_dir = runs_dir / RUN_ID
    _write_economics(run_dir)
    (run_dir / "state.sqlite3").write_bytes(b"")
    _set_mtime(run_dir / "state.sqlite3", now - 10 * PUSHGATEWAY_TTL_SECONDS)

    old_ok = runs_dir / "20261225T120000Z-old-a1b2c3"
    old_ok.mkdir()
    (old_ok / "state.sqlite3").write_bytes(b"")
    _set_mtime(old_ok / "state.sqlite3", now - PUSHGATEWAY_TTL_SECONDS - 60)

    old_ok2 = runs_dir / "20261224T120000Z-old2-a1b2c3"
    old_ok2.mkdir()
    (old_ok2 / "state.sqlite3").write_bytes(b"")
    _set_mtime(old_ok2 / "state.sqlite3", now - PUSHGATEWAY_TTL_SECONDS - 3600)

    recent = runs_dir / "20261227T110000Z-recent-a1b2c3"
    recent.mkdir()
    (recent / "state.sqlite3").write_bytes(b"")
    _set_mtime(recent / "state.sqlite3", now - PUSHGATEWAY_TTL_SECONDS + 60)

    no_state = runs_dir / "20261220T120000Z-nostate-a1b2c3"
    no_state.mkdir()

    invalid_name = runs_dir / "-invalid-old"
    invalid_name.mkdir()
    (invalid_name / "state.sqlite3").write_bytes(b"")
    _set_mtime(invalid_name / "state.sqlite3", now - PUSHGATEWAY_TTL_SECONDS - 60)

    monkeypatch.setenv(ENV_PUSHGATEWAY_URL, "http://gateway.test:9091/")
    requests: list[httpx.Request] = []
    with httpx.Client(transport=_recording_transport(requests)) as client:
        result = export_run_metrics(run_dir, redactor=Redactor(), client=client, now=now)

    assert result is None
    puts = [request for request in requests if request.method == "PUT"]
    deletes = [request for request in requests if request.method == "DELETE"]
    assert len(puts) == 1
    put = puts[0]
    assert put.url.path == f"/metrics/job/factory-run/run_id/{RUN_ID}"
    body = put.content.decode("utf-8")
    assert "factory_run_info{" in body
    assert f'run_id="{RUN_ID}"' in body
    assert "factory_run_wall_clock_seconds" in body
    assert {request.url.path for request in deletes} == {
        f"/metrics/job/factory-run/run_id/{old_ok.name}",
        f"/metrics/job/factory-run/run_id/{old_ok2.name}",
    }
    assert len(deletes) == 2


def test_export_cleanup_errors_are_ignored_after_successful_push(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runs_dir = tmp_path / "runs"
    now = 1_800_000_000.0
    run_dir = runs_dir / RUN_ID
    _write_economics(run_dir)
    old = runs_dir / "20261225T120000Z-old-a1b2c3"
    old.mkdir()
    (old / "state.sqlite3").write_bytes(b"")
    _set_mtime(old / "state.sqlite3", now - PUSHGATEWAY_TTL_SECONDS - 60)

    monkeypatch.setenv(ENV_PUSHGATEWAY_URL, "http://gateway.test:9091")
    requests: list[httpx.Request] = []

    def failing_delete(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.method == "DELETE":
            raise httpx.ConnectError("delete failed", request=request)
        return httpx.Response(202)

    with httpx.Client(transport=httpx.MockTransport(failing_delete)) as client:
        result = export_run_metrics(run_dir, redactor=Redactor(), client=client, now=now)

    assert result is None
    assert [request.method for request in requests] == ["PUT", "DELETE"]


def test_export_push_failure_returns_safe_code_and_skips_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runs_dir = tmp_path / "runs"
    now = 1_800_000_000.0
    run_dir = runs_dir / RUN_ID
    _write_economics(run_dir)
    old = runs_dir / "20261225T120000Z-old-a1b2c3"
    old.mkdir()
    (old / "state.sqlite3").write_bytes(b"")
    _set_mtime(old / "state.sqlite3", now - PUSHGATEWAY_TTL_SECONDS - 60)

    monkeypatch.setenv(ENV_PUSHGATEWAY_URL, "http://secret-gateway.internal:9091")
    requests: list[httpx.Request] = []
    with httpx.Client(transport=_recording_transport(requests, status_code=500)) as client:
        result = export_run_metrics(run_dir, redactor=Redactor(), client=client, now=now)

    assert result == "metrics export failed: pushgateway_error"
    assert "secret-gateway.internal" not in result
    assert "http://" not in result
    assert [request.method for request in requests] == ["PUT"]

    requests.clear()

    def connect_error(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        raise httpx.ConnectError("failed http://secret-gateway.internal:9091", request=request)

    with httpx.Client(transport=httpx.MockTransport(connect_error)) as client:
        result = export_run_metrics(run_dir, redactor=Redactor(), client=client, now=now)

    assert result == "metrics export failed: pushgateway_error"
    assert "secret-gateway.internal" not in result
    assert "http://" not in result


@pytest.mark.parametrize(
    "base_url",
    [
        "ftp://gateway.test:9091",
        "http://gateway.test:notaport",
        "http://user:pass@gateway.test:9091",
        "http://gateway.test:9091?x=1",
        "not a url",
    ],
)
def test_export_invalid_pushgateway_url_is_safe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, base_url: str
) -> None:
    run_dir = tmp_path / "runs" / RUN_ID
    _write_economics(run_dir)
    monkeypatch.setenv(ENV_PUSHGATEWAY_URL, base_url)
    requests: list[httpx.Request] = []
    with httpx.Client(transport=_recording_transport(requests)) as client:
        result = export_run_metrics(run_dir, redactor=Redactor(), client=client, now=1000.0)
    assert result == "metrics export failed: pushgateway_url_invalid"
    assert "gateway.test" not in result
    assert "http" not in result
    assert requests == []


@pytest.mark.parametrize(
    "payload",
    [None, "{not-json", "[]"],
    ids=["missing", "malformed-json", "non-object"],
)
def test_export_missing_or_malformed_economics_returns_economics_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, payload: str | None
) -> None:
    run_dir = tmp_path / "runs" / RUN_ID
    run_dir.mkdir(parents=True)
    if payload is not None:
        (run_dir / "economics.json").write_text(payload, encoding="utf-8")
    monkeypatch.setenv(ENV_PUSHGATEWAY_URL, "http://gateway.test:9091")
    requests: list[httpx.Request] = []
    with httpx.Client(transport=_recording_transport(requests)) as client:
        result = export_run_metrics(run_dir, redactor=Redactor(), client=client, now=1000.0)
    assert result == "metrics export failed: economics_unavailable"
    assert requests == []


def test_cli_run_approve_resume_push_to_same_group_without_changing_outcome(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    with _fake_gateway() as gateway:
        runs_dir = configure_scripted(monkeypatch, tmp_path, scenario="default")
        monkeypatch.setenv(ENV_PUSHGATEWAY_URL, gateway.url)

        code = main(["run", str(PINGPONG_DIR)])
        captured = capsys.readouterr()
        assert code == 0, captured
        assert "status: paused_for_approval" in captured.out
        assert "warning:" not in captured.err
        run_id = run_id_from_output(captured.out)
        run_dir = runs_dir / run_id
        assert (run_dir / "economics.json").is_file()
        group_path = f"/metrics/job/factory-run/run_id/{run_id}"
        assert [(request.method, request.path) for request in gateway.requests] == [
            ("PUT", group_path)
        ]
        body = gateway.requests[0].body.decode("utf-8")
        assert "factory_run_info{" in body
        assert f'run_id="{run_id}"' in body
        assert gateway.requests[0].content_type == "text/plain; version=0.0.4; charset=utf-8"

        gateway.requests.clear()
        code = main(["approve", run_id, "--by", "Alice"])
        captured = capsys.readouterr()
        assert code == 0, captured
        assert "status: approved_pending_builder" in captured.out
        assert "warning:" not in captured.err
        assert [(request.method, request.path) for request in gateway.requests] == [
            ("PUT", group_path)
        ]
        assert run_row(run_dir, run_id)["status"] == "approved_pending_builder"

        gateway.requests.clear()
        monkeypatch.setattr(
            build_module, "run_verifier_gates", lambda **_: _passing_verifier_gates()
        )
        monkeypatch.setattr(
            resume_module,
            "make_release_target",
            lambda **kwargs: StaticReleaseTarget(kwargs["spec"]),
        )
        code = main(["run", "--resume", run_id])
        captured = capsys.readouterr()
        assert code == 0, captured
        assert "status: completed" in captured.out
        assert "warning:" not in captured.err
        assert [(request.method, request.path) for request in gateway.requests] == [
            ("PUT", group_path)
        ]
        assert run_row(run_dir, run_id)["status"] == "completed"


def test_cli_reject_pushes_updated_status_snapshot_without_changing_outcome(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    with _fake_gateway() as gateway:
        runs_dir = configure_scripted(monkeypatch, tmp_path, scenario="default")
        monkeypatch.setenv(ENV_PUSHGATEWAY_URL, gateway.url)

        code = main(["run", str(PINGPONG_DIR)])
        captured = capsys.readouterr()
        assert code == 0, captured
        run_id = run_id_from_output(captured.out)
        run_dir = runs_dir / run_id
        group_path = f"/metrics/job/factory-run/run_id/{run_id}"
        gateway.requests.clear()

        code = main(["reject", run_id, "--by", "Carol", "--note", "not ready"])
        captured = capsys.readouterr()
        assert code == 0, captured
        assert "status: rejected_by_human" in captured.out
        assert "warning:" not in captured.err
        assert [(request.method, request.path) for request in gateway.requests] == [
            ("PUT", group_path)
        ]
        body = gateway.requests[0].body.decode("utf-8")
        assert "factory_run_info{" in body
        assert 'status="rejected_by_human"' in body
        assert run_row(run_dir, run_id)["status"] == "rejected_by_human"


def test_cli_reject_push_failure_warns_without_changing_outcome(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    with _fake_gateway() as gateway:
        gateway.status = 500
        runs_dir = configure_scripted(monkeypatch, tmp_path, scenario="default")
        monkeypatch.setenv(ENV_PUSHGATEWAY_URL, gateway.url)

        code = main(["run", str(PINGPONG_DIR)])
        captured = capsys.readouterr()
        assert code == 0, captured
        run_id = run_id_from_output(captured.out)
        gateway.requests.clear()

        code = main(["reject", run_id, "--by", "Carol"])
        captured = capsys.readouterr()
        assert code == 0, captured
        assert "status: rejected_by_human" in captured.out
        assert "warning: metrics export failed: pushgateway_error" in captured.err
        assert run_row(runs_dir / run_id, run_id)["status"] == "rejected_by_human"


def test_real_pipeline_economics_renders_info_tokens_and_gate_series(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    runs_dir = configure_scripted(monkeypatch, tmp_path, scenario="default")

    code = main(["run", str(PINGPONG_DIR)])
    captured = capsys.readouterr()
    assert code == 0, captured
    run_id = run_id_from_output(captured.out)

    code = main(["approve", run_id, "--by", "Alice"])
    captured = capsys.readouterr()
    assert code == 0, captured
    assert "status: approved_pending_builder" in captured.out

    monkeypatch.setattr(build_module, "run_verifier_gates", _record_passing_verifier_gates)
    monkeypatch.setattr(
        resume_module,
        "make_release_target",
        lambda **kwargs: StaticReleaseTarget(kwargs["spec"]),
    )
    code = main(["run", "--resume", run_id])
    captured = capsys.readouterr()
    assert code == 0, captured
    assert "status: completed" in captured.out

    document = json.loads((runs_dir / run_id / "economics.json").read_text(encoding="utf-8"))
    assert document["status"] == "completed"
    text = render_run_metrics(document)

    series: dict[str, list[tuple[dict[str, str], float]]] = {}
    for family in text_string_to_metric_families(text):
        for sample in family.samples:
            series.setdefault(sample.name, []).append((dict(sample.labels), sample.value))

    assert "factory_run_info" in series
    info_labels = [labels for labels, _ in series["factory_run_info"]]
    assert len(info_labels) == 1
    assert info_labels[0]["run_id"] == run_id
    assert info_labels[0]["model"] == "scripted"
    assert info_labels[0]["spec"] == "pingpong"
    assert info_labels[0]["mode"] == "scripted"
    assert info_labels[0]["status"] == "completed"
    assert info_labels[0]["success"] == "true"

    assert "factory_run_tokens" in series
    run_tokens = {
        labels["token_kind"]: (labels, value)
        for labels, value in series["factory_run_tokens"]
        if labels["scope"] == "run" and labels["stage"] == "all"
    }
    assert set(run_tokens) >= {"input", "output"}
    for token_kind in ("input", "output"):
        labels, value = run_tokens[token_kind]
        assert labels["run_id"] == run_id
        assert labels["measurement"] == "fixture"
        assert value > 0

    assert "factory_run_gate_status" in series
    gates = {labels["gate"]: labels["status"] for labels, _ in series["factory_run_gate_status"]}
    assert set(gates) == {f"G{number}" for number in range(1, 10)}
    assert all(status == "pass" for status in gates.values())
    for labels, value in series["factory_run_gate_status"]:
        assert labels["run_id"] == run_id
        assert labels["model"] == "scripted"
        assert labels["spec"] == "pingpong"
        assert value == 1.0


def test_cli_http_500_warns_without_changing_run_or_approval_outcome(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    with _fake_gateway() as gateway:
        gateway.status = 500
        runs_dir = configure_scripted(monkeypatch, tmp_path, scenario="default")
        monkeypatch.setenv(ENV_PUSHGATEWAY_URL, gateway.url)

        code = main(["run", str(PINGPONG_DIR)])
        captured = capsys.readouterr()
        assert code == 0, captured
        assert "status: paused_for_approval" in captured.out
        assert "warning: metrics export failed: pushgateway_error" in captured.err
        assert gateway.url not in captured.err
        assert "http://" not in captured.err
        run_id = run_id_from_output(captured.out)
        run_dir = runs_dir / run_id
        assert run_row(run_dir, run_id)["status"] == "paused_for_approval"

        code = main(["approve", run_id, "--by", "Alice"])
        captured = capsys.readouterr()
        assert code == 0, captured
        assert "status: approved_pending_builder" in captured.out
        assert "warning: metrics export failed: pushgateway_error" in captured.err
        assert gateway.url not in captured.err
        assert run_row(run_dir, run_id)["status"] == "approved_pending_builder"


def test_cli_unreachable_pushgateway_warns_without_changing_run_outcome(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    unreachable = _closed_local_url()
    configure_scripted(monkeypatch, tmp_path, scenario="echo-chain")
    monkeypatch.setenv(ENV_PUSHGATEWAY_URL, unreachable)

    code = main(["run", str(ECHO_CHAIN_DIR)])
    captured = capsys.readouterr()
    assert code == 0, captured
    assert "status: paused_for_approval" in captured.out
    assert "warning: metrics export failed: pushgateway_error" in captured.err
    assert unreachable not in captured.err
    assert "127.0.0.1" not in captured.err
