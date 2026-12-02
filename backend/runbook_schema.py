"""Idempotently prepare the pgvector runbook table and demo fixtures.

The Docker entrypoint applies ``db/init.sql`` only when its data directory is
empty. Applying it during backend startup also supports existing volumes and
managed Postgres instances, where operators have already enabled pgvector.
"""

from __future__ import annotations

import os
from pathlib import Path

import psycopg

SCHEMA_FILE = Path(__file__).resolve().parent / "db" / "init.sql"


def auto_setup_enabled() -> bool:
    return os.getenv("RUNBOOK_SCHEMA_AUTO_SETUP", "true").strip().lower() not in {"0", "false", "no"}


def ensure_runbook_schema(database_url: str) -> None:
    """Apply the idempotent schema and seed SQL using psycopg's simple protocol."""
    sql = SCHEMA_FILE.read_text(encoding="utf-8")
    with psycopg.connect(database_url) as connection:
        # The file contains multiple DDL/INSERT statements and no parameters;
        # psycopg's simple protocol executes these together in one transaction.
        connection.execute(sql, prepare=False)
