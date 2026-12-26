from __future__ import annotations

from pathlib import Path

import pytest
from build_helpers import (
    ECHO_CHAIN_DIR,
    REPO_ROOT,
    artifact_payload,
    clean_factory_env,
    only_run_dir,
    start_paused_run,
)
from service_factory.cli import main
from service_factory.digest_vectors import verify_golden_digest_vectors
from service_factory.planner.coverage import validate_plan_coverage
from service_factory.planner.models import DoDPreview, Plan, PlannerOutput
from service_factory.spec.deterministic import run_deterministic_validation

ECHO_CHAIN_DIGEST = "sha256:e9675c76610e9daabdeef68baf5b9b737cda7aa0a406a31727803891d1ccaade"


@pytest.fixture(autouse=True)
def _environment(monkeypatch: pytest.MonkeyPatch) -> None:
    clean_factory_env(monkeypatch)


def test_echo_chain_spec_gate_accepts_contracts_and_deterministic_length_dod() -> None:
    result = run_deterministic_validation(ECHO_CHAIN_DIR)
    assert result.errors == []
    assert result.spec is not None
    spec = result.spec
    assert result.spec_digest == ECHO_CHAIN_DIGEST
    assert spec.service_name == "echo-chain"
    assert "kafka_producer" in spec.requires
    assert "kafka_consumer" in spec.requires
    assert [(op.method, op.path) for op in spec.api] == [("POST", "/echo")]
    events = {event.name: event for event in spec.events}
    assert set(events) == {"echo.requested", "echo.completed"}
    assert events["echo.requested"].role == "consumed"
    assert events["echo.requested"].topic == "echo-chain.requests.v1"
    assert events["echo.requested"].key == "echo_id"
    assert events["echo.completed"].role == "produced"
    assert events["echo.completed"].topic == "echo-chain.results.v1"
    assert events["echo.completed"].key == "echo_id"
    assert len(spec.dod) == 2
    kafka_check = next(check for check in spec.dod if check.type == "kafka_event")
    assert kafka_check.event == "echo.completed"
    assert kafka_check.key == "${echo_id}"
    assert kafka_check.match["data.length"] == 10
    assert kafka_check.match["data.text"] == "hello echo"

    vectors = verify_golden_digest_vectors()
    assert vectors["echo-chain"]["spec_digest"] == ECHO_CHAIN_DIGEST


def test_echo_chain_planner_fixture_covers_spec() -> None:
    result = run_deterministic_validation(ECHO_CHAIN_DIR)
    assert result.spec is not None
    fixture = REPO_ROOT / "fixtures" / "scripted" / "echo-chain" / "planner" / "1.json"
    import json

    structured = json.loads(fixture.read_text(encoding="utf-8"))["structured"]
    output = PlannerOutput(
        plan=Plan.model_validate(structured["plan"]),
        dod_preview=DoDPreview.model_validate(structured["dod_preview"]),
    )
    validate_plan_coverage(result.spec, output)


def test_echo_chain_validate_and_run_pause_with_scripted_fixtures(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("FACTORY_RUNS_DIR", str(tmp_path / "validate-runs"))
    monkeypatch.setenv("FACTORY_SCRIPTED_FIXTURES_DIR", str(REPO_ROOT / "fixtures" / "scripted"))
    monkeypatch.setenv("FACTORY_SCENARIO", "echo-chain")
    assert main(["validate", str(ECHO_CHAIN_DIR)]) == 0
    captured = capsys.readouterr()
    assert "status: pass" in captured.out
    validate_run = only_run_dir(tmp_path / "validate-runs")
    assert not (validate_run / "workspace").exists()

    run_dir, run_id = start_paused_run(
        monkeypatch,
        tmp_path,
        capsys,
        ECHO_CHAIN_DIR,
        scenario="echo-chain",
    )
    assert run_id.endswith("echo-chain-" + run_id.rsplit("-", 1)[1])
    assert not (run_dir / "workspace").exists()
    spec_payload = artifact_payload(run_dir, "spec_gate", "normalized_spec")
    assert spec_payload["spec_digest"] == ECHO_CHAIN_DIGEST
    plan_payload = artifact_payload(run_dir, "planner", "plan")
    assert plan_payload["service_name"] == "echo-chain"
    assert {event["name"] for event in plan_payload["events"]} == {
        "echo.requested",
        "echo.completed",
    }
