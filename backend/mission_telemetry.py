"""Postgres persistence for per-invocation mission telemetry."""

from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

import psycopg

logger = logging.getLogger(__name__)

CREATE_TABLE = """
CREATE TABLE IF NOT EXISTS mission_telemetry (
    run_id UUID PRIMARY KEY,
    thread_id TEXT NOT NULL,
    mission_id TEXT,
    started_at TIMESTAMPTZ NOT NULL,
    finished_at TIMESTAMPTZ NOT NULL,
    retrieval_ms BIGINT NOT NULL DEFAULT 0,
    llm_ms BIGINT NOT NULL DEFAULT 0,
    elapsed_ms BIGINT NOT NULL DEFAULT 0,
    prompt_tokens BIGINT NOT NULL DEFAULT 0,
    completion_tokens BIGINT NOT NULL DEFAULT 0,
    token_counts_estimated BOOLEAN NOT NULL DEFAULT FALSE,
    message_count INTEGER,
    est_cost_usd NUMERIC(14, 8),
    model_used TEXT,
    fallback_triggered BOOLEAN NOT NULL DEFAULT FALSE
)
"""

CREATE_INDEX = "CREATE INDEX IF NOT EXISTS mission_telemetry_thread_finished_idx ON mission_telemetry (thread_id, finished_at DESC)"

INSERT = """
INSERT INTO mission_telemetry (
    run_id, thread_id, mission_id, started_at, finished_at, retrieval_ms, llm_ms, elapsed_ms,
    prompt_tokens, completion_tokens, token_counts_estimated, message_count, est_cost_usd, model_used, fallback_triggered
) VALUES (
    %(run_id)s, %(thread_id)s, %(mission_id)s, %(started_at)s, %(finished_at)s,
    %(retrieval_ms)s, %(llm_ms)s, %(elapsed_ms)s, %(prompt_tokens)s, %(completion_tokens)s,
    %(token_counts_estimated)s, %(message_count)s, %(est_cost_usd)s, %(model_used)s, %(fallback_triggered)s
)
ON CONFLICT (run_id) DO UPDATE SET
    finished_at = EXCLUDED.finished_at,
    retrieval_ms = EXCLUDED.retrieval_ms,
    llm_ms = EXCLUDED.llm_ms,
    elapsed_ms = EXCLUDED.elapsed_ms,
    prompt_tokens = EXCLUDED.prompt_tokens,
    completion_tokens = EXCLUDED.completion_tokens,
    token_counts_estimated = EXCLUDED.token_counts_estimated,
    message_count = EXCLUDED.message_count,
    est_cost_usd = EXCLUDED.est_cost_usd,
    model_used = EXCLUDED.model_used,
    fallback_triggered = EXCLUDED.fallback_triggered
"""

SELECT = """
SELECT run_id::text AS run_id, thread_id, mission_id, started_at, finished_at,
       retrieval_ms, llm_ms, elapsed_ms, prompt_tokens, completion_tokens, token_counts_estimated, message_count, est_cost_usd,
       model_used, fallback_triggered
FROM mission_telemetry WHERE thread_id = %s ORDER BY finished_at
"""


def ensure_telemetry_schema(database_url: str) -> None:
    """Create the small telemetry table without requiring pgvector/runbook setup."""
    with psycopg.connect(database_url) as connection:
        connection.execute(CREATE_TABLE)
        connection.execute("ALTER TABLE mission_telemetry ADD COLUMN IF NOT EXISTS elapsed_ms BIGINT NOT NULL DEFAULT 0")
        connection.execute("ALTER TABLE mission_telemetry ADD COLUMN IF NOT EXISTS token_counts_estimated BOOLEAN NOT NULL DEFAULT FALSE")
        connection.execute("ALTER TABLE mission_telemetry ADD COLUMN IF NOT EXISTS message_count INTEGER")
        connection.execute(CREATE_INDEX)


def save_run(database_url: str | None, row: dict[str, Any]) -> bool:
    """Persist one completed graph invocation. Return False if storage is absent/unavailable."""
    if not database_url:
        return False
    try:
        columns = ("run_id", "thread_id", "mission_id", "started_at", "finished_at", "retrieval_ms", "llm_ms",
                   "elapsed_ms", "prompt_tokens", "completion_tokens", "token_counts_estimated", "message_count",
                   "est_cost_usd", "model_used", "fallback_triggered")
        params = {key: row.get(key) for key in columns}
        params["run_id"] = UUID(str(params["run_id"]))
        with psycopg.connect(database_url) as connection:
            connection.execute(INSERT, params)
        return True
    except psycopg.Error as exc:
        logger.warning("Could not save mission telemetry (%s)", type(exc).__name__)
        return False


def runs_for_thread(database_url: str | None, thread_id: str) -> list[dict[str, Any]]:
    if not database_url:
        return []
    try:
        with psycopg.connect(database_url) as connection:
            rows = connection.execute(SELECT, (thread_id,)).fetchall()
        names = ("run_id", "thread_id", "mission_id", "started_at", "finished_at", "retrieval_ms", "llm_ms",
                 "elapsed_ms", "prompt_tokens", "completion_tokens", "token_counts_estimated", "message_count",
                 "est_cost_usd", "model_used", "fallback_triggered")
        result = []
        for raw in rows:
            row = dict(raw) if isinstance(raw, dict) else dict(zip(names, raw, strict=True))
            row["est_cost_usd"] = float(row["est_cost_usd"]) if row["est_cost_usd"] is not None else None
            row["started_at"] = row["started_at"].isoformat() if row.get("started_at") else None
            row["finished_at"] = row["finished_at"].isoformat() if row.get("finished_at") else None
            result.append(row)
        return result
    except psycopg.Error as exc:
        logger.warning("Could not load mission telemetry (%s)", type(exc).__name__)
        return []
