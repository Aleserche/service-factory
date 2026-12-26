"""Single-writer SQLite RunStore v1 (WAL, eight tables, PRAGMA user_version)."""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from factory_harness.digests import canonical_json
from factory_harness.state.artifacts import ArtifactMeta
from factory_harness.state.envelope import utc_now

SCHEMA_VERSION = 1
TABLES: tuple[str, ...] = (
    "runs",
    "checkpoints",
    "model_calls",
    "tool_calls",
    "artifacts",
    "approvals",
    "gate_evidence",
    "trace_events",
)

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
    service_name TEXT NOT NULL,
    mode TEXT NOT NULL,
    status TEXT NOT NULL,
    next_stage TEXT,
    factory_version TEXT NOT NULL,
    spec_digest TEXT,
    error_code TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    config_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS checkpoints (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    stage TEXT NOT NULL,
    step TEXT NOT NULL,
    artifact_type TEXT,
    artifact_path TEXT,
    artifact_sha256 TEXT,
    counters_json TEXT NOT NULL,
    model_call_index INTEGER NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS model_calls (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    stage TEXT NOT NULL,
    attempt INTEGER NOT NULL DEFAULT 0,
    model_call_index INTEGER NOT NULL,
    scenario TEXT NOT NULL,
    request_digest TEXT NOT NULL,
    adapter TEXT NOT NULL,
    status TEXT NOT NULL,
    response_json TEXT,
    tokens_in INTEGER,
    tokens_out INTEGER,
    finish_reason TEXT,
    error_code TEXT,
    duration_ms INTEGER,
    created_at TEXT NOT NULL,
    UNIQUE(run_id, stage, model_call_index)
);

CREATE TABLE IF NOT EXISTS tool_calls (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    stage TEXT NOT NULL,
    tool_name TEXT NOT NULL,
    action_key TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    status TEXT NOT NULL,
    input_digest TEXT NOT NULL,
    result_json TEXT,
    error_code TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(run_id, idempotency_key)
);

CREATE TABLE IF NOT EXISTS artifacts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    stage TEXT NOT NULL,
    artifact_type TEXT NOT NULL,
    path TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(run_id, stage, artifact_type)
);

CREATE TABLE IF NOT EXISTS approvals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    decision TEXT NOT NULL,
    spec_digest TEXT NOT NULL,
    plan_digest TEXT NOT NULL,
    dod_digest TEXT NOT NULL,
    template_manifest_digest TEXT NOT NULL,
    factory_version TEXT NOT NULL,
    approver TEXT NOT NULL,
    decided_at TEXT NOT NULL,
    note TEXT,
    source_artifact_digest TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS gate_evidence (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    gate_id TEXT NOT NULL,
    name TEXT NOT NULL,
    status TEXT NOT NULL,
    required INTEGER NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    command TEXT,
    exit_code INTEGER,
    facts_json TEXT NOT NULL,
    artifacts_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS trace_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    ts TEXT NOT NULL,
    stage TEXT,
    attempt INTEGER,
    event TEXT NOT NULL,
    status TEXT,
    duration_ms INTEGER,
    tokens_in INTEGER,
    tokens_out INTEGER,
    tool TEXT,
    idempotency_key TEXT,
    error_code TEXT,
    payload_digest TEXT
);
"""

_TRACE_FIELDS: tuple[str, ...] = (
    "ts",
    "run_id",
    "stage",
    "attempt",
    "event",
    "status",
    "duration_ms",
    "tokens_in",
    "tokens_out",
    "tool",
    "idempotency_key",
    "error_code",
    "payload_digest",
)

_RUN_UPDATABLE: frozenset[str] = frozenset(
    {
        "service_name",
        "mode",
        "status",
        "next_stage",
        "factory_version",
        "spec_digest",
        "error_code",
        "config_json",
        "config",
    }
)


class UnsupportedSchemaVersion(RuntimeError):
    """Raised when a run database has a newer schema version than supported."""

    def __init__(self, found_version: int, supported_version: int = SCHEMA_VERSION) -> None:
        self.found_version = found_version
        self.supported_version = supported_version
        super().__init__(
            f"unsupported RunStore schema version {found_version}; "
            f"this build supports up to version {supported_version}"
        )


class RunStore:
    """Single-writer SQLite store for all run state."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        conn = sqlite3.connect(str(self.path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        self._conn: sqlite3.Connection | None = conn
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA busy_timeout=5000")
            row = conn.execute("PRAGMA user_version").fetchone()
            version = int(row[0]) if row is not None else 0
            if version > SCHEMA_VERSION:
                raise UnsupportedSchemaVersion(version)
            if version == 0:
                conn.executescript(_SCHEMA_SQL)
                conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
                conn.commit()
        except Exception:
            conn.close()
            self._conn = None
            raise

    def _connection(self) -> sqlite3.Connection:
        if self._conn is None:
            raise RuntimeError("RunStore is closed")
        return self._conn

    # -- runs ---------------------------------------------------------------
    def create_run(
        self,
        run_id: str,
        service_name: str,
        mode: str,
        factory_version: str,
        status: str = "running",
        next_stage: str | None = None,
        config: Any = None,
    ) -> None:
        now = utc_now()
        config_json = canonical_json(config if config is not None else {})
        with self._lock, self._connection() as conn:
            conn.execute(
                """
                INSERT INTO runs (
                    run_id, service_name, mode, status, next_stage, factory_version,
                    spec_digest, error_code, created_at, updated_at, config_json
                ) VALUES (?, ?, ?, ?, ?, ?, NULL, NULL, ?, ?, ?)
                """,
                (
                    run_id,
                    service_name,
                    mode,
                    status,
                    next_stage,
                    factory_version,
                    now,
                    now,
                    config_json,
                ),
            )

    def get_run(self, run_id: str) -> dict[str, Any]:
        with self._lock:
            row = (
                self._connection()
                .execute("SELECT * FROM runs WHERE run_id = ?", (run_id,))
                .fetchone()
            )
        if row is None:
            raise KeyError(run_id)
        return dict(row)

    def update_run(self, run_id: str, **fields: Any) -> None:
        if "config" in fields and "config_json" in fields:
            raise ValueError("pass either config or config_json, not both")
        unknown = set(fields) - _RUN_UPDATABLE
        if unknown:
            raise ValueError(f"cannot update runs fields: {sorted(unknown)}")
        updates: dict[str, Any] = dict(fields)
        if "config" in updates:
            updates["config_json"] = canonical_json(updates.pop("config"))
        updates["updated_at"] = utc_now()
        columns = ", ".join(f"{column} = ?" for column in updates)
        values = [*updates.values(), run_id]
        with self._lock, self._connection() as conn:
            cursor = conn.execute(f"UPDATE runs SET {columns} WHERE run_id = ?", values)
            if cursor.rowcount == 0:
                raise KeyError(run_id)

    # -- artifacts and checkpoints -----------------------------------------
    def _upsert_artifact(
        self,
        conn: sqlite3.Connection,
        run_id: str,
        meta: ArtifactMeta,
        *,
        created_at: str | None = None,
    ) -> int:
        created = meta.created_at or created_at or utc_now()
        cursor = conn.execute(
            """
            INSERT INTO artifacts (run_id, stage, artifact_type, path, sha256, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(run_id, stage, artifact_type) DO UPDATE SET
                path = excluded.path,
                sha256 = excluded.sha256,
                created_at = excluded.created_at
            RETURNING id
            """,
            (run_id, meta.stage, meta.artifact_type, meta.path, meta.sha256, created),
        )
        row = cursor.fetchone()
        return int(row[0])

    def record_artifact(
        self,
        run_id: str,
        stage: str,
        artifact_type: str,
        path: str,
        sha256: str,
        created_at: str | None = None,
    ) -> int:
        meta = ArtifactMeta(
            run_id=run_id,
            stage=stage,
            artifact_type=artifact_type,
            path=path,
            sha256=sha256,
            created_at=created_at or utc_now(),
        )
        with self._lock, self._connection() as conn:
            return self._upsert_artifact(conn, run_id, meta)

    def commit_step(
        self,
        run_id: str,
        stage: str,
        step: str,
        counters: dict[str, Any],
        model_call_index: int,
        artifacts: Iterable[ArtifactMeta] | None = None,
    ) -> int:
        """Atomically inserts a checkpoint and all artifact metadata rows."""
        artifact_list = list(artifacts) if artifacts is not None else []
        primary = artifact_list[0] if artifact_list else None
        now = utc_now()
        counters_json = canonical_json(counters)
        with self._lock, self._connection() as conn:
            cursor = conn.execute(
                """
                INSERT INTO checkpoints (
                    run_id, stage, step, artifact_type, artifact_path, artifact_sha256,
                    counters_json, model_call_index, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    stage,
                    step,
                    primary.artifact_type if primary is not None else None,
                    primary.path if primary is not None else None,
                    primary.sha256 if primary is not None else None,
                    counters_json,
                    model_call_index,
                    now,
                ),
            )
            assert cursor.lastrowid is not None
            checkpoint_id = int(cursor.lastrowid)
            for meta in artifact_list:
                self._upsert_artifact(conn, run_id, meta, created_at=now)
            conn.execute("UPDATE runs SET updated_at = ? WHERE run_id = ?", (now, run_id))
        return checkpoint_id

    def latest_checkpoint(
        self,
        run_id: str,
        *,
        stage: str | None = None,
        artifact_type: str | None = None,
    ) -> dict[str, Any] | None:
        with self._lock:
            row = (
                self._connection()
                .execute(
                    """
                    SELECT * FROM checkpoints
                    WHERE run_id = :run_id
                      AND (:stage IS NULL OR stage = :stage)
                      AND (:artifact_type IS NULL OR artifact_type = :artifact_type)
                    ORDER BY id DESC LIMIT 1
                    """,
                    {"run_id": run_id, "stage": stage, "artifact_type": artifact_type},
                )
                .fetchone()
            )
        return dict(row) if row is not None else None

    def list_artifacts(self, run_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = (
                self._connection()
                .execute(
                    "SELECT * FROM artifacts WHERE run_id = ? ORDER BY id ASC",
                    (run_id,),
                )
                .fetchall()
            )
        return [dict(row) for row in rows]

    # -- approvals ----------------------------------------------------------
    def record_approval(
        self,
        run_id: str,
        *,
        decision: str,
        spec_digest: str,
        plan_digest: str,
        dod_digest: str,
        template_manifest_digest: str,
        factory_version: str,
        approver: str,
        decided_at: str,
        note: str = "",
        source_artifact_digest: str | None = None,
    ) -> int:
        created_at = utc_now()
        with self._lock, self._connection() as conn:
            cursor = conn.execute(
                """
                INSERT INTO approvals (
                    run_id, decision, spec_digest, plan_digest, dod_digest,
                    template_manifest_digest, factory_version, approver, decided_at,
                    note, source_artifact_digest, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    decision,
                    spec_digest,
                    plan_digest,
                    dod_digest,
                    template_manifest_digest,
                    factory_version,
                    approver,
                    decided_at,
                    note,
                    source_artifact_digest,
                    created_at,
                ),
            )
            assert cursor.lastrowid is not None
            return int(cursor.lastrowid)

    def list_approvals(self, run_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = (
                self._connection()
                .execute(
                    "SELECT * FROM approvals WHERE run_id = ? ORDER BY id ASC",
                    (run_id,),
                )
                .fetchall()
            )
        return [dict(row) for row in rows]

    def latest_approval(self, run_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = (
                self._connection()
                .execute(
                    "SELECT * FROM approvals WHERE run_id = ? ORDER BY id DESC LIMIT 1",
                    (run_id,),
                )
                .fetchone()
            )
        return dict(row) if row is not None else None

    # -- gate evidence ------------------------------------------------------
    def record_gate_evidence(
        self,
        run_id: str,
        *,
        gate_id: str,
        name: str,
        status: str,
        required: bool,
        started_at: str,
        finished_at: str,
        command: str,
        exit_code: int | None,
        facts: Any,
        artifacts: Any,
    ) -> int:
        created_at = utc_now()
        with self._lock, self._connection() as conn:
            cursor = conn.execute(
                """
                INSERT INTO gate_evidence (
                    run_id, gate_id, name, status, required, started_at, finished_at,
                    command, exit_code, facts_json, artifacts_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    gate_id,
                    name,
                    status,
                    int(required),
                    started_at,
                    finished_at,
                    command,
                    exit_code,
                    canonical_json(facts),
                    canonical_json(artifacts),
                    created_at,
                ),
            )
            assert cursor.lastrowid is not None
            return int(cursor.lastrowid)

    def list_gate_evidence(self, run_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = (
                self._connection()
                .execute(
                    "SELECT * FROM gate_evidence WHERE run_id = ? ORDER BY id ASC",
                    (run_id,),
                )
                .fetchall()
            )
        return [dict(row) for row in rows]

    # -- model calls --------------------------------------------------------
    def start_model_call(
        self,
        run_id: str,
        stage: str,
        scenario: str,
        request_digest: str,
        adapter: str,
        attempt: int = 0,
    ) -> tuple[int, int]:
        """Inserts and commits a pending model-call row before the adapter is called."""
        now = utc_now()
        with self._lock, self._connection() as conn:
            row = conn.execute(
                """
                SELECT COALESCE(MAX(model_call_index), 0) AS max_index
                FROM model_calls WHERE run_id = ? AND stage = ?
                """,
                (run_id, stage),
            ).fetchone()
            next_index = int(row["max_index"]) + 1
            cursor = conn.execute(
                """
                INSERT INTO model_calls (
                    run_id, stage, attempt, model_call_index, scenario,
                    request_digest, adapter, status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?)
                """,
                (
                    run_id,
                    stage,
                    attempt,
                    next_index,
                    scenario,
                    request_digest,
                    adapter,
                    now,
                ),
            )
            assert cursor.lastrowid is not None
            call_id = int(cursor.lastrowid)
        return call_id, next_index

    def next_model_call_index(self, run_id: str, stage: str) -> int:
        """Returns MAX(model_call_index)+1 for run+stage without inserting a row."""
        with self._lock:
            row = (
                self._connection()
                .execute(
                    """
                    SELECT COALESCE(MAX(model_call_index), 0) AS max_index
                    FROM model_calls WHERE run_id = ? AND stage = ?
                    """,
                    (run_id, stage),
                )
                .fetchone()
            )
        return int(row["max_index"]) + 1

    def complete_model_call(
        self,
        call_id: int,
        response_json: Any,
        tokens_in: int,
        tokens_out: int,
        finish_reason: str,
        duration_ms: int,
    ) -> None:
        stored = _json_text(response_json)
        with self._lock, self._connection() as conn:
            cursor = conn.execute(
                """
                UPDATE model_calls
                SET status = 'committed', response_json = ?, tokens_in = ?, tokens_out = ?,
                    finish_reason = ?, error_code = NULL, duration_ms = ?
                WHERE id = ?
                """,
                (stored, tokens_in, tokens_out, finish_reason, duration_ms, call_id),
            )
            if cursor.rowcount == 0:
                raise KeyError(call_id)

    def fail_model_call(self, call_id: int, error_code: str, duration_ms: int) -> None:
        with self._lock, self._connection() as conn:
            cursor = conn.execute(
                """
                UPDATE model_calls
                SET status = 'failed', error_code = ?, duration_ms = ?, response_json = NULL
                WHERE id = ?
                """,
                (error_code, duration_ms, call_id),
            )
            if cursor.rowcount == 0:
                raise KeyError(call_id)

    def get_committed_model_response(
        self,
        run_id: str,
        stage: str,
        model_call_index: int,
        request_digest: str,
    ) -> dict[str, Any] | None:
        with self._lock:
            row = (
                self._connection()
                .execute(
                    """
                SELECT response_json FROM model_calls
                WHERE run_id = ? AND stage = ? AND model_call_index = ?
                  AND request_digest = ? AND status = 'committed'
                """,
                    (run_id, stage, model_call_index, request_digest),
                )
                .fetchone()
            )
        if row is None or row["response_json"] is None:
            return None
        return json.loads(row["response_json"])

    def get_model_call(self, call_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = (
                self._connection()
                .execute("SELECT * FROM model_calls WHERE id = ?", (call_id,))
                .fetchone()
            )
        return dict(row) if row is not None else None

    def get_model_call_by_index(
        self, run_id: str, stage: str, model_call_index: int
    ) -> dict[str, Any] | None:
        with self._lock:
            row = (
                self._connection()
                .execute(
                    """
                    SELECT * FROM model_calls
                    WHERE run_id = ? AND stage = ? AND model_call_index = ?
                    """,
                    (run_id, stage, model_call_index),
                )
                .fetchone()
            )
        return dict(row) if row is not None else None

    def restart_model_call(
        self,
        call_id: int,
        *,
        scenario: str,
        request_digest: str,
        adapter: str,
        attempt: int,
    ) -> None:
        """Resets an interrupted pending/failed model call row for replay."""
        with self._lock, self._connection() as conn:
            cursor = conn.execute(
                """
                UPDATE model_calls
                SET status = 'pending', scenario = ?, request_digest = ?, adapter = ?,
                    attempt = ?, response_json = NULL, tokens_in = NULL, tokens_out = NULL,
                    finish_reason = NULL, error_code = NULL, duration_ms = NULL
                WHERE id = ? AND status != 'committed'
                """,
                (scenario, request_digest, adapter, attempt, call_id),
            )
            if cursor.rowcount == 0:
                raise KeyError(call_id)

    def list_model_calls(self, run_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = (
                self._connection()
                .execute("SELECT * FROM model_calls WHERE run_id = ? ORDER BY id ASC", (run_id,))
                .fetchall()
            )
        return [dict(row) for row in rows]

    # -- tool calls ---------------------------------------------------------
    def start_tool_call(
        self,
        run_id: str,
        stage: str,
        tool_name: str,
        action_key: str,
        idempotency_key: str,
        input_digest: str,
    ) -> int:
        now = utc_now()
        with self._lock, self._connection() as conn:
            cursor = conn.execute(
                """
                INSERT INTO tool_calls (
                    run_id, stage, tool_name, action_key, idempotency_key,
                    status, input_digest, result_json, error_code, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, 'pending', ?, NULL, NULL, ?, ?)
                """,
                (
                    run_id,
                    stage,
                    tool_name,
                    action_key,
                    idempotency_key,
                    input_digest,
                    now,
                    now,
                ),
            )
            assert cursor.lastrowid is not None
            return int(cursor.lastrowid)

    def get_tool_call_by_idempotency_key(
        self, run_id: str, idempotency_key: str
    ) -> dict[str, Any] | None:
        with self._lock:
            row = (
                self._connection()
                .execute(
                    "SELECT * FROM tool_calls WHERE run_id = ? AND idempotency_key = ?",
                    (run_id, idempotency_key),
                )
                .fetchone()
            )
        return dict(row) if row is not None else None

    def list_tool_calls(self, run_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = (
                self._connection()
                .execute(
                    "SELECT * FROM tool_calls WHERE run_id = ? ORDER BY id ASC",
                    (run_id,),
                )
                .fetchall()
            )
        return [dict(row) for row in rows]

    def complete_tool_call(self, tool_call_id: int, result_json: Any) -> None:
        stored = _json_text(result_json)
        with self._lock, self._connection() as conn:
            cursor = conn.execute(
                """
                UPDATE tool_calls
                SET status = 'committed', result_json = ?, error_code = NULL, updated_at = ?
                WHERE id = ?
                """,
                (stored, utc_now(), tool_call_id),
            )
            if cursor.rowcount == 0:
                raise KeyError(tool_call_id)

    def fail_tool_call(self, tool_call_id: int, error_code: str, result_json: Any = None) -> None:
        stored = _json_text(result_json) if result_json is not None else None
        with self._lock, self._connection() as conn:
            cursor = conn.execute(
                """
                UPDATE tool_calls
                SET status = 'failed', error_code = ?, result_json = ?, updated_at = ?
                WHERE id = ?
                """,
                (error_code, stored, utc_now(), tool_call_id),
            )
            if cursor.rowcount == 0:
                raise KeyError(tool_call_id)

    # -- trace --------------------------------------------------------------
    def append_trace_event(self, run_id: str, event: dict[str, Any]) -> int:
        event_name = event.get("event")
        if not isinstance(event_name, str) or not event_name:
            raise ValueError("trace event requires a non-empty 'event' name")
        values = {
            "ts": event.get("ts") or utc_now(),
            "stage": event.get("stage"),
            "attempt": event.get("attempt"),
            "event": event_name,
            "status": event.get("status"),
            "duration_ms": event.get("duration_ms"),
            "tokens_in": event.get("tokens_in"),
            "tokens_out": event.get("tokens_out"),
            "tool": event.get("tool"),
            "idempotency_key": event.get("idempotency_key"),
            "error_code": event.get("error_code"),
            "payload_digest": event.get("payload_digest"),
        }
        with self._lock, self._connection() as conn:
            cursor = conn.execute(
                """
                INSERT INTO trace_events (
                    run_id, ts, stage, attempt, event, status, duration_ms,
                    tokens_in, tokens_out, tool, idempotency_key, error_code,
                    payload_digest
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    values["ts"],
                    values["stage"],
                    values["attempt"],
                    values["event"],
                    values["status"],
                    values["duration_ms"],
                    values["tokens_in"],
                    values["tokens_out"],
                    values["tool"],
                    values["idempotency_key"],
                    values["error_code"],
                    values["payload_digest"],
                ),
            )
            assert cursor.lastrowid is not None
            return int(cursor.lastrowid)

    def list_trace_events(self, run_id: str) -> list[dict[str, Any]]:
        columns = ", ".join(_TRACE_FIELDS)
        with self._lock:
            rows = (
                self._connection()
                .execute(
                    f"SELECT {columns} FROM trace_events WHERE run_id = ? ORDER BY id ASC",
                    (run_id,),
                )
                .fetchall()
            )
        return [{field: row[field] for field in _TRACE_FIELDS} for row in rows]

    # -- maintenance --------------------------------------------------------
    def list_tables(self) -> list[str]:
        with self._lock:
            rows = (
                self._connection()
                .execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table' "
                    "AND name NOT LIKE 'sqlite_%' ORDER BY name"
                )
                .fetchall()
            )
        return [str(row["name"]) for row in rows]

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    def __enter__(self) -> RunStore:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


def _json_text(value: Any) -> str:
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            return canonical_json(value)
        return canonical_json(parsed)
    return canonical_json(value)
