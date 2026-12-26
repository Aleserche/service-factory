from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from service_factory.cli import main

REPO_ROOT = Path(__file__).resolve().parents[3]
PINGPONG_DIR = REPO_ROOT / "specs" / "pingpong"
SECRET = "supersecretTOKENvalue123"
PRIVATE_IP = "10.20.30.40"
_ENV_KEYS = (
    "FACTORY_CONFIG",
    "FACTORY_MODEL_MODE",
    "FACTORY_SCENARIO",
    "FACTORY_LLM_MODEL",
    "FACTORY_LLM_BASE_URL",
    "FACTORY_LLM_API_KEY",
    "FACTORY_RUNS_DIR",
    "FACTORY_SCRIPTED_FIXTURES_DIR",
    "FACTORY_TARGET",
)


@pytest.fixture(autouse=True)
def _clean_factory_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in _ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.chdir(REPO_ROOT)


def test_cli_validate_redacts_secret_and_private_address_everywhere(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    spec_dir = tmp_path / "spec"
    shutil.copytree(PINGPONG_DIR, spec_dir)
    spec_file = spec_dir / "spec.yaml"
    original = spec_file.read_text(encoding="utf-8")
    old_purpose = (
        'purpose: "Accepts a ping over HTTP and synchronously publishes one pong event '
        'to Kafka before returning 202."'
    )
    assert old_purpose in original
    new_purpose = (
        'purpose: "Accepts a ping with Authorization: Bearer '
        f'{SECRET} forwarded from {PRIVATE_IP} and publishes one pong event."'
    )
    spec_file.write_text(original.replace(old_purpose, new_purpose, 1), encoding="utf-8")

    runs_dir = tmp_path / "runs"
    monkeypatch.setenv("FACTORY_RUNS_DIR", str(runs_dir))
    monkeypatch.setenv(
        "FACTORY_SCRIPTED_FIXTURES_DIR",
        str(REPO_ROOT / "fixtures" / "scripted"),
    )

    exit_code = main(["validate", str(spec_dir)])
    captured = capsys.readouterr()

    assert exit_code == 1
    run_dirs = sorted(path for path in runs_dir.iterdir() if path.is_dir())
    assert len(run_dirs) == 1
    run_dir = run_dirs[0]

    verdict_path = run_dir / "artifacts" / "spec_gate" / "validation_verdict.json"
    assert verdict_path.is_file()
    assert not (run_dir / "artifacts" / "spec_gate" / "normalized_spec.json").exists()
    verdict = json.loads(verdict_path.read_text(encoding="utf-8"))
    codes = {error["code"] for error in verdict["payload"]["errors"]}
    assert {"secret_detected", "private_address_detected"} <= codes

    secret_bytes = SECRET.encode("utf-8")
    ip_bytes = PRIVATE_IP.encode("utf-8")
    for path in sorted(runs_dir.rglob("*")):
        if not path.is_file():
            continue
        data = path.read_bytes()
        assert secret_bytes not in data, f"secret leaked in {path}"
        assert ip_bytes not in data, f"private address leaked in {path}"

    combined_output = captured.out + captured.err
    assert SECRET not in combined_output
    assert PRIVATE_IP not in combined_output

    assert (run_dir / "trace.jsonl").is_file()
    assert (run_dir / "metrics.json").is_file()
    assert (run_dir / "metrics.prom").is_file()
