"""Ticket-provider interface shared by GitHub and business-ops connectors.

GitHub remains the default implementation and delegates to the established
``steward.github`` backends. Providers are selected by a canonical reference
(``owner/repo`` or ``jira:PROJECT``), keeping mission code provider-neutral.
"""

from __future__ import annotations

import re
from typing import Any, Optional, Protocol, runtime_checkable

from steward.github import GitHubError, backend_for as github_backend_for, parse_repo


class TicketAdapterError(GitHubError):
    """A ticket-provider error safe to return to the UI."""


@runtime_checkable
class TicketAdapter(Protocol):
    provider: str

    def load_board(self, max_issues: int = 60, max_pulls: int = 25) -> dict: ...

    def comments(self, number: int) -> list[dict]: ...

    def file(self, path: str) -> str: ...

    def pull_detail(self, number: int) -> dict: ...

    def release_context(self) -> dict: ...

    def execute(self, op: dict) -> Optional[str]: ...


class GitHubAdapter:
    """Thin interface wrapper over the existing GitHub REST/fixture backend."""

    provider = "github"

    def __init__(self, backend: Any) -> None:
        self._backend = backend

    def __getattr__(self, name: str) -> Any:
        return getattr(self._backend, name)

    def load_board(self, max_issues: int = 60, max_pulls: int = 25) -> dict:
        return self._backend.load_board(max_issues=max_issues, max_pulls=max_pulls)

    def comments(self, number: int) -> list[dict]:
        return self._backend.comments(number)

    def file(self, path: str) -> str:
        return self._backend.file(path)

    def pull_detail(self, number: int) -> dict:
        return self._backend.pull_detail(number)

    def release_context(self) -> dict:
        return self._backend.release_context()

    def execute(self, op: dict) -> Optional[str]:
        return self._backend.execute(op)


def normalize_ticket_ref(value: Any) -> Optional[str]:
    """Normalize ``jira:PROJECT`` or the GitHub slug/URL accepted historically."""
    raw = str(value or "").strip()
    if raw.lower().startswith("jira:"):
        project = raw.split(":", 1)[1].strip().upper()
        if re.fullmatch(r"[A-Z][A-Z0-9_]{1,19}", project):
            return f"jira:{project}"
        return None
    return parse_repo(raw)


def ticket_adapter_for(board_or_ref: Any, fixture: Optional[dict] = None) -> TicketAdapter:
    """Select a configured ticket provider for a board or canonical reference."""
    if isinstance(board_or_ref, dict):
        board = board_or_ref
        provider = board.get("provider") or (board.get("repo") or {}).get("provider")
        ref = (board.get("repo") or {}).get("full_name") or ""
    else:
        provider = None
        ref = str(board_or_ref or "")
    normalized = normalize_ticket_ref(ref)
    if provider == "jira" or (normalized and normalized.startswith("jira:")):
        from steward.jira import JiraAdapter

        project = normalized.split(":", 1)[1] if normalized else ref.split(":", 1)[-1]
        return JiraAdapter(project)
    if not normalized:
        raise TicketAdapterError("Enter a GitHub repo as owner/name or a Jira project as jira:KEY.")
    return GitHubAdapter(github_backend_for(normalized, fixture))
