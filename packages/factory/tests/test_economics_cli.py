from __future__ import annotations

import json
from pathlib import Path

import pytest
from build_helpers import (
    ECHO_CHAIN_DIR,
    PINGPONG_DIR,
    REPO_ROOT,
    clean_factory_env,
    configure_scripted,
    only_run_dir,
    run_id_from_output,
)
from factory_harness.state.store import RunStore
from service_factory.cli import main


@pytest.fixture(autouse=True)
def _environment(monkeypatch: pytest.MonkeyPatch) -> None:
    clean_factory_env(monkeypatch)
    monkeypatch.chdir(REPO_ROOT)


def _make_completed_run(runs_dir: Path) -> str:
    run_id = "20261227T120000Z-demo-a1b2c3"
    run_dir = runs_dir / run_id
    store = RunStore(run_dir / "state.sqlite3")
    try:
        store.create_run(run_id, "demo", "live", "0.1.0", status="completed")
        store.update_run(run_id, status="completed")
        for gate_id in ("G1", "G2", "G3", "G4", "G5", "G6", "G7", "G8", "G9"):
            store.record_gate_evidence(
                run_id,
                gate_id=gate_id,
                name=gate_id.lower(),
                status="pass",
                required=True,
                started_at="2026-12-27T12:00:00Z",
                finished_at="2026-12-27T12:00:01Z",
                command="gate",
                exit_code=0,
                facts={},
                artifacts=[],
            )
        call_id, _ = store.start_model_call(
            run_id, "spec_gate", "default", "sha256:" + "a" * 64, "opencode", attempt=1
        )
        store.complete_model_call(call_id, {"ok": True}, 100, 20, "stop", 100)
        request_id = store.start_model_api_request(
            run_id,
            logical_call_id=call_id,
            stage="spec_gate",
            model_call_index=1,
            attempt=1,
            scenario="default",
            request_digest="sha256:" + "a" * 64,
            provider="opencode",
            adapter="opencode",
            model_id="model-a",
            reason="initial",
            fallback_index=0,
            repair_cycle=None,
        )
        store.complete_model_api_request(
            request_id,
            outcome="success",
            duration_ms=100,
            billing_status="measured",
            input_tokens=100,
            output_tokens=20,
            cached_input_tokens=0,
            total_tokens=120,
            total_tokens_source="derived",
            usage_source="provider_reported",
            usage_semantics="openai_chat_completions_v1",
        )
    finally:
        store.close()
    return run_id


def test_economics_cli_writes_machine_and_human_reports(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    runs_dir = tmp_path / "runs"
    run_id = _make_completed_run(runs_dir)
    monkeypatch.setenv("FACTORY_RUNS_DIR", str(runs_dir))
    pricing = tmp_path / "pricing.json"
    pricing.write_text(
        json.dumps(
            {
                "schema_version": "1",
                "pricing_version": "v1",
                "source": "test",
                "entries": [
                    {
                        "provider": "opencode",
                        "model_id": "model-a",
                        "billing_mode": "payg",
                        "input_per_million": 1.0,
                        "cached_input_per_million": 0.5,
                        "output_per_million": 2.0,
                        "source": "test",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    json_out = tmp_path / "out" / "cohort.json"
    md_out = tmp_path / "out" / "cohort.md"

    code = main(
        [
            "economics",
            run_id,
            "--pricing",
            str(pricing),
            "--json",
            str(json_out),
            "--md",
            str(md_out),
        ]
    )
    captured = capsys.readouterr()
    assert code == 0, captured
    assert json_out.is_file() and md_out.is_file()
    document = json.loads(json_out.read_text(encoding="utf-8"))
    assert document["cohort"]["total_attempts"] == 1
    assert document["kpis"]["cost_per_attempt"]["value"] == pytest.approx(0.00014)
    assert document["kpis"]["cost_per_attempt"]["status"] == "estimated"
    assert "Cost per Attempt" in md_out.read_text(encoding="utf-8")
    assert run_id in captured.out


def test_economics_cli_missing_run_fails_closed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("FACTORY_RUNS_DIR", str(tmp_path / "runs"))
    code = main(["economics", "missing-run"])
    captured = capsys.readouterr()
    assert code == 2
    assert "run not found" in captured.err


def test_scripted_run_writes_economics_files(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    runs_dir = configure_scripted(monkeypatch, tmp_path, scenario="echo-chain")
    code = main(["run", str(ECHO_CHAIN_DIR)])
    captured = capsys.readouterr()
    assert code == 0, captured
    run_dir = only_run_dir(runs_dir)
    run_id = run_id_from_output(captured.out)
    assert run_dir.name == run_id
    economics_path = run_dir / "economics.json"
    markdown_path = run_dir / "economics.md"
    assert economics_path.is_file()
    assert markdown_path.is_file()
    document = json.loads(economics_path.read_text(encoding="utf-8"))
    assert document["run_id"] == run_id
    assert document["status"] == "paused_for_approval"
    assert document["measurement"]["request_source"] == "ledger"
    assert document["totals"]["api_requests"] >= 1
    assert document["stages"]["spec_gate"]["usage"]["input_tokens"]["status"] == "fixture"
    spec_context = document["stages"]["spec_gate"]["context"]
    assert spec_context["input_output_ratio"]["status"] == "fixture"
    assert spec_context["cache_hit_ratio"]["status"] == "unavailable"


def test_invalid_optional_economics_input_does_not_change_run_or_approval_outcome(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    runs_dir = configure_scripted(monkeypatch, tmp_path, scenario="echo-chain")
    monkeypatch.setenv("FACTORY_PRICING_FILE", str(tmp_path / "missing-pricing.json"))
    code = main(["run", str(ECHO_CHAIN_DIR)])
    captured = capsys.readouterr()
    assert code == 0, captured
    assert "status: paused_for_approval" in captured.out
    assert "warning: economics report failed:" in captured.err
    run_id = run_id_from_output(captured.out)
    run_dir = runs_dir / run_id
    assert not (run_dir / "economics.json").exists()

    code = main(["approve", run_id, "--by", "Approver"])
    captured = capsys.readouterr()
    assert code == 0, captured
    assert "status: approved_pending_builder" in captured.out
    assert "warning: economics report failed:" in captured.err


def test_live_run_config_snapshots_model_identity(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from test_live_mode_e2e import _live_stub  # reuse local stub server

    runs_dir = configure_scripted(monkeypatch, tmp_path, scenario="default")
    with _live_stub() as (base_url, _calls):
        monkeypatch.setenv("FACTORY_MODEL_MODE", "live")
        monkeypatch.setenv("FACTORY_LLM_MODEL", "stub-alias")
        monkeypatch.setenv("FACTORY_LLM_BASE_URL", base_url)
        monkeypatch.setenv("FACTORY_LLM_API_KEY", "test-key-value")
        code = main(["run", str(PINGPONG_DIR)])
        captured = capsys.readouterr()
        assert code == 0, captured
        run_dir = runs_dir / run_id_from_output(captured.out)
        store = RunStore(run_dir / "state.sqlite3")
        try:
            config = json.loads(store.get_run(run_dir.name)["config_json"])
        finally:
            store.close()
        assert config["model_provider"] == "openai_compatible"
        assert config["model_alias"] == "stub-alias"
        assert "test-key-value" not in json.dumps(config)
