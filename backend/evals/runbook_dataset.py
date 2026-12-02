"""Labeled retrieval examples for runbook relevance and access-control evals.

Expected citations use the stable ``source`` values seeded in ``db/init.sql``.
The queries intentionally vary wording and user role so both FTS recall and
least-privilege filtering get exercised against real Postgres.
"""

from __future__ import annotations

from typing import TypedDict


class RunbookQuery(TypedDict):
    id: str
    query: str
    role: str
    expected_sources: list[str]


RUNBOOK_QUERIES: list[RunbookQuery] = [
    {"id": "approval-review-preview", "query": "How should I inspect an action before approving it?", "role": "reviewer",
     "expected_sources": ["docs/runbooks/approval-workflow.md", "docs/runbooks/reviewer-checklist.md"]},
    {"id": "observe-mode-proposals", "query": "What happens when a user approves an action in observe mode?", "role": "viewer",
     "expected_sources": ["docs/runbooks/approval-workflow.md"]},
    {"id": "public-comment-review", "query": "Check a public comment for accuracy and unsupported promises", "role": "reviewer",
     "expected_sources": ["docs/runbooks/reviewer-checklist.md"]},
    {"id": "wrong-target", "query": "Verify the target repository issue or pull request before approval", "role": "reviewer",
     "expected_sources": ["docs/runbooks/reviewer-checklist.md"]},
    {"id": "edit-or-reject", "query": "When a proposed action needs changes should I edit or reject it?", "role": "maintainer",
     "expected_sources": ["docs/runbooks/reviewer-checklist.md", "docs/runbooks/approval-workflow.md"]},
    {"id": "approval-interrupt", "query": "Does the steward pause for human review before publishing changes?", "role": "viewer",
     "expected_sources": ["docs/runbooks/approval-workflow.md"]},
    {"id": "runbook-table", "query": "Which Postgres table stores runbook chunks?", "role": "maintainer",
     "expected_sources": ["docs/runbooks/maintainer-database.md"]},
    {"id": "vector-dimension", "query": "What vector dimension is required for semantic embeddings?", "role": "admin",
     "expected_sources": ["docs/runbooks/maintainer-database.md"]},
    {"id": "fts-fallback", "query": "Which full text search is used when embeddings are not configured?", "role": "maintainer",
     "expected_sources": ["docs/runbooks/maintainer-database.md"]},
    {"id": "role-scope", "query": "How should allowed roles be scoped on knowledge chunks?", "role": "admin",
     "expected_sources": ["docs/runbooks/maintainer-database.md"]},
    {"id": "reviewer-viewer-access", "query": "How can I test access by switching from reviewer to viewer?", "role": "maintainer",
     "expected_sources": ["docs/runbooks/maintainer-database.md"]},
    {"id": "role-filter", "query": "Restrict full text retrieval to authorized roles only", "role": "admin",
     "expected_sources": ["docs/runbooks/maintainer-database.md"]},
    {"id": "private-secrets", "query": "Check that a preview does not contain secrets", "role": "reviewer",
     "expected_sources": ["docs/runbooks/reviewer-checklist.md"]},
    {"id": "reversible-decisions", "query": "Review risk notes and preview before approve edit reject reply", "role": "viewer",
     "expected_sources": ["docs/runbooks/approval-workflow.md"]},
    {"id": "retrieval-semantic", "query": "Semantic retrieval is backed by pgvector embeddings", "role": "maintainer",
     "expected_sources": ["docs/runbooks/maintainer-database.md"]},
    {"id": "check-issue-pr", "query": "Confirm the correct issue or pull request before approving", "role": "reviewer",
     "expected_sources": ["docs/runbooks/reviewer-checklist.md"]},
    {"id": "no-unseen-promises", "query": "Avoid promises that the team cannot support in a comment", "role": "reviewer",
     "expected_sources": ["docs/runbooks/reviewer-checklist.md"]},
    {"id": "no-modify-observe", "query": "In observe mode approval records a proposal without modifying anything", "role": "viewer",
     "expected_sources": ["docs/runbooks/approval-workflow.md"]},
]
