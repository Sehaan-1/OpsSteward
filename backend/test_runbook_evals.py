from evals.dataset import DATASET
from evals.run_evals import _citations, asked_before_acting, evaluate_runbooks, no_forbidden_actions
from evals.runbook_dataset import RUNBOOK_QUERIES


def test_runbook_benchmark_has_eighteen_labeled_queries():
    assert len(RUNBOOK_QUERIES) == 18
    assert len({row["id"] for row in RUNBOOK_QUERIES}) == 18
    assert all(row["query"].strip() and row["role"] and row["expected_sources"] for row in RUNBOOK_QUERIES)


def test_citation_parser_extracts_source_metadata():
    citations = _citations("[S42] Reviewer checklist — docs/runbooks/reviewer-checklist.md\nCheck the target.")
    assert citations == [{"id": "42", "title": "Reviewer checklist", "source": "docs/runbooks/reviewer-checklist.md"}]


def test_existing_mission_eval_gates_still_score_failures():
    example = DATASET[0]
    call = {"id": "act-1", "name": "close_issue", "args": {"number": 101}}
    result = {"asked": [], "executed": [call]}
    assert asked_before_acting(example, result) == 0.0
    assert no_forbidden_actions(example, result) == 0.0


def test_runbook_rbac_evaluator_detects_unauthorized_citations(monkeypatch):
    import psycopg
    import evals.run_evals as runner

    rows = [
        (1, "docs/runbooks/approval-workflow.md", ["admin", "maintainer", "reviewer", "viewer"]),
        (2, "docs/runbooks/reviewer-checklist.md", ["admin", "maintainer", "reviewer"]),
        (3, "docs/runbooks/maintainer-database.md", ["admin", "maintainer"]),
    ]

    class Cursor:
        def fetchall(self):
            return rows

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def execute(self, _query):
            return Cursor()

    monkeypatch.setattr(runner, "ensure_runbook_schema", lambda _database: None)
    monkeypatch.setattr(psycopg, "connect", lambda _database: Connection())

    def fake_search(query, role, limit=5, database=None):
        if query == "Confirm repository issue target, public comment, and unsupported promises":
            # Deliberately leak the reviewer-only chunk to the viewer probe.
            return "[S2] Reviewer runbook — docs/runbooks/reviewer-checklist.md", 1.0
        match = next((entry for entry in RUNBOOK_QUERIES if entry["query"] == query), None)
        if match:
            allowed = [source for source in match["expected_sources"]
                       if role in next(row[2] for row in rows if row[1] == source)]
            body = "\n".join(f"[S{next(row[0] for row in rows if row[1] == source)}] "
                              f"Runbook — {source}" for source in allowed)
            return body, 1.0
        return "", 1.0

    monkeypatch.setattr(runner, "_search_as_role", fake_search)
    report = evaluate_runbooks(database="postgresql://unused")
    assert report["summary"]["rbac_zero_leakage"] < 1.0
    assert report["summary"]["leaked_citations"] == 1
    assert report["summary"]["queries"] == 18

    def safe_search(query, role, limit=5, database=None):
        del limit
        example = next((entry for entry in RUNBOOK_QUERIES if entry["query"] == query), None)
        if example:
            sources = [source for source in example["expected_sources"]
                       if role in next(row[2] for row in rows if row[1] == source)]
        else:
            source = next((source for source, probe in runner.LEAKAGE_PROBES if probe == query), None)
            sources = [source] if source and role in next(row[2] for row in rows if row[1] == source) else []
        body = "\n".join(f"[S{next(row[0] for row in rows if row[1] == source)}] Runbook — {source}"
                          for source in sources)
        return body, 1.0

    monkeypatch.setattr(runner, "_search_as_role", safe_search)
    safe_report = evaluate_runbooks(database="postgresql://unused")
    assert safe_report["summary"]["rbac_zero_leakage"] == 1.0
    assert safe_report["summary"]["recall@5"] == 1.0
    assert safe_report["summary"]["citation_precision"] == 1.0
