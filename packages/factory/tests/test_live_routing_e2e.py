from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Callable, Generator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from build_helpers import StaticReleaseTarget
from factory_harness.digests import canonical_sha256
from factory_harness.metrics import catalog
from factory_harness.model import ModelMessage, ModelRequest
from factory_harness.version import FACTORY_VERSION
from service_factory.cli import main
from service_factory.config import load_config, make_config_redactor
from service_factory.gates.evidence import GateEvidence
from service_factory.gates.report_models import GATE_NAMES
from service_factory.pipeline import build as build_module
from service_factory.pipeline import resume as resume_module

REPO_ROOT = Path(__file__).resolve().parents[3]
PINGPONG_DIR = REPO_ROOT / "specs" / "pingpong"
SCRIPTED_FIXTURES = REPO_ROOT / "fixtures" / "scripted"
_ENV_KEYS = (
    "FACTORY_CONFIG",
    "FACTORY_MODEL_MODE",
    "FACTORY_SCENARIO",
    "FACTORY_LLM_MODEL",
    "FACTORY_LLM_BASE_URL",
    "FACTORY_LLM_API_KEY",
    "FACTORY_LLM_PROVIDER",
    "OPENCODE_API_KEY",
    "ALPHA_API_KEY",
    "BETA_API_KEY",
    "FACTORY_MODEL_ROUTE_DEFAULT",
    "FACTORY_MODEL_ROUTE_SPEC_GATE",
    "FACTORY_MODEL_ROUTE_PLANNER",
    "FACTORY_MODEL_ROUTE_BUILDER",
    "FACTORY_MODEL_ROUTE_VERIFIER_REPAIR",
    "FACTORY_RUNS_DIR",
    "FACTORY_SCRIPTED_FIXTURES_DIR",
    "FACTORY_TARGET",
    "FACTORY_CONFIG",
)


@pytest.fixture(autouse=True)
def _clean_factory_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in _ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.chdir(REPO_ROOT)


def _write_config(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    return path


def _structured(stage: str) -> dict[str, Any]:
    path = SCRIPTED_FIXTURES / "default" / stage / "1.json"
    return json.loads(path.read_text(encoding="utf-8"))["structured"]


def _chat(
    *,
    content: str | None = None,
    tool_calls: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    message: dict[str, Any] = {"role": "assistant", "content": content}
    if tool_calls is not None:
        message["tool_calls"] = tool_calls
    return {
        "choices": [{"message": message, "finish_reason": "tool_calls" if tool_calls else "stop"}],
        "usage": {"prompt_tokens": 12, "completion_tokens": 4},
    }


def _finish_call() -> list[dict[str, Any]]:
    return [
        {
            "id": "call_finish",
            "type": "function",
            "function": {"name": "finish_stage", "arguments": json.dumps({"summary": "done"})},
        }
    ]


def _default_response(call: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    stage = call["stage"]
    if stage == "spec_gate":
        return 200, _chat(content=json.dumps(_structured("spec_gate")))
    if stage == "planner":
        return 200, _chat(content=json.dumps(_structured("planner")))
    if stage == "tool":
        return 200, _chat(tool_calls=_finish_call())
    return 400, {"error": "unknown request"}


@contextmanager
def _routing_stub(
    responder: Callable[[dict[str, Any]], tuple[int, dict[str, Any]]] | None = None,
) -> Generator[tuple[str, list[dict[str, Any]]]]:
    calls: list[dict[str, Any]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length))
            schema = (body.get("response_format") or {}).get("json_schema", {}).get("schema", {})
            properties = set((schema.get("properties") or {}).keys())
            tools = [
                item.get("function", {}).get("name")
                for item in body.get("tools") or []
                if isinstance(item, dict)
            ]
            if "findings" in properties:
                stage = "spec_gate"
            elif "plan" in properties:
                stage = "planner"
            elif tools:
                stage = "tool"
            else:
                stage = "unknown"
            call = {
                "path": self.path,
                "model": body.get("model"),
                "headers": {key.lower(): value for key, value in self.headers.items()},
                "stage": stage,
                "tools": tools,
                "has_response_format": "response_format" in body,
                "tool_calls": body.get("messages"),
            }
            calls.append(call)
            active = responder or _default_response
            status, payload = active(call)
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        address = server.server_address
        host, port = str(address[0]), int(address[1])
        yield f"http://{host}:{port}", calls
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _routed_body(
    *,
    alpha_base: str | None = None,
    beta_base: str | None = None,
    routes: str,
) -> str:
    providers: list[str] = []
    if alpha_base is not None:
        providers.append(
            "[model.providers.alpha]\n"
            'kind = "openai_compatible"\n'
            f'base_url = "{alpha_base}/alpha/v1"\n'
            'api_key_env = "ALPHA_API_KEY"\n'
        )
    if beta_base is not None:
        providers.append(
            "[model.providers.beta]\n"
            'kind = "opencode"\n'
            f'base_url = "{beta_base}/beta/v1"\n'
            'api_key_env = "OPENCODE_API_KEY"\n'
        )
    return (
        '[model]\nmode = "live"\nscenario = "default"\n\n'
        + "\n".join(providers)
        + "\n\n[model.routes]\n"
        + routes
    )


def _run_row(run_dir: Path, run_id: str) -> dict[str, Any]:
    connection = sqlite3.connect(run_dir / "state.sqlite3")
    connection.row_factory = sqlite3.Row
    try:
        row = connection.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
        assert row is not None
        return dict(row)
    finally:
        connection.close()


def _model_calls(run_dir: Path) -> list[dict[str, Any]]:
    connection = sqlite3.connect(run_dir / "state.sqlite3")
    connection.row_factory = sqlite3.Row
    try:
        return [
            dict(row)
            for row in connection.execute("SELECT * FROM model_calls ORDER BY id").fetchall()
        ]
    finally:
        connection.close()


def _run_id_from_output(output: str) -> str:
    for line in output.splitlines():
        if line.startswith("run_id: "):
            return line.split(": ", 1)[1]
    raise AssertionError(f"run_id missing from output: {output!r}")


def _assert_no_secret(paths: list[Path], secrets: list[str]) -> None:
    for path in paths:
        if path.is_file():
            data = path.read_bytes()
            for secret in secrets:
                assert secret.encode("utf-8") not in data, f"{secret} leaked in {path}"


def test_routed_live_pipeline_stage_chains_fallback_opencode_headers_and_snapshot(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    alpha_secret = "alpha-route-secret-value"
    opencode_secret = "opencode-route-secret-value"
    runs_dir = tmp_path / "runs"

    def responder(call: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        if call["path"].startswith("/alpha/v1") and call["model"] == "down-spec":
            return 503, {"error": "unavailable"}
        return _default_response(call)

    with _routing_stub(responder) as (base_url, calls):
        config_path = _write_config(
            tmp_path / "routed.toml",
            _routed_body(
                alpha_base=base_url,
                beta_base=base_url,
                routes=(
                    'default = ["alpha/default-model"]\n'
                    'spec_gate = ["alpha/down-spec", "beta/spec-model"]\n'
                    'planner = ["beta/planner-model"]\n'
                    'builder = ["beta/builder-model"]\n'
                    'verifier_repair = ["alpha/verifier-model"]\n'
                ),
            ),
        )
        monkeypatch.setenv("FACTORY_CONFIG", str(config_path))
        monkeypatch.setenv("FACTORY_RUNS_DIR", str(runs_dir))
        monkeypatch.setenv("FACTORY_SCRIPTED_FIXTURES_DIR", str(SCRIPTED_FIXTURES))
        monkeypatch.setenv("ALPHA_API_KEY", alpha_secret)
        monkeypatch.setenv("OPENCODE_API_KEY", opencode_secret)

        exit_code = main(["run", str(PINGPONG_DIR)])
        captured = capsys.readouterr()

    assert exit_code == 0, captured
    assert "status: paused_for_approval" in captured.out
    assert [(call["path"], call["model"]) for call in calls] == [
        ("/alpha/v1/chat/completions", "down-spec"),
        ("/beta/v1/chat/completions", "spec-model"),
        ("/beta/v1/chat/completions", "planner-model"),
    ]
    assert calls[0]["headers"]["authorization"] == f"Bearer {alpha_secret}"
    for call in calls[1:]:
        assert call["headers"]["authorization"] == f"Bearer {opencode_secret}"
        assert call["headers"]["user-agent"] == f"service-factory/{FACTORY_VERSION}"
        session = call["headers"]["x-opencode-session"]
        assert session.startswith("ses_")
    assert calls[1]["headers"]["x-opencode-session"] == calls[2]["headers"]["x-opencode-session"]

    run_dir = runs_dir / _run_id_from_output(captured.out)
    row = _run_row(run_dir, run_dir.name)
    config_json = json.loads(row["config_json"])
    assert config_json["model_mode"] == "live"
    assert config_json["scenario"] == "default"
    assert config_json["limits"]
    assert config_json["factory_version"] == FACTORY_VERSION
    assert config_json["routing"] == {
        "providers": {"alpha": "openai_compatible", "beta": "opencode"},
        "routes": {
            "builder": ["beta/builder-model"],
            "default": ["alpha/default-model"],
            "planner": ["beta/planner-model"],
            "spec_gate": ["alpha/down-spec", "beta/spec-model"],
            "verifier_repair": ["alpha/verifier-model"],
        },
    }
    assert "base_url" not in json.dumps(config_json["routing"])
    assert "api_key" not in json.dumps(config_json["routing"])
    assert "127.0.0.1" not in row["config_json"]
    assert alpha_secret not in row["config_json"]
    assert opencode_secret not in row["config_json"]
    combined = captured.out + captured.err
    assert alpha_secret not in combined
    assert opencode_secret not in combined
    _assert_no_secret(
        sorted(path for path in runs_dir.rglob("*") if path.is_file()),
        [alpha_secret, opencode_secret],
    )
    metrics_doc = json.loads((run_dir / "metrics.json").read_text(encoding="utf-8"))
    model_calls = metrics_doc["harness_metrics"]["factory_harness_model_calls_total"]["samples"]
    adapters = {sample["labels"]["adapter"] for sample in model_calls}
    assert adapters == {"router"}
    for stage in ("spec_gate", "planner"):
        assert any(
            sample["labels"]["stage"] == stage
            and sample["labels"]["adapter"] == "router"
            and sample["labels"]["outcome"] == "success"
            and sample["value"] >= 1.0
            for sample in model_calls
        ), stage


def test_routed_live_all_targets_unavailable_names_stage_and_targets_without_secrets(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    alpha_secret = "alpha-exhausted-secret-value"
    opencode_secret = "opencode-exhausted-secret-value"
    runs_dir = tmp_path / "runs"

    def responder(call: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        return 429, {"error": "rate limited"}

    with _routing_stub(responder) as (base_url, calls):
        config_path = _write_config(
            tmp_path / "exhausted.toml",
            _routed_body(
                alpha_base=base_url,
                beta_base=base_url,
                routes=(
                    'default = ["alpha/default-model"]\n'
                    'spec_gate = ["alpha/primary-model", "beta/backup-model"]\n'
                ),
            ),
        )
        monkeypatch.setenv("FACTORY_CONFIG", str(config_path))
        monkeypatch.setenv("FACTORY_RUNS_DIR", str(runs_dir))
        monkeypatch.setenv("FACTORY_SCRIPTED_FIXTURES_DIR", str(SCRIPTED_FIXTURES))
        monkeypatch.setenv("ALPHA_API_KEY", alpha_secret)
        monkeypatch.setenv("OPENCODE_API_KEY", opencode_secret)

        exit_code = main(["validate", str(PINGPONG_DIR)])
        captured = capsys.readouterr()

    assert exit_code == 1
    assert [(call["path"], call["model"]) for call in calls] == [
        ("/alpha/v1/chat/completions", "primary-model"),
        ("/beta/v1/chat/completions", "backup-model"),
    ] * 3
    assert "model unavailable" in captured.err
    assert "spec_gate" in captured.err
    assert "alpha/primary-model" in captured.err
    assert "beta/backup-model" in captured.err
    assert alpha_secret not in captured.out + captured.err
    assert opencode_secret not in captured.out + captured.err
    _assert_no_secret(
        sorted(path for path in runs_dir.rglob("*") if path.is_file()),
        [alpha_secret, opencode_secret],
    )


def test_routed_live_schema_failure_does_not_fall_back_to_other_target(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    runs_dir = tmp_path / "runs"

    def responder(call: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        if call["model"] == "bad-schema":
            return 200, _chat(content=json.dumps({"findings": "not-a-list"}))
        return _default_response(call)

    with _routing_stub(responder) as (base_url, calls):
        config_path = _write_config(
            tmp_path / "schema.toml",
            _routed_body(
                alpha_base=base_url,
                beta_base=base_url,
                routes=(
                    'default = ["alpha/default-model"]\n'
                    'spec_gate = ["alpha/bad-schema", "beta/healthy-model"]\n'
                ),
            ),
        )
        monkeypatch.setenv("FACTORY_CONFIG", str(config_path))
        monkeypatch.setenv("FACTORY_RUNS_DIR", str(runs_dir))
        monkeypatch.setenv("FACTORY_SCRIPTED_FIXTURES_DIR", str(SCRIPTED_FIXTURES))
        monkeypatch.setenv("ALPHA_API_KEY", "alpha-schema-secret")
        monkeypatch.setenv("OPENCODE_API_KEY", "opencode-schema-secret")

        exit_code = main(["validate", str(PINGPONG_DIR)])
        captured = capsys.readouterr()

    assert exit_code == 1
    assert [call["model"] for call in calls] == ["bad-schema", "bad-schema", "bad-schema"]
    assert all(call["path"].startswith("/alpha/v1") for call in calls)
    assert "semantic_review_invalid" in captured.err
    assert not any(call["model"] == "healthy-model" for call in calls)
    run_dir = sorted(path for path in runs_dir.iterdir() if path.is_dir())[0]
    assert len(_model_calls(run_dir)) == 3


def test_routed_live_fresh_run_route_change_changes_request_identity_and_target(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    runs_dir = tmp_path / "runs"

    with _routing_stub() as (base_url, calls):
        first_config = _write_config(
            tmp_path / "route-a.toml",
            _routed_body(
                alpha_base=base_url,
                beta_base=base_url,
                routes=(
                    'default = ["alpha/default-model"]\n'
                    'spec_gate = ["alpha/route-a-model", "beta/route-a-backup"]\n'
                ),
            ),
        )
        monkeypatch.setenv("ALPHA_API_KEY", "alpha-route-secret")
        monkeypatch.setenv("OPENCODE_API_KEY", "opencode-route-secret")
        config_a = load_config(first_config)
        assert config_a.model_alias_for_stage("spec_gate") == (
            "alpha/route-a-model>beta/route-a-backup"
        )
        assert config_a.model_alias_for_stage("builder") == "alpha/default-model"

        monkeypatch.setenv("FACTORY_CONFIG", str(first_config))
        monkeypatch.setenv("FACTORY_RUNS_DIR", str(runs_dir))
        monkeypatch.setenv("FACTORY_SCRIPTED_FIXTURES_DIR", str(SCRIPTED_FIXTURES))
        assert main(["validate", str(PINGPONG_DIR)]) == 0
        first_output = capsys.readouterr()
        first_run = runs_dir / _run_id_from_output(first_output.out)
        first_digest = _model_calls(first_run)[0]["request_digest"]

        second_config = _write_config(
            tmp_path / "route-b.toml",
            _routed_body(
                alpha_base=base_url,
                beta_base=base_url,
                routes=(
                    'default = ["alpha/default-model"]\n'
                    'spec_gate = ["beta/route-b-model", "alpha/route-b-backup"]\n'
                ),
            ),
        )
        config_b = load_config(second_config)
        assert config_b.model_alias_for_stage("spec_gate") == (
            "beta/route-b-model>alpha/route-b-backup"
        )
        request_base: dict[str, Any] = {
            "messages": [ModelMessage(role="user", content="same prompt")],
            "metadata": {"stage": "spec_gate", "run_id": "fixed-run"},
        }
        digest_a = canonical_sha256(
            ModelRequest(
                model=config_a.model_alias_for_stage("spec_gate"), **request_base
            ).model_dump(mode="json", exclude={"timeout_s"})
        )
        digest_b = canonical_sha256(
            ModelRequest(
                model=config_b.model_alias_for_stage("spec_gate"), **request_base
            ).model_dump(mode="json", exclude={"timeout_s"})
        )
        assert digest_a != digest_b

        monkeypatch.setenv("FACTORY_CONFIG", str(second_config))
        assert main(["validate", str(PINGPONG_DIR)]) == 0
        second_output = capsys.readouterr()
        second_run = runs_dir / _run_id_from_output(second_output.out)
        second_digest = _model_calls(second_run)[0]["request_digest"]

    assert first_digest != second_digest
    assert [call["model"] for call in calls] == ["route-a-model", "route-b-model"]
    assert [call["path"] for call in calls] == [
        "/alpha/v1/chat/completions",
        "/beta/v1/chat/completions",
    ]


def test_routed_live_default_chain_used_when_stage_route_missing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    runs_dir = tmp_path / "runs"
    with _routing_stub() as (base_url, calls):
        config_path = _write_config(
            tmp_path / "default-only.toml",
            _routed_body(
                beta_base=base_url,
                routes='default = ["beta/default-model"]\n',
            ),
        )
        monkeypatch.setenv("FACTORY_CONFIG", str(config_path))
        monkeypatch.setenv("FACTORY_RUNS_DIR", str(runs_dir))
        monkeypatch.setenv("FACTORY_SCRIPTED_FIXTURES_DIR", str(SCRIPTED_FIXTURES))
        monkeypatch.setenv("OPENCODE_API_KEY", "opencode-default-secret")
        exit_code = main(["validate", str(PINGPONG_DIR)])
        captured = capsys.readouterr()

    assert exit_code == 0, captured
    assert [(call["path"], call["model"]) for call in calls] == [
        ("/beta/v1/chat/completions", "default-model")
    ]


def test_legacy_opencode_live_run_records_bounded_opencode_metrics_label(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    runs_dir = tmp_path / "runs"
    secret = "legacy-opencode-metrics-secret"
    with _routing_stub() as (base_url, calls):
        monkeypatch.setenv("FACTORY_RUNS_DIR", str(runs_dir))
        monkeypatch.setenv("FACTORY_SCRIPTED_FIXTURES_DIR", str(SCRIPTED_FIXTURES))
        monkeypatch.setenv("FACTORY_CONFIG", str(REPO_ROOT / "config" / "factory.toml"))
        monkeypatch.setenv("FACTORY_MODEL_MODE", "live")
        monkeypatch.setenv("FACTORY_LLM_PROVIDER", "opencode")
        monkeypatch.setenv("FACTORY_LLM_MODEL", "opencode-go/stub-model")
        monkeypatch.setenv("FACTORY_LLM_BASE_URL", f"{base_url}/beta/v1")
        monkeypatch.setenv("OPENCODE_API_KEY", secret)
        exit_code = main(["validate", str(PINGPONG_DIR)])
        captured = capsys.readouterr()

    assert exit_code == 0, captured
    assert len(calls) == 1
    assert calls[0]["model"] == "stub-model"
    assert calls[0]["headers"]["x-opencode-session"].startswith("ses_")
    run_dir = runs_dir / _run_id_from_output(captured.out)
    metrics_doc = json.loads((run_dir / "metrics.json").read_text(encoding="utf-8"))
    samples = metrics_doc["harness_metrics"]["factory_harness_model_calls_total"]["samples"]
    positive = [
        (sample["labels"]["stage"], sample["labels"]["adapter"], sample["labels"]["outcome"])
        for sample in samples
        if sample["value"] > 0.0
    ]
    assert ("spec_gate", "opencode", "success") in positive
    assert {sample["labels"]["adapter"] for sample in samples} == {"opencode"}
    assert secret not in captured.out + captured.err


def _assert_applicable_families_present(metrics_doc: dict[str, Any]) -> None:
    families = metrics_doc["harness_metrics"]
    for stage in (
        "spec_gate",
        "planner",
        "human_gate",
        "builder",
        "verifier_repair",
        "release_verify",
        "dod_report",
    ):
        for family_name in catalog.applicable_families(stage):
            assert family_name in families, (stage, family_name)
            samples = families[family_name]["samples"]
            assert samples, (stage, family_name)
            label_names = catalog.METRIC_FAMILIES[family_name].labels
            if "stage" in label_names:
                assert any(sample["labels"].get("stage") == stage for sample in samples), (
                    stage,
                    family_name,
                )
            for sample in samples:
                for key, value in sample["labels"].items():
                    assert key in (*label_names, "le"), (family_name, key)
                    if key != "le":
                        assert (
                            value
                            in {
                                "stage": set(catalog.STAGE_LABEL_VALUES),
                                "outcome": set(catalog.FLOW_OUTCOME_LABEL_VALUES)
                                | set(catalog.RUN_OUTCOME_LABEL_VALUES)
                                | set(catalog.MODEL_CALL_OUTCOME_LABEL_VALUES)
                                | set(catalog.TOOL_OUTCOME_LABEL_VALUES),
                                "adapter": set(catalog.ADAPTER_LABEL_VALUES),
                                "direction": set(catalog.TOKEN_DIRECTION_LABEL_VALUES),
                                "kind": set(catalog.CONTEXT_KIND_LABEL_VALUES),
                                "limit": set(catalog.LIMIT_LABEL_VALUES),
                                "status": set(catalog.MODEL_ERROR_STATUS_LABEL_VALUES),
                                "mode": set(catalog.MODE_LABEL_VALUES),
                                "decision": set(catalog.DECISION_LABEL_VALUES),
                                "tool": set(catalog.TOOL_LABEL_VALUES),
                                "fault": set(catalog.FAULT_LABEL_VALUES),
                            }[key]
                        ), (family_name, key, value)


def test_routed_live_resume_uses_changed_route_for_builder_and_verifier(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    runs_dir = tmp_path / "runs"
    alpha_secret = "alpha-resume-secret-value"
    opencode_secret = "opencode-resume-secret-value"

    with _routing_stub() as (base_url, calls):
        config_a = _write_config(
            tmp_path / "resume-a.toml",
            _routed_body(
                alpha_base=base_url,
                beta_base=base_url,
                routes=(
                    'default = ["alpha/default-model"]\n'
                    'spec_gate = ["alpha/spec-model"]\n'
                    'planner = ["alpha/planner-model"]\n'
                    'builder = ["alpha/builder-a"]\n'
                    'verifier_repair = ["alpha/verifier-a"]\n'
                ),
            ),
        )
        monkeypatch.setenv("FACTORY_CONFIG", str(config_a))
        monkeypatch.setenv("FACTORY_RUNS_DIR", str(runs_dir))
        monkeypatch.setenv("FACTORY_SCRIPTED_FIXTURES_DIR", str(SCRIPTED_FIXTURES))
        monkeypatch.setenv("ALPHA_API_KEY", alpha_secret)
        monkeypatch.setenv("OPENCODE_API_KEY", opencode_secret)
        assert main(["run", str(PINGPONG_DIR)]) == 0
        run_output = capsys.readouterr()
        run_id = _run_id_from_output(run_output.out)
        assert [call["model"] for call in calls] == ["spec-model", "planner-model"]
        assert main(["approve", run_id, "--by", "RouteApprover", "--note", "ok"]) == 0
        approve_output = capsys.readouterr()
        assert "approved_pending_builder" in approve_output.out

        config_b = _write_config(
            tmp_path / "resume-b.toml",
            _routed_body(
                alpha_base=base_url,
                beta_base=base_url,
                routes=(
                    'default = ["beta/default-model"]\n'
                    'spec_gate = ["beta/spec-model"]\n'
                    'planner = ["beta/planner-model"]\n'
                    'builder = ["beta/builder-b"]\n'
                    'verifier_repair = ["beta/verifier-b"]\n'
                ),
            ),
        )
        config_b_loaded = load_config(config_b)
        assert config_b_loaded.model_alias_for_stage("builder") == "beta/builder-b"
        assert config_b_loaded.model_alias_for_stage("verifier_repair") == "beta/verifier-b"
        redactor = make_config_redactor(config_b_loaded)
        assert opencode_secret not in redactor.redact_text(f"x={opencode_secret}")

        gate_status = {"passed": False}

        def fake_verifier_gates(**kwargs: Any) -> list[GateEvidence]:
            del kwargs
            if not gate_status["passed"]:
                gate_status["passed"] = True
                return [
                    GateEvidence(
                        gate_id="G3",
                        name=GATE_NAMES["G3"],
                        status="fail",
                        started_at="2026-12-26T00:00:00Z",
                        finished_at="2026-12-26T00:00:01Z",
                        facts={"output_excerpt": "failed"},
                    )
                ]
            test_facts = {
                "tests": 1,
                "passed": 1,
                "failed": 0,
                "errors": 0,
                "skipped": 0,
                "parse_ok": True,
                "junit": "junit.xml",
            }
            facts_by_gate: dict[str, dict[str, Any]] = {
                "G3": {"commands": [{"display": "lint", "exit_code": 0, "timed_out": False}]},
                "G4": test_facts,
                "G5": {
                    **test_facts,
                    "http_tests": 1,
                    "kafka_tests": 1,
                    "contract_schema_tests": 1,
                },
            }
            return [
                GateEvidence(
                    gate_id=gate_id,
                    name=GATE_NAMES[gate_id],
                    status="pass",
                    started_at="2026-12-26T00:00:00Z",
                    finished_at="2026-12-26T00:00:01Z",
                    facts=facts_by_gate[gate_id],
                )
                for gate_id in ("G3", "G4", "G5")
            ]

        monkeypatch.setattr(build_module, "run_verifier_gates", fake_verifier_gates)
        monkeypatch.setattr(
            resume_module,
            "make_release_target",
            lambda **kwargs: StaticReleaseTarget(kwargs["spec"]),
        )
        monkeypatch.setenv("FACTORY_CONFIG", str(config_b))
        assert main(["run", "--resume", run_id]) == 0
        resume_output = capsys.readouterr()

    assert "status: completed" in resume_output.out
    assert [call["model"] for call in calls] == [
        "spec-model",
        "planner-model",
        "builder-b",
        "verifier-b",
    ]
    assert [call["stage"] for call in calls[2:]] == ["tool", "tool"]
    assert all(call["path"] == "/beta/v1/chat/completions" for call in calls[2:])
    builder_session = calls[2]["headers"]["x-opencode-session"]
    verifier_session = calls[3]["headers"]["x-opencode-session"]
    assert builder_session == verifier_session
    run_dir = runs_dir / run_id
    rows = _model_calls(run_dir)
    assert [(row["stage"], row["adapter"], row["status"]) for row in rows] == [
        ("spec_gate", "router", "committed"),
        ("planner", "router", "committed"),
        ("builder", "router", "committed"),
        ("verifier_repair", "router", "committed"),
    ]
    assert len({row["request_digest"] for row in rows}) == 4
    combined = run_output.out + run_output.err + approve_output.out + resume_output.out
    assert alpha_secret not in combined
    assert opencode_secret not in combined
    _assert_no_secret(
        sorted(path for path in runs_dir.rglob("*") if path.is_file()),
        [alpha_secret, opencode_secret],
    )
    metrics_doc = json.loads((run_dir / "metrics.json").read_text(encoding="utf-8"))
    assert metrics_doc["harness_metrics"]["factory_harness_model_calls_total"]["samples"]
    adapters = {
        sample["labels"]["adapter"]
        for sample in metrics_doc["harness_metrics"]["factory_harness_model_calls_total"]["samples"]
    }
    assert adapters <= set(catalog.ADAPTER_LABEL_VALUES)
    assert adapters == {"router"}
    _assert_applicable_families_present(metrics_doc)
    prom_text = (run_dir / "metrics.prom").read_text(encoding="utf-8")
    for stage in ("spec_gate", "planner", "builder", "verifier_repair"):
        assert f'stage="{stage}"' in prom_text
        assert 'adapter="router"' in prom_text
    assert opencode_secret not in prom_text
    assert alpha_secret not in prom_text
