from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path
from typing import Any, Literal

import pytest
from service_factory.cli import main
from service_factory.release import (
    BuildImageResult,
    DeployResult,
    ObservabilityResult,
    ReadyResult,
    SmokeCheckResult,
    SmokeResult,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
PINGPONG_DIR = REPO_ROOT / "specs" / "pingpong"
ECHO_CHAIN_DIR = REPO_ROOT / "specs" / "echo-chain"
FACTORY_CONFIG_PATH = REPO_ROOT / "config" / "factory.toml"
ENV_KEYS = (
    "FACTORY_CONFIG",
    "FACTORY_MODEL_MODE",
    "FACTORY_SCENARIO",
    "FACTORY_LLM_MODEL",
    "FACTORY_LLM_BASE_URL",
    "FACTORY_LLM_API_KEY",
    "FACTORY_RUNS_DIR",
    "FACTORY_SCRIPTED_FIXTURES_DIR",
    "FACTORY_TARGET",
    "KAFKA_SASL_PASSWORD",
    "KAFKA_SASL_USERNAME",
    "KAFKA_SASL_MECHANISM",
    "KAFKA_SECURITY_PROTOCOL",
    "FACTORY_SHARED_CHART_DIR",
    "FACTORY_WAIT_READY_TIMEOUT_S",
    "FACTORY_ARGOCD_VERIFY_TLS",
    "FACTORY_ARGOCD_APP",
    "FACTORY_ARGOCD_TOKEN",
    "FACTORY_ARGOCD_URL",
    "FACTORY_KUBECONFIG",
    "FACTORY_KUBECTL_BIN",
    "FACTORY_BUILDCTL_BIN",
    "FACTORY_BUILDKIT_ADDR",
    "FACTORY_REGISTRY",
    "FACTORY_GITOPS_USER",
    "FACTORY_GITOPS_TOKEN",
    "FACTORY_GITOPS_REMOTE",
    "FACTORY_GITOPS_BRANCH",
    "FACTORY_GITOPS_REPO",
    "FACTORY_PRICING_FILE",
    "FACTORY_ACCEPTANCE_FILE",
)
TABLES = (
    "runs",
    "checkpoints",
    "model_calls",
    "tool_calls",
    "artifacts",
    "approvals",
    "gate_evidence",
    "trace_events",
)


def clean_factory_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.chdir(REPO_ROOT)


def configure_scripted(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    scenario: str = "default",
    fixtures_dir: Path | None = None,
    config_path: Path | None = None,
) -> Path:
    runs_dir = tmp_path / "runs"
    monkeypatch.setenv("FACTORY_RUNS_DIR", str(runs_dir))
    monkeypatch.setenv(
        "FACTORY_SCRIPTED_FIXTURES_DIR",
        str(fixtures_dir if fixtures_dir is not None else REPO_ROOT / "fixtures" / "scripted"),
    )
    monkeypatch.setenv("FACTORY_SCENARIO", scenario)
    monkeypatch.setenv("FACTORY_MODEL_MODE", "scripted")
    if config_path is not None:
        monkeypatch.setenv("FACTORY_CONFIG", str(config_path))
    return runs_dir


def run_id_from_output(output: str) -> str:
    for line in output.splitlines():
        if line.startswith("run_id: "):
            return line.split(": ", 1)[1]
    raise AssertionError(f"run_id missing from output: {output!r}")


def only_run_dir(runs_dir: Path) -> Path:
    entries = sorted(path for path in runs_dir.iterdir() if path.is_dir())
    assert len(entries) == 1, entries
    return entries[0]


def start_paused_run(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    spec_folder: Path,
    *,
    scenario: str = "default",
    fixtures_dir: Path | None = None,
    config_path: Path | None = None,
) -> tuple[Path, str]:
    runs_dir = configure_scripted(
        monkeypatch,
        tmp_path,
        scenario=scenario,
        fixtures_dir=fixtures_dir,
        config_path=config_path,
    )
    code = main(["run", str(spec_folder)])
    captured = capsys.readouterr()
    assert code == 0, captured
    assert "status: paused_for_approval" in captured.out
    run_id = run_id_from_output(captured.out)
    run_dir = runs_dir / run_id
    assert run_dir.is_dir()
    return run_dir, run_id


def approve(
    run_id: str,
    capsys: pytest.CaptureFixture[str],
    *,
    approver: str = "Alice",
    note: str = "approved for build",
) -> None:
    code = main(["approve", run_id, "--by", approver, "--note", note])
    captured = capsys.readouterr()
    assert code == 0, captured
    assert "status: approved_pending_builder" in captured.out


def resume(
    run_id: str,
    capsys: pytest.CaptureFixture[str],
    *,
    kafka_bootstrap: str | None = None,
    monkeypatch: pytest.MonkeyPatch | None = None,
) -> tuple[int, str, str]:
    if kafka_bootstrap is not None and monkeypatch is not None:
        monkeypatch.setenv("KAFKA_BOOTSTRAP_SERVERS", kafka_bootstrap)
    code = main(["run", "--resume", run_id])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def connect(run_dir: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(run_dir / "state.sqlite3")
    conn.row_factory = sqlite3.Row
    return conn


def rows(
    conn: sqlite3.Connection, query: str, params: tuple[Any, ...] = ()
) -> list[dict[str, Any]]:
    return [dict(row) for row in conn.execute(query, params).fetchall()]


def run_row(run_dir: Path, run_id: str) -> dict[str, Any]:
    conn = connect(run_dir)
    try:
        return rows(conn, "SELECT * FROM runs WHERE run_id = ?", (run_id,))[0]
    finally:
        conn.close()


def execute_sql(run_dir: Path, statement: str, params: tuple[Any, ...] = ()) -> None:
    conn = connect(run_dir)
    try:
        conn.execute(statement, params)
        conn.commit()
    finally:
        conn.close()


def artifact_payload(run_dir: Path, stage: str, artifact_type: str) -> dict[str, Any]:
    path = run_dir / "artifacts" / stage / f"{artifact_type}.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(document["payload"], dict)
    return document["payload"]


def state_snapshot(run_dir: Path) -> dict[str, Any]:
    conn = connect(run_dir)
    try:
        tables = {table: rows(conn, f"SELECT * FROM {table} ORDER BY rowid") for table in TABLES}
    finally:
        conn.close()
    return {
        "tables": tables,
        "metrics_json": (run_dir / "metrics.json").read_bytes(),
        "metrics_prom": (run_dir / "metrics.prom").read_bytes(),
        "trace": (run_dir / "trace.jsonl").read_bytes(),
    }


def artifact_paths(run_dir: Path) -> list[str]:
    artifacts = run_dir / "artifacts"
    if not artifacts.exists():
        return []
    return sorted(
        str(path.relative_to(run_dir)).replace(os.sep, "/")
        for path in run_dir.rglob("*")
        if path.is_file() and path.is_relative_to(artifacts)
    )


def metric_value(metrics_doc: dict[str, Any], family: str, **labels: str) -> float:
    for sample in metrics_doc["harness_metrics"][family]["samples"]:
        if sample["labels"] == labels:
            return float(sample["value"])
    raise AssertionError(f"sample not found: {family} {labels}")


def bounded_prom_check(prom_text: str, run_id: str, forbidden_content: tuple[str, ...]) -> None:
    from prometheus_client.parser import text_string_to_metric_families

    allowed_keys = {
        "stage",
        "outcome",
        "adapter",
        "direction",
        "kind",
        "limit",
        "status",
        "mode",
        "decision",
        "tool",
        "fault",
        "le",
    }
    for family in text_string_to_metric_families(prom_text):
        for sample in family.samples:
            for key, value in sample.labels.items():
                assert key in allowed_keys, (family.name, key, value)
                if key == "le":
                    assert value == "+Inf" or value.replace(".", "").isdigit()
                else:
                    assert " " not in value
    for forbidden in (run_id, *forbidden_content):
        assert forbidden not in prom_text


class StaticReleaseTarget:
    """Fast deterministic ReleaseTarget test double without Docker or Kafka."""

    target_kind: Literal["local", "kubernetes"] = "local"

    def __init__(
        self,
        spec: Any,
        *,
        fail_at: str | None = None,
        cleanup_calls: list[bool] | None = None,
    ) -> None:
        self._spec = spec
        self._fail_at = fail_at
        self.cleanup_calls = cleanup_calls if cleanup_calls is not None else []
        self.call_order: list[str] = []
        self.image_digest = "sha256:" + "a" * 64

    def build_image(self) -> BuildImageResult:
        self.call_order.append("build_image")
        if self._fail_at == "build_image":
            return BuildImageResult(
                ok=False,
                image_digest=None,
                image_tag="fake:tag",
                command="fake:build",
                exit_code=1,
                facts={"build_ok": False, "error": "injected build failure"},
            )
        return BuildImageResult(
            ok=True,
            image_digest=self.image_digest,
            image_tag="fake:tag",
            command="fake:build",
            exit_code=0,
            facts={"build_ok": True},
        )

    def deploy(self, build: BuildImageResult) -> DeployResult:
        del build
        self.call_order.append("deploy")
        ok = self._fail_at != "deploy"
        return DeployResult(
            ok=ok,
            target_kind="local",
            command="fake:deploy",
            exit_code=0 if ok else 1,
            facts={
                "deploy_ok": ok,
                **({} if ok else {"error": "injected deploy failure"}),
            },
        )

    def wait_ready(self, build: BuildImageResult, deploy: DeployResult) -> ReadyResult:
        del build, deploy
        self.call_order.append("wait_ready")
        ok = self._fail_at != "wait_ready"
        return ReadyResult(
            ok=ok,
            command="fake:wait_ready",
            exit_code=0 if ok else 1,
            facts={
                "healthy": ok,
                "containers": [
                    {
                        "service": "api",
                        "state": "running",
                        "health": "healthy" if ok else "unhealthy",
                    }
                ],
            },
        )

    def smoke(self, build: BuildImageResult, ready: ReadyResult) -> SmokeResult:
        del build, ready
        self.call_order.append("smoke")
        ok = self._fail_at != "smoke"
        checks = [
            SmokeCheckResult(
                check_id=check.id,
                check_type=check.type,
                passed=ok,
                facts={"fake": True},
            )
            for check in self._spec.dod
        ]
        return SmokeResult(
            ok=ok,
            run_marker="fake-run-marker",
            checks=checks,
            command="fake:smoke",
            exit_code=0 if ok else 1,
            facts={"all_passed": ok},
        )

    def observability_check(
        self, build: BuildImageResult, ready: ReadyResult, smoke: SmokeResult
    ) -> ObservabilityResult:
        del build, ready, smoke
        self.call_order.append("observability_check")
        ok = self._fail_at != "observability"
        return ObservabilityResult(
            ok=ok,
            command="fake:observability",
            exit_code=0 if ok else 1,
            facts={
                "target_kind": "local",
                "required_series_present": ok,
                "missing_series": [] if ok else [{"name": "http_requests_total", "labels": {}}],
                "dashboard_valid": ok,
                "dashboard_queries": ["http_requests_total"],
                "dashboard_missing_series": [],
            },
        )

    def cleanup(self) -> None:
        self.cleanup_calls.append(True)
