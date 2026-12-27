"""Reuse of latest verified green gate evidence with matching inputs and artifacts."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from factory_harness.digests import sha256_bytes
from factory_harness.state.store import RunStore

from service_factory.gates.evidence import GateEvidence
from service_factory.gates.reporter import gate_evidence_is_valid

_REUSABLE_GATE_IDS = frozenset({"G3", "G4", "G5"})


def _load_json_text(raw: Any) -> Any:
    if not isinstance(raw, str) or not raw:
        return None
    try:
        return json.loads(raw)
    except TypeError, ValueError:
        return None


def _artifacts_are_intact(run_dir: Path, raw_artifacts: Any) -> bool:
    if not isinstance(raw_artifacts, list) or not raw_artifacts:
        return False
    try:
        root = run_dir.resolve()
    except OSError, RuntimeError, ValueError:
        return False
    for item in raw_artifacts:
        if not isinstance(item, dict):
            return False
        raw_path = item.get("path")
        expected_sha = item.get("sha256")
        if not isinstance(raw_path, str) or not raw_path:
            return False
        if not isinstance(expected_sha, str) or not expected_sha:
            return False
        try:
            candidate = Path(raw_path)
            resolved = (
                (root / candidate).resolve() if not candidate.is_absolute() else candidate.resolve()
            )
        except OSError, RuntimeError, ValueError:
            return False
        if resolved == root or not resolved.is_relative_to(root):
            return False
        try:
            if not resolved.is_file():
                return False
            data = resolved.read_bytes()
        except OSError, RuntimeError, ValueError:
            return False
        if sha256_bytes(data) != expected_sha:
            return False
    return True


def find_reusable_gate(
    *,
    store: RunStore,
    run_dir: Path,
    run_id: str,
    gate_id: str,
    input_digest: str,
) -> GateEvidence | None:
    """Returns the latest green evidence for a gate only when identity and artifacts match."""

    if gate_id not in _REUSABLE_GATE_IDS:
        return None
    latest_row: dict[str, Any] | None = None
    latest_id = -1
    for row in store.list_gate_evidence(run_id):
        if row.get("gate_id") != gate_id:
            continue
        raw_id = row.get("id")
        row_id = raw_id if isinstance(raw_id, int) and not isinstance(raw_id, bool) else 0
        if latest_row is None or row_id >= latest_id:
            latest_row = row
            latest_id = row_id
    if latest_row is None:
        return None
    if latest_row.get("status") != "pass":
        return None

    facts = _load_json_text(latest_row.get("facts_json"))
    artifacts = _load_json_text(latest_row.get("artifacts_json"))
    if not isinstance(facts, dict) or not isinstance(artifacts, list):
        return None
    if facts.get("input_digest") != input_digest:
        return None

    raw_required = latest_row.get("required")
    if isinstance(raw_required, bool):
        required = raw_required
    elif isinstance(raw_required, int):
        required = bool(raw_required)
    else:
        return None

    try:
        gate = GateEvidence.model_validate(
            {
                "gate_id": latest_row.get("gate_id"),
                "name": latest_row.get("name"),
                "status": latest_row.get("status"),
                "required": required,
                "started_at": latest_row.get("started_at"),
                "finished_at": latest_row.get("finished_at"),
                "command": latest_row.get("command") or "",
                "exit_code": latest_row.get("exit_code"),
                "facts": facts,
                "artifacts": artifacts,
            }
        )
    except Exception:
        return None
    if not gate_evidence_is_valid(gate):
        return None
    if not _artifacts_are_intact(run_dir, artifacts):
        return None
    return gate


__all__ = ["find_reusable_gate"]
