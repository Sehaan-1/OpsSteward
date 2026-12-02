import hashlib
import hmac
from unittest.mock import patch

import pytest

from main import UserRoleMiddleware
from langchain_core.messages import HumanMessage, ToolMessage

from runbook_schema import ensure_runbook_schema
from steward.agent import pending_from
from steward.tools import ALL_TOOLS, READ_TOOLS, runbook_database_context, search_runbooks, user_role_context


@pytest.mark.asyncio
async def test_user_role_is_only_bound_after_server_verification(monkeypatch):
    monkeypatch.setenv("RBAC_ALLOWED_ROLES", "admin,viewer")
    monkeypatch.setenv("RBAC_DEFAULT_ROLE", "viewer")
    monkeypatch.delenv("RBAC_ROLE_SECRET", raising=False)
    monkeypatch.delenv("RBAC_ALLOW_ROLE_SWITCHER", raising=False)
    observed = []

    async def app(scope, receive, send):
        observed.append(user_role_context.get())

    middleware = UserRoleMiddleware(app)
    scope = {"type": "http", "headers": [(b"x-user-role", b"admin")]}
    await middleware(scope, None, None)
    assert observed[-1] == "admin"  # bare-metal local default matches Compose demo mode

    monkeypatch.setenv("RBAC_ALLOW_ROLE_SWITCHER", "false")
    await middleware(scope, None, None)
    assert observed[-1] == "viewer"

    monkeypatch.setenv("RBAC_ALLOW_ROLE_SWITCHER", "true")
    await middleware(scope, None, None)
    assert observed[-1] == "admin"

    monkeypatch.setenv("RBAC_ALLOW_ROLE_SWITCHER", "false")
    monkeypatch.setenv("RBAC_ROLE_SECRET", "proxy-secret")
    signature = hmac.new(b"proxy-secret", b"admin", hashlib.sha256).hexdigest().encode()
    scope["headers"].append((b"x-user-role-signature", signature))
    await middleware(scope, None, None)
    assert observed[-1] == "admin"
    scope["headers"][-1] = (b"x-user-role-signature", b"invalid")
    await middleware(scope, None, None)
    assert observed[-1] == "viewer"


def test_runbook_search_is_read_only_and_role_is_not_an_llm_argument():
    assert search_runbooks in READ_TOOLS
    assert search_runbooks in ALL_TOOLS
    assert set(search_runbooks.args_schema.model_json_schema()["properties"]) == {"query", "limit"}


def test_runbook_search_binds_context_role_in_sql(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://unused")
    monkeypatch.setenv("RBAC_ALLOWED_ROLES", "admin,reviewer,viewer")
    monkeypatch.delenv("RUNBOOK_EMBEDDING_API_KEY", raising=False)
    captured = {}

    class Cursor:
        def fetchall(self):
            return [{"id": 18, "title": "Token rotation", "source": "security/rotation.md",
                     "content": "Rotate on schedule."}]

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def execute(self, sql, params):
            captured.update(sql=sql, params=params)
            return Cursor()

    token = user_role_context.set("reviewer")
    try:
        with patch("steward.tools.psycopg.connect", return_value=Connection()):
            result = search_runbooks.invoke({"query": "token rotation"})
    finally:
        user_role_context.reset(token)

    assert "%(user_role)s = ANY(allowed_roles)" in captured["sql"]
    assert captured["params"]["user_role"] == "reviewer"
    assert "[S18] Token rotation" in result


def test_runbook_search_uses_evaluator_database_context(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://application-db")
    monkeypatch.setenv("RBAC_ALLOWED_ROLES", "admin,maintainer,reviewer,viewer")
    monkeypatch.delenv("RUNBOOK_EMBEDDING_API_KEY", raising=False)
    connection_urls = []

    class Cursor:
        @staticmethod
        def fetchall():
            return []

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        @staticmethod
        def execute(_sql, _params):
            return Cursor()

    def connect(url, **_kwargs):
        connection_urls.append(url)
        return Connection()

    db_token = runbook_database_context.set("postgresql://ci-test-db")
    try:
        with patch("steward.tools.psycopg.connect", side_effect=connect):
            search_runbooks.invoke({"query": "approval workflow"})
    finally:
        runbook_database_context.reset(db_token)

    assert connection_urls == ["postgresql://ci-test-db"]


def test_runbook_fts_retries_pilot_query_with_or_terms(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://unused")
    monkeypatch.setenv("RBAC_ALLOWED_ROLES", "admin,maintainer,reviewer,viewer")
    monkeypatch.delenv("RUNBOOK_EMBEDDING_API_KEY", raising=False)
    executions = []
    row = {"id": 1, "title": "Approval workflow and observe mode",
           "source": "docs/runbooks/approval-workflow.md", "content": "Review proposed actions."}

    class Cursor:
        def __init__(self, rows):
            self.rows = rows

        def fetchall(self):
            return self.rows

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def execute(self, sql, params):
            executions.append((sql, params))
            return Cursor([] if "plainto_tsquery" in sql else [row])

    token = user_role_context.set("viewer")
    try:
        with patch("steward.tools.psycopg.connect", return_value=Connection()):
            result = search_runbooks.invoke({"query": "triage approval workflow runbook"})
    finally:
        user_role_context.reset(token)

    assert len(executions) == 2
    or_sql, or_params = executions[1]
    assert "to_tsquery('english', %(or_query)s)" in or_sql
    assert or_params["or_query"] == "triage | approval | workflow | runbook"
    assert or_params["user_role"] == "viewer"
    assert "[S1] Approval workflow" in result


def test_runbook_schema_setup_reapplies_idempotent_seed_for_existing_databases():
    executed = {}

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def execute(self, sql, **kwargs):
            executed["sql"] = sql
            executed["kwargs"] = kwargs

    with patch("runbook_schema.psycopg.connect", return_value=Connection()):
        ensure_runbook_schema("postgresql://unused")

    assert "CREATE TABLE IF NOT EXISTS knowledge_chunks" in executed["sql"]
    assert "Reviewer runbook: inspect a proposed action" in executed["sql"]
    assert executed["kwargs"] == {"prepare": False}


def test_pending_approval_gets_runbook_title_and_source_metadata():
    search_result = ToolMessage(
        content="[S18] Token rotation — security/rotation.md\nRotate on schedule.",
        tool_call_id="search-1",
        name="search_runbooks",
    )
    approval = {"type": "tool_approval", "tool_call_id": "action-1", "name": "assign", "args": {"number": 12}}
    pending = pending_from([approval], [HumanMessage(content="Review this issue"), search_result])
    assert pending["approvals"][0]["citations"] == [
        {"id": "18", "title": "Token rotation", "source": "security/rotation.md"}
    ]
