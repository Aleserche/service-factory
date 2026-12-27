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

SCHEMA_VERSION = 2
V1_TABLES: tuple[str, ...] = (
    "runs",
    "checkpoints",
    "model_calls",
    "tool_calls",
    "artifacts",
    "approvals",
    "gate_evidence",
    "trace_events",
)
ECONOMICS_TABLES: tuple[str, ...] = (
    "model_api_requests",
    "model_contexts",
    "context_units",
    "context_compaction_events",
    "operation_spans",
    "counter_events",
    "run_migration_state",
    "legacy_model_calls",
)
TABLES: tuple[str, ...] = (*V1_TABLES, *ECONOMICS_TABLES)


def _unrecoverable_resume_count(
    rows: Iterable[Any], covered_logical_ids: set[int] | None = None
) -> int:
    covered = covered_logical_ids or set()
    seen_logical_calls: set[int] = set()
    unrecoverable = 0
    for ledger in rows:
        logical = ledger["logical_call_id"]
        logical_id = int(logical) if logical is not None else None
        if (
            ledger["reason"] == "resume_recovery"
            and logical_id is not None
            and logical_id not in seen_logical_calls
            and logical_id not in covered
        ):
            unrecoverable += 1
        if logical_id is not None:
            seen_logical_calls.add(logical_id)
    return unrecoverable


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

_ECONOMICS_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS model_api_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    logical_call_id INTEGER REFERENCES model_calls(id) ON DELETE SET NULL,
    stage TEXT NOT NULL,
    model_call_index INTEGER,
    attempt INTEGER,
    scenario TEXT,
    request_digest TEXT,
    provider TEXT NOT NULL,
    adapter TEXT NOT NULL,
    model_id TEXT NOT NULL,
    reason TEXT NOT NULL,
    fallback_index INTEGER NOT NULL DEFAULT 0,
    repair_cycle INTEGER,
    status TEXT NOT NULL,
    outcome TEXT,
    error_code TEXT,
    finish_reason TEXT,
    billing_status TEXT NOT NULL DEFAULT 'unknown',
    started_at TEXT NOT NULL,
    finished_at TEXT,
    duration_ms INTEGER,
    input_tokens INTEGER,
    output_tokens INTEGER,
    cached_input_tokens INTEGER,
    cache_write_tokens INTEGER,
    reasoning_tokens INTEGER,
    total_tokens INTEGER,
    total_tokens_source TEXT NOT NULL DEFAULT 'unavailable',
    provider_reported_cost REAL,
    provider_cost_currency TEXT,
    usage_source TEXT NOT NULL DEFAULT 'unavailable',
    usage_semantics TEXT NOT NULL DEFAULT 'unknown',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_model_api_requests_run
    ON model_api_requests (run_id, id);
CREATE INDEX IF NOT EXISTS idx_model_api_requests_logical
    ON model_api_requests (logical_call_id);

CREATE TABLE IF NOT EXISTS model_contexts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    logical_call_id INTEGER NOT NULL UNIQUE REFERENCES model_calls(id) ON DELETE CASCADE,
    stage TEXT NOT NULL,
    model_call_index INTEGER NOT NULL,
    estimated_request_tokens INTEGER NOT NULL,
    system_instruction_tokens INTEGER NOT NULL,
    tool_definition_tokens INTEGER NOT NULL,
    conversation_history_tokens INTEGER NOT NULL,
    tool_result_tokens INTEGER NOT NULL,
    selected_context_tokens INTEGER NOT NULL,
    introduced_tokens INTEGER NOT NULL,
    repeated_tokens INTEGER NOT NULL,
    estimator TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS context_units (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    unit_digest TEXT NOT NULL,
    kind TEXT NOT NULL,
    token_estimate INTEGER NOT NULL,
    first_stage TEXT NOT NULL,
    first_logical_call_id INTEGER,
    created_at TEXT NOT NULL,
    UNIQUE(run_id, unit_digest)
);

CREATE TABLE IF NOT EXISTS context_compaction_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    stage TEXT NOT NULL,
    model_call_index INTEGER NOT NULL,
    before_tokens INTEGER NOT NULL,
    after_tokens INTEGER NOT NULL,
    saved_tokens INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(run_id, stage, model_call_index)
);

CREATE TABLE IF NOT EXISTS operation_spans (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    stage TEXT NOT NULL,
    operation TEXT NOT NULL,
    name TEXT NOT NULL,
    parallel_group TEXT,
    status TEXT,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    duration_ms INTEGER,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_operation_spans_run
    ON operation_spans (run_id, stage);

CREATE TABLE IF NOT EXISTS counter_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    kind TEXT NOT NULL,
    stage TEXT,
    model_call_index INTEGER,
    event_key TEXT,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_counter_events_run
    ON counter_events (run_id, kind);

CREATE TABLE IF NOT EXISTS run_migration_state (
    run_id TEXT PRIMARY KEY REFERENCES runs(run_id) ON DELETE CASCADE,
    legacy_model_call_max_id INTEGER NOT NULL,
    unrecoverable_legacy_attempts INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS legacy_model_calls (
    id INTEGER PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    stage TEXT NOT NULL,
    attempt INTEGER NOT NULL,
    model_call_index INTEGER NOT NULL,
    scenario TEXT NOT NULL,
    request_digest TEXT NOT NULL,
    adapter TEXT NOT NULL,
    status TEXT NOT NULL,
    tokens_in INTEGER,
    tokens_out INTEGER,
    finish_reason TEXT,
    error_code TEXT,
    duration_ms INTEGER,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_legacy_model_calls_run
    ON legacy_model_calls (run_id, id);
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
                conn.executescript(_ECONOMICS_SCHEMA_SQL)
                conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
                conn.commit()
            elif version == 1:
                conn.executescript(_ECONOMICS_SCHEMA_SQL)
                conn.execute(
                    """
                    INSERT OR IGNORE INTO run_migration_state (
                        run_id, legacy_model_call_max_id, created_at
                    )
                    SELECT r.run_id,
                           COALESCE(
                               (SELECT MAX(mc.id) FROM model_calls mc WHERE mc.run_id = r.run_id),
                               0
                           ),
                           ?
                    FROM runs r
                    """,
                    (utc_now(),),
                )
                conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
                conn.commit()
            elif version == SCHEMA_VERSION:
                # Keep additive v2 tables present for databases created during the v2
                # development revision before all ledger tables were finalized.
                conn.executescript(_ECONOMICS_SCHEMA_SQL)
                conn.commit()
            migration_columns = {
                row[1] for row in conn.execute("PRAGMA table_info(run_migration_state)").fetchall()
            }
            added_unrecoverable_column = "unrecoverable_legacy_attempts" not in migration_columns
            if added_unrecoverable_column:
                conn.execute(
                    "ALTER TABLE run_migration_state ADD COLUMN "
                    "unrecoverable_legacy_attempts INTEGER NOT NULL DEFAULT 0"
                )
            # Backfill durable legacy boundaries for runs created before migration
            # state existed. Pre-upgrade logical rows predate linked v2 ledger rows;
            # unlinked rows after the first linked v2 call are replay artifacts and
            # must not become legacy proxies.
            now = utc_now()
            missing_runs = conn.execute(
                """
                SELECT r.run_id
                FROM runs r
                LEFT JOIN run_migration_state rms ON rms.run_id = r.run_id
                WHERE rms.run_id IS NULL
                ORDER BY r.run_id
                """
            ).fetchall()
            for missing in missing_runs:
                target_run = str(missing["run_id"])
                call_ids = [
                    int(item["id"])
                    for item in conn.execute(
                        "SELECT id FROM model_calls WHERE run_id = ? ORDER BY id", (target_run,)
                    ).fetchall()
                ]
                ledger_rows = conn.execute(
                    """
                    SELECT logical_call_id, reason FROM model_api_requests
                    WHERE run_id = ? ORDER BY id
                    """,
                    (target_run,),
                ).fetchall()
                linked = {
                    int(item["logical_call_id"])
                    for item in ledger_rows
                    if item["logical_call_id"] is not None
                }
                covered_logical_ids = {
                    int(item["id"])
                    for item in conn.execute(
                        "SELECT id FROM legacy_model_calls WHERE run_id = ?",
                        (target_run,),
                    ).fetchall()
                }
                unrecoverable = _unrecoverable_resume_count(ledger_rows, covered_logical_ids)
                if not call_ids:
                    boundary = 0
                elif not ledger_rows:
                    boundary = max(call_ids)
                elif linked:
                    first_linked = min(linked)
                    boundary = max(
                        (
                            call_id
                            for call_id in call_ids
                            if call_id not in linked and call_id < first_linked
                        ),
                        default=0,
                    )
                else:
                    boundary = 0
                conn.execute(
                    "INSERT OR IGNORE INTO run_migration_state ("
                    "run_id, legacy_model_call_max_id, unrecoverable_legacy_attempts, created_at"
                    ") VALUES (?, ?, ?, ?)",
                    (target_run, boundary, unrecoverable, now),
                )
            if added_unrecoverable_column:
                existing_runs = conn.execute(
                    """
                    SELECT r.run_id
                    FROM runs r
                    JOIN run_migration_state rms ON rms.run_id = r.run_id
                    ORDER BY r.run_id
                    """
                ).fetchall()
                for existing in existing_runs:
                    target_run = str(existing["run_id"])
                    ledger_rows = conn.execute(
                        """
                        SELECT logical_call_id, reason FROM model_api_requests
                        WHERE run_id = ? ORDER BY id
                        """,
                        (target_run,),
                    ).fetchall()
                    covered_logical_ids = {
                        int(item["id"])
                        for item in conn.execute(
                            "SELECT id FROM legacy_model_calls WHERE run_id = ?",
                            (target_run,),
                        ).fetchall()
                    }
                    unrecoverable = _unrecoverable_resume_count(ledger_rows, covered_logical_ids)
                    if unrecoverable:
                        conn.execute(
                            """
                            UPDATE run_migration_state
                            SET unrecoverable_legacy_attempts = ?
                            WHERE run_id = ?
                            """,
                            (unrecoverable, target_run),
                        )
            columns = {
                row[1] for row in conn.execute("PRAGMA table_info(counter_events)").fetchall()
            }
            if "event_key" not in columns:
                conn.execute("ALTER TABLE counter_events ADD COLUMN event_key TEXT")
            legacy_events = conn.execute(
                """
                SELECT id, run_id, stage, model_call_index
                FROM counter_events
                WHERE kind = 'schema_retry' AND event_key IS NULL
                  AND stage IS NOT NULL AND model_call_index IS NOT NULL
                ORDER BY id
                """
            ).fetchall()
            seen_event_keys: set[tuple[str, str]] = set()
            for event in legacy_events:
                event_key = f"{event['stage']}:{event['model_call_index']}:schema_retry"
                identity = (str(event["run_id"]), event_key)
                exists = (
                    identity in seen_event_keys
                    or conn.execute(
                        """
                        SELECT 1 FROM counter_events
                        WHERE run_id = ? AND kind = 'schema_retry' AND event_key = ?
                        """,
                        (event["run_id"], event_key),
                    ).fetchone()
                    is not None
                )
                if exists:
                    conn.execute("DELETE FROM counter_events WHERE id = ?", (event["id"],))
                else:
                    conn.execute(
                        "UPDATE counter_events SET event_key = ? WHERE id = ?",
                        (event_key, event["id"]),
                    )
                    seen_event_keys.add(identity)
            conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_counter_events_dedupe "
                "ON counter_events (run_id, kind, event_key)"
            )
            if version >= 1:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO legacy_model_calls (
                        id, run_id, stage, attempt, model_call_index, scenario,
                        request_digest, adapter, status, tokens_in, tokens_out,
                        finish_reason, error_code, duration_ms, created_at
                    )
                    SELECT mc.id, mc.run_id, mc.stage, mc.attempt, mc.model_call_index,
                           mc.scenario, mc.request_digest, mc.adapter, mc.status,
                           mc.tokens_in, mc.tokens_out, mc.finish_reason, mc.error_code,
                           mc.duration_ms, mc.created_at
                    FROM model_calls mc
                    JOIN run_migration_state rms ON rms.run_id = mc.run_id
                    WHERE mc.id <= rms.legacy_model_call_max_id
                    """
                )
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
            conn.execute(
                """
                INSERT INTO run_migration_state (run_id, legacy_model_call_max_id, created_at)
                VALUES (?, 0, ?)
                """,
                (run_id, now),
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

    # -- economic ledger ----------------------------------------------------
    def start_model_api_request(
        self,
        run_id: str,
        *,
        logical_call_id: int | None,
        stage: str,
        model_call_index: int | None,
        attempt: int | None,
        scenario: str | None,
        request_digest: str | None,
        provider: str,
        adapter: str,
        model_id: str,
        reason: str,
        fallback_index: int = 0,
        repair_cycle: int | None = None,
    ) -> int:
        """Inserts and commits a pending physical provider request before sending it."""
        now = utc_now()
        with self._lock, self._connection() as conn:
            cursor = conn.execute(
                """
                INSERT INTO model_api_requests (
                    run_id, logical_call_id, stage, model_call_index, attempt, scenario,
                    request_digest, provider, adapter, model_id, reason, fallback_index,
                    repair_cycle, status, billing_status, started_at, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', 'unknown', ?, ?)
                """,
                (
                    run_id,
                    logical_call_id,
                    stage,
                    model_call_index,
                    attempt,
                    scenario,
                    request_digest,
                    provider,
                    adapter,
                    model_id,
                    reason,
                    int(fallback_index),
                    repair_cycle,
                    now,
                    now,
                ),
            )
            assert cursor.lastrowid is not None
            return int(cursor.lastrowid)

    def complete_model_api_request(
        self,
        request_id: int,
        *,
        outcome: str,
        duration_ms: int | None,
        billing_status: str,
        request_status: str = "completed",
        input_tokens: int | None = None,
        output_tokens: int | None = None,
        cached_input_tokens: int | None = None,
        cache_write_tokens: int | None = None,
        reasoning_tokens: int | None = None,
        total_tokens: int | None = None,
        total_tokens_source: str = "unavailable",
        provider_reported_cost: float | None = None,
        provider_cost_currency: str | None = None,
        usage_source: str = "unavailable",
        usage_semantics: str = "unknown",
        finish_reason: str | None = None,
        error_code: str | None = None,
    ) -> None:
        now = utc_now()
        with self._lock, self._connection() as conn:
            cursor = conn.execute(
                """
                UPDATE model_api_requests
                SET status = ?, outcome = ?, error_code = ?, finish_reason = ?,
                    billing_status = ?, finished_at = ?, duration_ms = ?,
                    input_tokens = ?, output_tokens = ?, cached_input_tokens = ?,
                    cache_write_tokens = ?, reasoning_tokens = ?, total_tokens = ?,
                    total_tokens_source = ?, provider_reported_cost = ?,
                    provider_cost_currency = ?, usage_source = ?, usage_semantics = ?
                WHERE id = ?
                """,
                (
                    request_status,
                    outcome,
                    error_code,
                    finish_reason,
                    billing_status,
                    now,
                    duration_ms,
                    input_tokens,
                    output_tokens,
                    cached_input_tokens,
                    cache_write_tokens,
                    reasoning_tokens,
                    total_tokens,
                    total_tokens_source,
                    provider_reported_cost,
                    provider_cost_currency,
                    usage_source,
                    usage_semantics,
                    request_id,
                ),
            )
            if cursor.rowcount == 0:
                raise KeyError(request_id)

    def fail_model_api_request(
        self,
        request_id: int,
        *,
        outcome: str,
        error_code: str,
        duration_ms: int | None,
        billing_status: str = "unknown",
    ) -> None:
        now = utc_now()
        with self._lock, self._connection() as conn:
            cursor = conn.execute(
                """
                UPDATE model_api_requests
                SET status = 'failed', outcome = ?, error_code = ?, billing_status = ?,
                    finished_at = ?, duration_ms = ?
                WHERE id = ?
                """,
                (outcome, error_code, billing_status, now, duration_ms, request_id),
            )
            if cursor.rowcount == 0:
                raise KeyError(request_id)

    def interrupt_pending_model_api_requests(self, run_id: str) -> int:
        """Marks abandoned pending requests as interrupted with unknown billing."""
        now = utc_now()
        with self._lock, self._connection() as conn:
            cursor = conn.execute(
                """
                UPDATE model_api_requests
                SET status = 'interrupted', outcome = 'interrupted',
                    error_code = 'interrupted_unknown', billing_status = 'unknown',
                    finished_at = ?
                WHERE run_id = ? AND status = 'pending'
                """,
                (now, run_id),
            )
            return int(cursor.rowcount)

    def get_model_api_request(self, request_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = (
                self._connection()
                .execute("SELECT * FROM model_api_requests WHERE id = ?", (request_id,))
                .fetchone()
            )
        return dict(row) if row is not None else None

    def list_model_api_requests(self, run_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = (
                self._connection()
                .execute(
                    "SELECT * FROM model_api_requests WHERE run_id = ? ORDER BY id ASC",
                    (run_id,),
                )
                .fetchall()
            )
        return [dict(row) for row in rows]

    def record_model_context(
        self,
        run_id: str,
        *,
        logical_call_id: int,
        stage: str,
        model_call_index: int,
        estimated_request_tokens: int,
        component_counts: dict[str, int],
        units: list[tuple[str, str, int]],
        estimator: str,
    ) -> dict[str, Any]:
        """Records request context and unique content units once per logical call."""
        with self._lock, self._connection() as conn:
            existing = conn.execute(
                "SELECT * FROM model_contexts WHERE logical_call_id = ?",
                (logical_call_id,),
            ).fetchone()
            if existing is not None:
                return dict(existing)
            call = conn.execute(
                "SELECT id FROM model_calls WHERE id = ? AND run_id = ?",
                (logical_call_id, run_id),
            ).fetchone()
            if call is None:
                raise KeyError(logical_call_id)
            now = utc_now()
            introduced = 0
            for digest, kind, tokens in units:
                cursor = conn.execute(
                    """
                    INSERT OR IGNORE INTO context_units (
                        run_id, unit_digest, kind, token_estimate, first_stage,
                        first_logical_call_id, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (run_id, digest, kind, int(tokens), stage, logical_call_id, now),
                )
                if cursor.rowcount > 0:
                    introduced += int(tokens)
            estimated = max(0, int(estimated_request_tokens))
            repeated = max(0, estimated - introduced)
            cursor = conn.execute(
                """
                INSERT INTO model_contexts (
                    run_id, logical_call_id, stage, model_call_index,
                    estimated_request_tokens, system_instruction_tokens,
                    tool_definition_tokens, conversation_history_tokens,
                    tool_result_tokens, selected_context_tokens,
                    introduced_tokens, repeated_tokens, estimator, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    logical_call_id,
                    stage,
                    model_call_index,
                    estimated,
                    int(component_counts.get("system_instructions", 0)),
                    int(component_counts.get("tool_definitions", 0)),
                    int(component_counts.get("conversation_history", 0)),
                    int(component_counts.get("tool_results", 0)),
                    int(component_counts.get("selected_context", 0)),
                    introduced,
                    repeated,
                    estimator,
                    now,
                ),
            )
            row = conn.execute(
                "SELECT * FROM model_contexts WHERE id = ?", (cursor.lastrowid,)
            ).fetchone()
            assert row is not None
            return dict(row)

    def list_model_contexts(self, run_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = (
                self._connection()
                .execute(
                    "SELECT * FROM model_contexts WHERE run_id = ? ORDER BY id ASC",
                    (run_id,),
                )
                .fetchall()
            )
        return [dict(row) for row in rows]

    def list_context_units(self, run_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = (
                self._connection()
                .execute(
                    "SELECT * FROM context_units WHERE run_id = ? ORDER BY id ASC",
                    (run_id,),
                )
                .fetchall()
            )
        return [dict(row) for row in rows]

    def record_context_compaction_event(
        self,
        run_id: str,
        *,
        stage: str,
        model_call_index: int,
        before_tokens: int,
        after_tokens: int,
    ) -> int:
        before = max(0, int(before_tokens))
        after = max(0, int(after_tokens))
        saved = max(0, before - after)
        with self._lock, self._connection() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO context_compaction_events (
                    run_id, stage, model_call_index, before_tokens, after_tokens,
                    saved_tokens, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (run_id, stage, model_call_index, before, after, saved, utc_now()),
            )
            row = conn.execute(
                """
                SELECT id FROM context_compaction_events
                WHERE run_id = ? AND stage = ? AND model_call_index = ?
                """,
                (run_id, stage, model_call_index),
            ).fetchone()
            assert row is not None
            return int(row["id"])

    def list_context_compaction_events(self, run_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = (
                self._connection()
                .execute(
                    "SELECT * FROM context_compaction_events WHERE run_id = ? ORDER BY id ASC",
                    (run_id,),
                )
                .fetchall()
            )
        return [dict(row) for row in rows]

    def start_operation_span(
        self,
        run_id: str,
        *,
        stage: str,
        operation: str,
        name: str,
        parallel_group: str | None = None,
        started_at: str | None = None,
    ) -> int:
        now = started_at or utc_now()
        with self._lock, self._connection() as conn:
            cursor = conn.execute(
                """
                INSERT INTO operation_spans (
                    run_id, stage, operation, name, parallel_group, status,
                    started_at, created_at
                ) VALUES (?, ?, ?, ?, ?, 'running', ?, ?)
                """,
                (run_id, stage, operation, name, parallel_group, now, utc_now()),
            )
            assert cursor.lastrowid is not None
            return int(cursor.lastrowid)

    def finish_operation_span(
        self,
        span_id: int,
        *,
        status: str = "ok",
        duration_ms: int | None = None,
        finished_at: str | None = None,
    ) -> None:
        now = finished_at or utc_now()
        with self._lock, self._connection() as conn:
            cursor = conn.execute(
                """
                UPDATE operation_spans
                SET status = ?, finished_at = ?, duration_ms = ?
                WHERE id = ?
                """,
                (status, now, duration_ms, span_id),
            )
            if cursor.rowcount == 0:
                raise KeyError(span_id)

    def set_operation_span_parallel_group(self, span_id: int, parallel_group: str) -> None:
        with self._lock, self._connection() as conn:
            cursor = conn.execute(
                "UPDATE operation_spans SET parallel_group = ? WHERE id = ?",
                (parallel_group, span_id),
            )
            if cursor.rowcount == 0:
                raise KeyError(span_id)

    def list_operation_spans(self, run_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = (
                self._connection()
                .execute(
                    "SELECT * FROM operation_spans WHERE run_id = ? ORDER BY id ASC",
                    (run_id,),
                )
                .fetchall()
            )
        return [dict(row) for row in rows]

    def record_counter_event(
        self,
        run_id: str,
        kind: str,
        *,
        stage: str | None = None,
        model_call_index: int | None = None,
        event_key: str | None = None,
    ) -> int:
        with self._lock, self._connection() as conn:
            if event_key is not None:
                cursor = conn.execute(
                    """
                    INSERT OR IGNORE INTO counter_events (
                        run_id, kind, stage, model_call_index, event_key, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (run_id, kind, stage, model_call_index, event_key, utc_now()),
                )
                if cursor.rowcount == 0:
                    existing = conn.execute(
                        """
                        SELECT id FROM counter_events
                        WHERE run_id = ? AND kind = ? AND event_key = ?
                        """,
                        (run_id, kind, event_key),
                    ).fetchone()
                    if existing is not None:
                        return int(existing["id"])
                assert cursor.lastrowid is not None
                return int(cursor.lastrowid)
            cursor = conn.execute(
                """
                INSERT INTO counter_events (run_id, kind, stage, model_call_index, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (run_id, kind, stage, model_call_index, utc_now()),
            )
            assert cursor.lastrowid is not None
            return int(cursor.lastrowid)

    def legacy_model_call_boundary(self, run_id: str) -> int | None:
        with self._lock:
            row = (
                self._connection()
                .execute(
                    "SELECT legacy_model_call_max_id FROM run_migration_state WHERE run_id = ?",
                    (run_id,),
                )
                .fetchone()
            )
        return int(row["legacy_model_call_max_id"]) if row is not None else None

    def legacy_unrecoverable_attempts(self, run_id: str) -> int:
        with self._lock:
            row = (
                self._connection()
                .execute(
                    """
                    SELECT unrecoverable_legacy_attempts
                    FROM run_migration_state WHERE run_id = ?
                    """,
                    (run_id,),
                )
                .fetchone()
            )
        return int(row["unrecoverable_legacy_attempts"]) if row is not None else 0

    def list_legacy_model_calls(self, run_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = (
                self._connection()
                .execute(
                    "SELECT * FROM legacy_model_calls WHERE run_id = ? ORDER BY id ASC",
                    (run_id,),
                )
                .fetchall()
            )
        return [dict(row) for row in rows]

    def counter_event_counts(self, run_id: str) -> dict[str, int]:
        with self._lock:
            rows = (
                self._connection()
                .execute(
                    "SELECT kind, COUNT(*) AS count FROM counter_events "
                    "WHERE run_id = ? GROUP BY kind ORDER BY kind",
                    (run_id,),
                )
                .fetchall()
            )
        return {str(row["kind"]): int(row["count"]) for row in rows}

    def seed_counter_events(
        self,
        run_id: str,
        kind: str,
        target_count: int,
        *,
        stage: str = "legacy",
    ) -> int:
        """Backfills missing historical counter increments without double counting."""
        target = max(0, int(target_count))
        with self._lock, self._connection() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS count FROM counter_events WHERE run_id = ? AND kind = ?",
                (run_id, kind),
            ).fetchone()
            existing = int(row["count"]) if row is not None else 0
            missing = max(0, target - existing)
            now = utc_now()
            for index in range(missing):
                conn.execute(
                    """
                    INSERT OR IGNORE INTO counter_events (
                        run_id, kind, stage, model_call_index, event_key, created_at
                    ) VALUES (?, ?, ?, NULL, ?, ?)
                    """,
                    (run_id, kind, stage, f"seed:{existing + index + 1}", now),
                )
            return missing

    def max_checkpoint_counter(self, run_id: str, key: str) -> int:
        maximum = 0
        with self._lock:
            rows = (
                self._connection()
                .execute(
                    "SELECT counters_json FROM checkpoints WHERE run_id = ? ORDER BY id",
                    (run_id,),
                )
                .fetchall()
            )
        for row in rows:
            raw = row["counters_json"]
            if not isinstance(raw, str):
                continue
            try:
                parsed = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if not isinstance(parsed, dict):
                continue
            value = parsed.get(key)
            if isinstance(value, int) and not isinstance(value, bool):
                maximum = max(maximum, value)
        return maximum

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
