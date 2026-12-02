"""OpsSteward tools: read the board and the repo, then act on GitHub.

Reading tools run freely. Acting tools are gated by :mod:`steward.policy`;
when approved they execute on GitHub (live repo with a write token), record a
*proposal* (observe mode, or no write token), or simply update the board
(sample repo). Either way they return a ``Command`` with the operation so the
world reducer keeps the board — and the UI — in sync.
"""

from __future__ import annotations

import contextvars
import json
import os
import re
from datetime import date
from typing import Optional

import httpx
import psycopg
from psycopg.rows import dict_row

from langchain.tools import ToolRuntime, tool
from langchain_core.messages import ToolMessage
from langgraph.types import Command, interrupt

from steward import world as W
from steward.github import GitHubError, days_ago, scrub, write_token
from steward.tickets import ticket_adapter_for as backend_for

# Set only by the HTTP request middleware after role verification. Tool schemas
# intentionally never expose this value to the model.
user_role_context: contextvars.ContextVar[str] = contextvars.ContextVar("opssteward_user_role", default="viewer")
runbook_database_context: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
    "opssteward_runbook_database", default=None
)


def _allowed_roles() -> set[str]:
    roles = {role.strip().lower() for role in os.getenv(
        "RBAC_ALLOWED_ROLES", "admin,maintainer,reviewer,viewer").split(",") if role.strip()}
    return roles or {"viewer"}


def _embed_query(query: str) -> Optional[list[float]]:
    """Request embeddings when configured; otherwise use the indexed FTS path."""
    api_key = os.getenv("RUNBOOK_EMBEDDING_API_KEY")
    if not api_key:
        return None
    endpoint = os.getenv("RUNBOOK_EMBEDDING_URL", "https://api.openai.com/v1/embeddings")
    model = os.getenv("RUNBOOK_EMBEDDING_MODEL", "text-embedding-3-small")
    try:
        response = httpx.post(endpoint, headers={"Authorization": f"Bearer {api_key}"},
                              json={"model": model, "input": query}, timeout=12)
        response.raise_for_status()
        vector = response.json()["data"][0]["embedding"]
        return vector if len(vector) == 1536 else None
    except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError):
        return None


def _emit(message: str, **extra) -> None:
    try:
        from langgraph.config import get_stream_writer

        get_stream_writer()({"type": "progress", "message": message, **extra})
    except Exception:  # pragma: no cover
        pass


def _board(runtime: ToolRuntime) -> dict:
    return (runtime.state or {}).get("world") or {}


def _slim(i: dict, body_chars: int = 300) -> dict:
    return {"number": i["number"], "title": i["title"], "author": i["author"], "association": i.get("author_association"),
            "labels": i["labels"], "assignees": i.get("assignees", []), "comments": i.get("comments", 0),
            "age_days": days_ago(i.get("created_at")), "inactive_days": days_ago(i.get("updated_at")),
            "draft": i.get("draft", False), "body": (i.get("body") or "")[:body_chars],
            "jira_key": i.get("jira_key"), "status": i.get("status"), "priority": i.get("priority"),
            "due_date": i.get("due_date")}


def _act(runtime: ToolRuntime, ops: list[dict], result: str, extra: Optional[dict] = None) -> Command:
    """Execute (live + token), propose (observe / no token) or just apply (fixture)."""
    board = _board(runtime)
    autonomy = (runtime.state or {}).get("autonomy") or "careful"
    live = board.get("mode") == "live"
    can_write = bool(board.get("can_write")) if board.get("provider") == "jira" else bool(write_token())
    observe = autonomy == "observe" or (live and not can_write)
    if live and not observe:
        backend = backend_for(board)
        for op in ops:
            try:
                url = backend.execute(op)
            except GitHubError as exc:
                return Command(update={"messages": [ToolMessage(f"Ticket provider refused: {scrub(str(exc))}",
                                                                tool_call_id=runtime.tool_call_id, status="error")]})
            if url:
                op["url"] = url
    elif observe:
        for op in ops:
            op["proposed"] = True
        result = f"Proposed (not executed{'' if autonomy == 'observe' else ' — no ticket-provider write access'}): {result}"
    update = {"world": {"ops": ops}, "messages": [ToolMessage(result, tool_call_id=runtime.tool_call_id)]}
    if extra:
        update.update(extra)
    return Command(update=update)


# --- Reading -----------------------------------------------------------------
@tool
def list_issues(runtime: ToolRuntime, only: str = "all", limit: int = 40) -> str:
    """Open tickets on the board. ``only``: all | unlabeled | stale | sla_breaches | bugs | questions | enhancements."""
    _emit("📋 Listing open issues…")
    items = W.open_items(_board(runtime))
    if only == "unlabeled":
        items = [i for i in items if not i["labels"]]
    elif only == "stale":
        items = [i for i in items if (days_ago(i.get("updated_at")) or 0) >= 60]
    elif only == "sla_breaches":
        today = date.today().isoformat()
        items = [i for i in items if i.get("due_date") and i["due_date"] <= today]
    elif only in ("bugs", "questions", "enhancements"):
        want = {"bugs": "bug", "questions": "question", "enhancements": "enhancement"}[only]
        items = [i for i in items if want in i["labels"]]
    _emit(f"📋 {len(items)} issue{'s' if len(items) != 1 else ''}")
    return json.dumps([_slim(i) for i in items[:limit]])


@tool
def list_pulls(runtime: ToolRuntime) -> str:
    """Open pull requests on the board."""
    _emit("🔀 Listing open pull requests…")
    items = W.open_items(_board(runtime), prs=True)
    return json.dumps([_slim(i) for i in items])


@tool
def read_issue(runtime: ToolRuntime, number: int) -> str:
    """Full body and comment thread of an issue or pull request."""
    _emit(f"📖 Reading #{number}…")
    board = _board(runtime)
    item = W.find(board, number)
    if not item:
        return f"#{number} is not on the board (only open items were loaded)."
    thread = item.get("thread") or []
    if board.get("mode") == "live" and item.get("comments") and not thread:
        try:
            thread = backend_for(board).comments(number)
        except GitHubError as exc:
            thread = [{"author": "system", "body": f"(couldn't load comments: {exc})"}]
    return json.dumps({**_slim(item, body_chars=4000), "thread": thread, "url": item.get("url")})


@tool
def find_similar(runtime: ToolRuntime, number: int) -> str:
    """Open issues that look like duplicates of ``number`` (by title and body overlap), most similar first."""
    _emit(f"🔎 Looking for duplicates of #{number}…")
    board = _board(runtime)
    item = W.find(board, number)
    if not item:
        return "[]"

    from steward.pilot import similarity

    hits = []
    for other in W.open_items(board):
        if other["number"] == number:
            continue
        score = similarity(item, other)
        if score >= 0.3:
            hits.append({"number": other["number"], "title": other["title"], "similarity": score,
                         "older": other["number"] < number})
    hits.sort(key=lambda h: -h["similarity"])
    return json.dumps(hits[:5])


@tool
def read_file(runtime: ToolRuntime, path: str = "README.md") -> str:
    """Read a file from the default branch (a directory path lists its entries)."""
    _emit(f"📄 Reading {path}…")
    board = _board(runtime)
    if path in ("README.md", "README") and board.get("readme"):
        return board["readme"]
    try:
        return backend_for(board).file(path)
    except GitHubError as exc:
        return f"Couldn't read {path}: {exc}"


@tool
def read_pull(runtime: ToolRuntime, number: int) -> str:
    """Files changed, additions/deletions, mergeability and patch excerpts for a pull request."""
    _emit(f"🧩 Reading the diff of #{number}…")
    try:
        return json.dumps(backend_for(_board(runtime)).pull_detail(number))
    except GitHubError as exc:
        return f"Couldn't read PR #{number}: {exc}"


@tool
def release_context(runtime: ToolRuntime) -> str:
    """The last tag and the commits merged since it."""
    _emit("🏷️ Reading commits since the last release…")
    try:
        return json.dumps(backend_for(_board(runtime)).release_context())
    except GitHubError as exc:
        return f"Couldn't read release context: {exc}"


@tool
def search_runbooks(query: str, limit: int = 5) -> str:
    """Search role-authorized runbook chunks and return [S#] citations. Read-only."""
    database_url = runbook_database_context.get() or os.getenv("DATABASE_URL") or os.getenv("POSTGRES_URL")
    if not database_url:
        return "Runbook search is not configured (DATABASE_URL is missing)."
    role = user_role_context.get()
    if role not in _allowed_roles():
        role = os.getenv("RBAC_DEFAULT_ROLE", "viewer").strip().lower()
    limit = max(1, min(int(limit), 8))
    embedding = _embed_query(query)
    try:
        with psycopg.connect(database_url, row_factory=dict_row) as connection:
            if embedding:
                rows = connection.execute(
                    """SELECT id, title, content, source,
                              1 - (embedding <=> %(embedding)s::vector) AS score
                       FROM knowledge_chunks
                       WHERE %(user_role)s = ANY(allowed_roles) AND embedding IS NOT NULL
                       ORDER BY embedding <=> %(embedding)s::vector
                       LIMIT %(limit)s""",
                    {"embedding": "[" + ",".join(str(float(v)) for v in embedding) + "]",
                     "user_role": role, "limit": limit},
                ).fetchall()
            else:
                rows = []
            if not rows:
                # Start with precise AND matching for ordinary search requests.
                rows = connection.execute(
                    """SELECT id, title, content, source,
                              ts_rank(search_vector, plainto_tsquery('english', %(query)s)) AS score
                       FROM knowledge_chunks
                       WHERE %(user_role)s = ANY(allowed_roles)
                         AND search_vector @@ plainto_tsquery('english', %(query)s)
                       ORDER BY score DESC, id
                       LIMIT %(limit)s""",
                    {"query": query, "user_role": role, "limit": limit},
                ).fetchall()
            if not rows:
                # Pilot and natural-language queries often include terms not present
                # in a short runbook. Retry with OR semantics so matching terms still
                # return authorized chunks; tokens are sanitized and bound as data.
                or_query = " | ".join(re.findall(r"[A-Za-z0-9]+", query))
                if or_query:
                    rows = connection.execute(
                        """SELECT id, title, content, source,
                                  ts_rank(search_vector, to_tsquery('english', %(or_query)s)) AS score
                           FROM knowledge_chunks
                           WHERE %(user_role)s = ANY(allowed_roles)
                             AND search_vector @@ to_tsquery('english', %(or_query)s)
                           ORDER BY score DESC, id
                           LIMIT %(limit)s""",
                        {"or_query": or_query, "user_role": role, "limit": limit},
                    ).fetchall()
    except psycopg.Error as exc:
        return f"Runbook search failed: {exc.__class__.__name__}. Check the database schema and connection."
    if not rows:
        return "No role-authorized runbook chunks matched that query."
    return "\n\n".join(
        f"[S{row['id']}] {row['title']} — {row['source']}\n{row['content']}"
        for row in rows
    )


@tool
async def remember(runtime: ToolRuntime, note: str) -> str:
    """Save a lasting fact about this repository's conventions for future missions."""
    from memory import save_user_memory

    await save_user_memory(runtime.store, (runtime.state or {}).get("user_id"), note)
    _emit(f"Remembered for next time: {note}", kind="memory")
    return f"Remembered: {note}"


@tool
def ask_user(question: str, options: Optional[list[str]] = None) -> str:
    """Ask the maintainer a question you can't answer from the repository (pauses the mission)."""
    answer = interrupt({"type": "question", "question": question, "options": options or []})
    return f"The user answered: {answer}"


# --- Acting (gated by the policy) -------------------------------------------
@tool
def add_labels(runtime: ToolRuntime, number: int, labels: list[str]) -> Command:
    """Add labels to an issue or pull request (unknown labels are created)."""
    board = _board(runtime)
    known = {label["name"] for label in board.get("labels", [])}
    ops: list[dict] = []
    for label in labels:
        if label not in known:
            ops.append({"op": "create_label", "name": label})
    ops.append({"op": "add_labels", "number": number, "labels": list(labels)})
    _emit(f"🏷️ Labelling #{number}: {', '.join(labels)}")
    return _act(runtime, ops, f"Labelled #{number}: {', '.join(labels)}.")


@tool
def remove_labels(runtime: ToolRuntime, number: int, labels: list[str]) -> Command:
    """Remove labels from an issue or pull request."""
    _emit(f"🏷️ Removing {', '.join(labels)} from #{number}")
    return _act(runtime, [{"op": "remove_labels", "number": number, "labels": list(labels)}],
                f"Removed {', '.join(labels)} from #{number}.")


@tool
def comment(runtime: ToolRuntime, number: int, body: str) -> Command:
    """Post a comment on an issue or pull request (Markdown)."""
    _emit(f"💬 Commenting on #{number}")
    return _act(runtime, [{"op": "comment", "number": number, "body": body}], f"Commented on #{number}.")


@tool
def close_issue(runtime: ToolRuntime, number: int, reason: str = "completed", note: Optional[str] = None) -> Command:
    """Close an issue or PR. ``reason``: completed | not_planned | duplicate. ``note`` posts a closing comment first."""
    ops: list[dict] = []
    if note:
        ops.append({"op": "comment", "number": number, "body": note})
    ops.append({"op": "close", "number": number, "reason": reason})
    _emit(f"✅ Closing #{number} ({reason})")
    return _act(runtime, ops, f"Closed #{number} as {reason}.")


@tool
def reopen_issue(runtime: ToolRuntime, number: int) -> Command:
    """Reopen a closed issue or PR."""
    return _act(runtime, [{"op": "reopen", "number": number}], f"Reopened #{number}.")


@tool
def retitle(runtime: ToolRuntime, number: int, title: str) -> Command:
    """Give an issue or PR a clearer title."""
    _emit(f"✏️ Retitling #{number}")
    return _act(runtime, [{"op": "retitle", "number": number, "title": title}], f"Retitled #{number} to “{title}”.")


@tool
def create_issue(runtime: ToolRuntime, title: str, body: str = "", labels: Optional[list[str]] = None) -> Command:
    """Open a new issue."""
    _emit(f"🆕 Opening issue “{title}”")
    return _act(runtime, [{"op": "create_issue", "title": title, "body": body, "labels": list(labels or [])}],
                f"Opened a new issue “{title}”.")


@tool
def assign(runtime: ToolRuntime, number: int, assignees: list[str]) -> Command:
    """Assign people to an issue or PR."""
    return _act(runtime, [{"op": "assign", "number": number, "assignees": list(assignees)}],
                f"Assigned #{number} to {', '.join(assignees)}.")


@tool
def request_reviewers(runtime: ToolRuntime, number: int, reviewers: list[str]) -> Command:
    """Request a review on a pull request."""
    _emit(f"👀 Requesting review on #{number}")
    return _act(runtime, [{"op": "request_review", "number": number, "reviewers": list(reviewers)}],
                f"Requested review on #{number} from {', '.join(reviewers)}.")


@tool
def merge_pull(runtime: ToolRuntime, number: int, method: str = "squash") -> Command:
    """Merge a pull request. ``method``: squash | merge | rebase. Irreversible."""
    _emit(f"🔀 Merging #{number}")
    return _act(runtime, [{"op": "merge", "number": number, "method": method}], f"Merged #{number} ({method}).")


@tool
def jira_set_priority(runtime: ToolRuntime, number: int, priority: str) -> Command | str:
    """Set a Jira ticket priority (Highest | High | Medium | Low | Lowest); reviewer approval is required by policy."""
    board = _board(runtime)
    if board.get("provider") != "jira":
        return "jira_set_priority is only available on a Jira project board."
    priorities = {"highest", "high", "medium", "low", "lowest"}
    if priority.strip().lower() not in priorities:
        return "Choose a Jira priority: Highest, High, Medium, Low, or Lowest."
    _emit(f"⏫ Escalating Jira ticket {number} to {priority}")
    return _act(runtime, [{"op": "jira_set_priority", "number": number, "priority": priority}],
                f"Set Jira ticket {number} priority to {priority}.")


@tool
def finish_mission(runtime: ToolRuntime, summary: str, done: list[str], open_items: Optional[list[str]] = None) -> Command:
    """Call once at the end: a short summary, what was done (or proposed), and what still needs a human."""
    board = _board(runtime)
    proposals = [entry for entry in board.get("ledger", []) if entry.get("proposed")]
    report = {"summary": summary, "done": done, "open_items": open_items or [], "proposals": len(proposals)}
    return _act(runtime, [], "Mission report recorded.", {"report": report})


READ_TOOLS = [list_issues, list_pulls, read_issue, find_similar, read_file, read_pull, release_context,
              search_runbooks, remember, ask_user]
ACT_TOOLS = [add_labels, remove_labels, comment, close_issue, reopen_issue, retitle, create_issue, assign,
             request_reviewers, merge_pull, jira_set_priority]
ALL_TOOLS = READ_TOOLS + ACT_TOOLS + [finish_mission]
