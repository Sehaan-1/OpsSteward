from steward import policy
from steward.jira import JiraAdapter
from steward.tickets import GitHubAdapter, normalize_ticket_ref, ticket_adapter_for


def _jira_env(monkeypatch):
    monkeypatch.setenv("JIRA_BASE_URL", "https://ops.example.atlassian.net")
    monkeypatch.setenv("JIRA_EMAIL", "ops@example.com")
    monkeypatch.setenv("JIRA_API_TOKEN", "server-secret")
    monkeypatch.setenv("JIRA_PROJECT_KEY", "OPS")


def test_ticket_adapter_factory_preserves_github_and_selects_jira(monkeypatch):
    _jira_env(monkeypatch)
    assert normalize_ticket_ref("jira:ops") == "jira:OPS"
    assert normalize_ticket_ref("owner/repo") == "owner/repo"
    assert isinstance(ticket_adapter_for("jira:OPS"), JiraAdapter)
    assert isinstance(ticket_adapter_for("acme/pixelforge"), GitHubAdapter)


def test_jira_rest_board_normalizes_ticket_fields(monkeypatch):
    _jira_env(monkeypatch)
    adapter = JiraAdapter()
    calls = []

    def request(method, path, **kwargs):
        calls.append((method, path, kwargs))
        if path.endswith("/project/OPS"):
            return {"name": "Support Operations", "description": "Support and operations queue"}
        return {"issues": [{
            "id": "10018", "key": "OPS-18", "fields": {
                "summary": "Payment service outage", "description": {"type": "doc", "content": [
                    {"type": "paragraph", "content": [{"type": "text", "text": "Checkout is unavailable."}]}]},
                "status": {"name": "Open", "statusCategory": {"key": "new"}},
                "priority": {"name": "High"}, "labels": ["sev-1"], "duedate": "2026-11-30",
                "assignee": {"displayName": "On-call"}, "reporter": {"displayName": "Customer"},
                "created": "2026-11-30T10:00:00.000+0000", "updated": "2026-11-30T11:00:00.000+0000",
                "comment": {"total": 2},
            },
        }]}

    monkeypatch.setattr(adapter, "_request", request)
    board = adapter.load_board()
    ticket = board["issues"][0]
    assert board["provider"] == "jira" and board["repo"]["full_name"] == "jira:OPS"
    assert ticket["number"] == 18 and ticket["jira_key"] == "OPS-18"
    assert ticket["body"] == "Checkout is unavailable."
    assert ticket["priority"] == "High" and ticket["due_date"] == "2026-11-30"
    assert ticket["labels"] == ["sev-1"] and ticket["comments"] == 2
    search = next(call for call in calls if call[1].endswith("/search/jql"))
    assert 'project = "OPS"' in search[2]["json"]["jql"]


def test_jira_priority_update_uses_project_scoped_ticket_key(monkeypatch):
    _jira_env(monkeypatch)
    adapter = JiraAdapter()
    calls = []
    monkeypatch.setattr(adapter, "_request", lambda method, path, **kwargs: calls.append((method, path, kwargs)))
    url = adapter.execute({"op": "jira_set_priority", "number": 18, "priority": "Highest"})
    assert url == "https://ops.example.atlassian.net/browse/OPS-18"
    assert calls[0][0:2] == ("PUT", "/rest/api/3/issue/OPS-18")
    assert calls[0][2]["json"] == {"fields": {"priority": {"name": "Highest"}}}


def test_priority_escalation_uses_existing_high_risk_approval_gate():
    board = {"mode": "live", "can_write": True, "issues": [{
        "number": 18, "jira_key": "OPS-18", "title": "Payment outage", "priority": "High",
        "labels": [], "comments": 0, "is_pr": False, "author": "Customer", "url": "https://jira/OPS-18",
    }]}
    assessment = policy.assess("jira_set_priority", {"number": 18, "priority": "Highest"}, board)
    assert assessment.level == "high"
    assert assessment.preview["kind"] == "priority"
    assert assessment.preview["jira_key"] == "OPS-18"
    assert policy.should_ask(assessment, "autopilot")
