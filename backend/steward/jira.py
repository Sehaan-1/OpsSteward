"""Jira Cloud REST adapter for Support/Ops ticket queues."""

from __future__ import annotations

import os
import re
from datetime import datetime
from typing import Any, Optional
from urllib.parse import quote

import httpx

from steward.tickets import TicketAdapterError


class JiraAdapter:
    """A small Jira Cloud REST client implementing the shared ticket surface.

    Credentials are server-side only: ``JIRA_EMAIL`` + ``JIRA_API_TOKEN``.
    The project key may be supplied in ``jira:KEY`` or ``JIRA_PROJECT_KEY``.
    """

    provider = "jira"
    KEY_RE = re.compile(r"^([A-Z][A-Z0-9_]{1,19})-(\d+)$")

    def __init__(self, project_key: Optional[str] = None, client: Any = None) -> None:
        self.base_url = (os.getenv("JIRA_BASE_URL") or "").strip().rstrip("/")
        self.email = (os.getenv("JIRA_EMAIL") or "").strip()
        self.api_token = (os.getenv("JIRA_API_TOKEN") or "").strip()
        self.project_key = (project_key or os.getenv("JIRA_PROJECT_KEY") or "").strip().upper()
        self.client = client
        self.rate: dict = {}

    @classmethod
    def configured(cls) -> bool:
        return all((os.getenv("JIRA_BASE_URL"), os.getenv("JIRA_EMAIL"),
                    os.getenv("JIRA_API_TOKEN"), os.getenv("JIRA_PROJECT_KEY")))

    def _ensure_configured(self) -> None:
        if not self.base_url or not self.email or not self.api_token:
            raise TicketAdapterError("Configure JIRA_BASE_URL, JIRA_EMAIL, and JIRA_API_TOKEN to use Jira.")
        if not re.fullmatch(r"[A-Z][A-Z0-9_]{1,19}", self.project_key):
            raise TicketAdapterError("Configure a valid JIRA_PROJECT_KEY (for example, OPS).")

    def _request(self, method: str, path: str, **kwargs) -> Any:
        self._ensure_configured()
        url = path if path.startswith("http") else f"{self.base_url}{path}"
        try:
            if self.client is not None:
                response = self.client.request(method, url, auth=(self.email, self.api_token),
                                               headers={"Accept": "application/json", "Content-Type": "application/json"},
                                               timeout=20, **kwargs)
            else:
                with httpx.Client(timeout=20) as client:
                    response = client.request(method, url, auth=(self.email, self.api_token),
                                              headers={"Accept": "application/json", "Content-Type": "application/json"},
                                              **kwargs)
        except httpx.HTTPError:
            raise TicketAdapterError("Jira is unreachable. Check JIRA_BASE_URL and network access.") from None
        if response.status_code in (401, 403):
            raise TicketAdapterError("Jira refused access. Check the API token and project permissions.")
        if response.status_code == 404:
            raise TicketAdapterError(f"Jira resource not found: {path.split('?')[0]}.")
        if response.status_code >= 400:
            raise TicketAdapterError(f"Jira request failed ({response.status_code}). Check the project and workflow configuration.")
        if response.status_code == 204 or not response.content:
            return None
        return response.json()

    @staticmethod
    def _description(value: Any) -> str:
        """Flatten Jira's Atlassian Document Format into reviewer-readable text."""
        if isinstance(value, str):
            return value[:4000]
        parts: list[str] = []

        def visit(node: Any) -> None:
            if isinstance(node, dict):
                if node.get("type") == "text" and isinstance(node.get("text"), str):
                    parts.append(node["text"])
                for child in node.get("content", []) or []:
                    visit(child)
                if node.get("type") in {"paragraph", "heading", "listItem"}:
                    parts.append("\n")
            elif isinstance(node, list):
                for child in node:
                    visit(child)

        visit(value)
        return "".join(parts).strip()[:4000]

    @classmethod
    def _number(cls, key: str, issue_id: str) -> int:
        match = cls.KEY_RE.match(key or "")
        return int(match.group(2)) if match else int(issue_id)

    @staticmethod
    def _iso(value: Optional[str]) -> Optional[str]:
        if not value:
            return None
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return parsed.strftime("%Y-%m-%dT%H:%M:%SZ")
        except ValueError:
            return value

    def _search(self, jql: str, max_results: int) -> list[dict]:
        result = self._request(
            "POST", "/rest/api/3/search/jql",
            json={"jql": jql, "maxResults": max_results,
                  "fields": ["summary", "description", "status", "priority", "labels",
                             "assignee", "reporter", "created", "updated", "duedate", "comment", "issuetype"]},
        )
        return (result or {}).get("issues", [])

    def load_board(self, max_issues: int = 60, max_pulls: int = 25) -> dict:
        del max_pulls  # Jira has no pull-request lane.
        self._ensure_configured()
        project = self._request("GET", f"/rest/api/3/project/{quote(self.project_key)}")
        raw_issues = self._search(
            f'project = "{self.project_key}" AND statusCategory != Done ORDER BY priority DESC, duedate ASC',
            min(max_issues, 100),
        )
        issues = []
        labels: set[str] = set()
        for raw in raw_issues:
            fields = raw.get("fields") or {}
            key = raw.get("key", "")
            status = fields.get("status") or {}
            category = status.get("statusCategory") or fields.get("statusCategory") or {}
            item_labels = list(fields.get("labels") or [])
            labels.update(item_labels)
            comments = (fields.get("comment") or {}).get("total", 0)
            issues.append({
                "number": self._number(key, str(raw.get("id", "0"))), "jira_key": key,
                "title": fields.get("summary") or "(no summary)",
                "body": self._description(fields.get("description")),
                "state": "closed" if category.get("key") == "done" else "open",
                "status": status.get("name", "Unknown"),
                "priority": (fields.get("priority") or {}).get("name"),
                "due_date": fields.get("duedate"),
                "author": ((fields.get("reporter") or {}).get("displayName") or "Unknown"),
                "author_association": "MEMBER", "labels": sorted(item_labels),
                "assignees": [((fields.get("assignee") or {}).get("displayName") or "")]
                             if fields.get("assignee") else [],
                "comments": comments, "created_at": self._iso(fields.get("created")),
                "updated_at": self._iso(fields.get("updated")), "is_pr": False, "draft": False,
                "url": f"{self.base_url}/browse/{key}", "milestone": None, "thread": [],
            })
        full_name = f"jira:{self.project_key}"
        return {
            "provider": "jira",
            "repo": {"full_name": full_name, "description": project.get("description") or project.get("name", ""),
                     "default_branch": "", "stars": 0, "open_issues": len(issues),
                     "url": f"{self.base_url}/projects/{self.project_key}", "owner": "Jira",
                     "maintainer": None, "pushed_at": None, "has_issues": True},
            "labels": [{"name": label, "color": "ededed", "description": "Jira label"}
                       for label in sorted(labels)],
            "issues": issues, "pulls": [], "readme": "", "mode": "live", "can_write": True,
            "rate": self.rate,
        }

    def comments(self, number: int) -> list[dict]:
        key = self._key(number)
        raw = self._request("GET", f"/rest/api/3/issue/{quote(key)}/comment")
        return [{"author": (comment.get("author") or {}).get("displayName", "Unknown"),
                 "body": self._description(comment.get("body")),
                 "created_at": self._iso(comment.get("created"))}
                for comment in (raw or {}).get("comments", [])]

    def file(self, _path: str) -> str:
        raise TicketAdapterError("Jira tickets do not expose repository files.")

    def pull_detail(self, _number: int) -> dict:
        raise TicketAdapterError("Jira projects do not have pull requests.")

    def release_context(self) -> dict:
        raise TicketAdapterError("Release context is only available for GitHub repositories.")

    def _key(self, number: int) -> str:
        self._ensure_configured()
        if isinstance(number, str) and self.KEY_RE.fullmatch(number):
            return number
        return f"{self.project_key}-{int(number)}"

    @staticmethod
    def _adf(text: str) -> dict:
        content = []
        for line in (text or "").splitlines() or [""]:
            content.append({"type": "paragraph", "content": ([{"type": "text", "text": line}] if line else [])})
        return {"version": 1, "type": "doc", "content": content}

    def _transition(self, key: str, target: str) -> None:
        transitions = self._request("GET", f"/rest/api/3/issue/{quote(key)}/transitions") or {}
        normalized = target.casefold()
        candidates = [t for t in transitions.get("transitions", [])
                      if t.get("name", "").casefold() == normalized or
                      (t.get("to") or {}).get("name", "").casefold() == normalized]
        if not candidates:
            raise TicketAdapterError(f"Jira has no available transition to '{target}' for {key}.")
        self._request("POST", f"/rest/api/3/issue/{quote(key)}/transitions",
                      json={"transition": {"id": candidates[0]["id"]}})

    def execute(self, op: dict) -> Optional[str]:
        kind = op.get("op")
        if kind == "create_label":
            # Jira labels are free-form values, unlike GitHub's label registry.
            return None
        if kind == "create_issue":
            created = self._request("POST", "/rest/api/3/issue", json={"fields": {
                "project": {"key": self.project_key}, "issuetype": {"name": "Task"},
                "summary": op["title"], "description": self._adf(op.get("body", "")),
                "labels": list(op.get("labels") or []),
            }}) or {}
            created_key = created.get("key")
            return f"{self.base_url}/browse/{created_key}" if created_key else None
        key = self._key(op.get("number") or op.get("issue_key", ""))
        path = f"/rest/api/3/issue/{quote(key)}"
        if kind == "comment":
            self._request("POST", f"{path}/comment", json={"body": self._adf(op.get("body", ""))})
        elif kind in ("add_labels", "remove_labels"):
            issue = self._request("GET", f"{path}?fields=labels") or {}
            current = set(((issue.get("fields") or {}).get("labels") or []))
            labels = set(op.get("labels") or [])
            updated = current | labels if kind == "add_labels" else current - labels
            self._request("PUT", path, json={"fields": {"labels": sorted(updated)}})
        elif kind == "jira_set_priority":
            self._request("PUT", path, json={"fields": {"priority": {"name": op["priority"]}}})
        elif kind == "close":
            reason = op.get("reason", "completed")
            target = "Won't Do" if reason == "not_planned" else "Done"
            self._transition(key, target)
        elif kind == "reopen":
            self._transition(key, "Reopen")
        elif kind == "retitle":
            self._request("PUT", path, json={"fields": {"summary": op["title"]}})
        elif kind == "assign":
            account_id = (op.get("assignees") or [""])[0]
            self._request("PUT", path, json={"fields": {"assignee": {"accountId": account_id}}})
        else:
            raise TicketAdapterError(f"Jira does not support ticket action '{kind}'.")
        return f"{self.base_url}/browse/{key}"
