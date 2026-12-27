from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from build_helpers import (
    PINGPONG_DIR,
    REPO_ROOT,
    bounded_prom_check,
    clean_factory_env,
    resume,
    start_paused_run,
)
from factory_harness.metrics import aggregate_run_metrics, write_aggregate_files
from factory_harness.redaction import scan_sensitive_text
from factory_harness.state.store import RunStore
from service_factory.approvals import ApprovalArtifact, compute_run_digests
from service_factory.cli import main
from service_factory.config import FactoryConfig
from service_factory.release.scope import target_scope_digest

pytestmark = pytest.mark.docker
LOCAL_SCOPE_DIGEST = target_scope_digest(FactoryConfig())


@pytest.fixture(autouse=True)
def _environment(monkeypatch: pytest.MonkeyPatch) -> None:
    clean_factory_env(monkeypatch)


def test_five_consecutive_scripted_local_target_runs_are_green(
    kafka_bootstrap: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    run_dirs: list[Path] = []
    run_ids: list[str] = []
    replay_artifact = tmp_path / "replay-approval.json"
    for index in range(5):
        run_dir, run_id = start_paused_run(
            monkeypatch, tmp_path, capsys, PINGPONG_DIR, scenario="default"
        )
        if index == 0:
            with RunStore(run_dir / "state.sqlite3") as store:
                digests = compute_run_digests(store, run_dir, run_id)
            artifact = ApprovalArtifact.model_validate(
                {
                    "schema_version": "2",
                    "target_scope_digest": LOCAL_SCOPE_DIGEST,
                    "decision": "yes",
                    **digests.model_dump(mode="json"),
                    "approver": "DemoApprover",
                    "decided_at": (datetime.now(UTC) + timedelta(hours=1)).strftime(
                        "%Y-%m-%dT%H:%M:%SZ"
                    ),
                    "note": "recorded replay approval for consecutive runs",
                }
            )
            replay_artifact.write_text(artifact.model_dump_json(indent=2) + "\n", encoding="utf-8")
        approve_code = main(["approve", run_id, "--from-artifact", str(replay_artifact)])
        approve_output = capsys.readouterr()
        assert approve_code == 0, approve_output
        assert "status: approved_pending_builder" in approve_output.out
        code, out, err = resume(
            run_id, capsys, kafka_bootstrap=kafka_bootstrap, monkeypatch=monkeypatch
        )
        assert code == 0, (index, out, err)
        report = json.loads((run_dir / "report.json").read_text(encoding="utf-8"))
        assert report["overall"] == "pass", index
        assert report["target"]["kind"] == "local"
        assert report["manual_edits"] == {"count": 0, "entries": []}
        assert [gate["gate_id"] for gate in report["gates"]] == [
            "G1",
            "G2",
            "G3",
            "G4",
            "G5",
            "G6",
            "G7",
            "G8",
            "G9",
        ]
        assert all(gate["status"] == "pass" for gate in report["gates"]), index
        metrics_doc = json.loads((run_dir / "metrics.json").read_text(encoding="utf-8"))
        assert (run_dir / "metrics.prom").is_file()
        assert (run_dir / "trace.jsonl").is_file()
        assert metrics_doc["status"] == "completed"
        for sample in metrics_doc["harness_metrics"]["factory_harness_limit_hits_total"]["samples"]:
            assert float(sample["value"]) == 0.0, sample
        max_wall = float(report["limits"].get("max_wall_clock_s", 2400))
        assert float(metrics_doc["wall_clock_s"]) <= max_wall
        prom_text = (run_dir / "metrics.prom").read_text(encoding="utf-8")
        assert run_id not in prom_text
        bounded_prom_check(prom_text, run_id, ("pingpong", "pingpong.pongs.v1"))
        for relative in ("report.json", "report.md", "metrics.json", "metrics.prom", "trace.jsonl"):
            text = (run_dir / relative).read_text(encoding="utf-8")
            assert scan_sensitive_text(text) == [], relative
        run_dirs.append(run_dir)
        run_ids.append(run_id)

    assert len(set(run_ids)) == 5
    aggregate = aggregate_run_metrics(run_dirs, kind="consecutive_runs")
    assert aggregate["run_count"] == 5
    assert all(run["status"] == "completed" for run in aggregate["runs"])
    assert all(run["gates"].get("G9") == "pass" for run in aggregate["runs"])
    assert aggregate["trace_summary"]["total_events"] > 0
    per_run_pauses = []
    for run_dir in run_dirs:
        metrics_doc = json.loads((run_dir / "metrics.json").read_text(encoding="utf-8"))
        per_run_pauses.append(
            float(
                metrics_doc["harness_metrics"]["factory_harness_human_gate_pause_duration_seconds"][
                    "samples"
                ][0]["value"]
            )
        )
    aggregate_pause = float(
        aggregate["harness_metrics"]["factory_harness_human_gate_pause_duration_seconds"][
            "samples"
        ][0]["value"]
    )
    assert aggregate_pause == max(per_run_pauses)
    assert aggregate_pause > 0.0
    aggregate_text = json.dumps(aggregate, sort_keys=True)
    for run_id in run_ids:
        assert run_id not in aggregate_text
    assert scan_sensitive_text(aggregate_text) == []
    out_dir = tmp_path / "aggregate"
    json_path, prom_path, trace_path = write_aggregate_files(
        out_dir, run_dirs, kind="consecutive_runs"
    )
    assert json_path.is_file() and prom_path.is_file() and trace_path.is_file()
    prom_text = prom_path.read_text(encoding="utf-8")
    bounded_prom_check(prom_text, run_ids[0], ("pingpong", "pingpong.pongs.v1"))
    for run_id in run_ids:
        assert run_id not in prom_text
        assert run_id not in json_path.read_text(encoding="utf-8")
    assert scan_sensitive_text(prom_text) == []
    assert scan_sensitive_text(json_path.read_text(encoding="utf-8")) == []
    assert str(REPO_ROOT) not in prom_text
