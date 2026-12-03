"""OpsSteward — FastAPI backend.

A maintainer's agent for GitHub repositories: it triages issues, reviews pull
requests, sweeps stale threads, drafts release notes and welcomes contributors,
and **asks before anything public happens**. Every mission is a LangGraph
thread that streams over SSE, pauses on per-call human-in-the-loop interrupts,
survives restarts (Postgres) and can be rewound and forked at decision points.

Endpoints:

- ``GET  /repos/inspect?repo=owner/name``     validate a repo and preview its board
- ``GET  /repos/mine``                        repositories the visitor's token can access
- ``GET  /missions``                          starter missions + the sample repo
- ``GET  /missions/graph``                    LangGraph topology (nodes, edges, tool bindings)
- ``POST /missions/start``                    start a mission on a repo (SSE)
- ``POST /missions/{id}/decide``              answer approvals / questions and resume (SSE)
- ``POST /missions/{id}/continue``            a follow-up goal on the same thread (SSE)
- ``POST /missions/{id}/fork``                branch from a past decision point (SSE)
- ``POST /missions/{id}/cancel``              graceful stop (progress is saved)
- ``GET  /missions/{id}``                     current state (board, pending, report)
- ``GET  /missions/{id}/metrics``             per-invocation latency, token, cost and fallback data
- ``GET  /missions/{id}/timeline``            the feed so far (for reloads)
- ``GET  /missions/{id}/history``             decision points for time travel
- ``GET  /capabilities``, ``/model/*``, ``/health``, ``/agui``

Every mission SSE stream also carries the node lifecycle the execution
visualizer renders: ``node_start`` / ``node_end`` (with ``duration_ms``),
one ``interrupt`` per paused approval or question, and a closing ``done``
with ``total_ms``.

A visitor's GitHub token arrives as ``X-GitHub-Token`` and is scoped to the
request, like the ``X-LLM-*`` model settings. Without one, public repos are
read-only and actions are recorded as proposals.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
import sys
import time
import uuid
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Any, Optional

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.memory import MemorySaver
from pydantic import BaseModel, Field

import approval_policy
import client_model
import persistence
import run_control
from agui import AGUI_AVAILABLE, AGUI_PATH, mount_agui
from agui import bind_persistence as agui_bind_persistence
from client_model import ClientModelConfigError, ClientModelConfigMiddleware, scrub
from guardrails import GuardrailMiddleware
from llm import get_llm, model_status, requests_per_second, resolve_model_config, text_of, using_mock_llm
from mcp_tools import load_mcp_tools
from memory import build_store, index_config, load_user_memory, save_user_memory
from middleware_pack import MissionTelemetryCallback, active_middleware_names
from mission_telemetry import ensure_telemetry_schema, runs_for_thread, save_run
from runbook_schema import auto_setup_enabled, ensure_runbook_schema
from steward import agent as M
from steward import catalog, policy
from steward.fixture import SAMPLE_REPO_NAME
from steward.tools import _allowed_roles, user_role_context
from steward.github import GitHubError, GitHubTokenMiddleware, list_user_repos, read_token, write_token
from steward.jira import JiraAdapter
from steward.tickets import normalize_ticket_ref, ticket_adapter_for as backend_for
from steward.github import scrub as scrub_token

load_dotenv()
if sys.platform == "win32":
    # psycopg async pools cannot run on Windows' default ProactorEventLoop.
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
logger = logging.getLogger(__name__)


def _role_switch_enabled() -> bool:
    return (not os.getenv("RBAC_ROLE_SECRET") and
            os.getenv("RBAC_ALLOW_ROLE_SWITCHER", "true").lower() in {"1", "true", "yes"})


class UserRoleMiddleware:
    """Bind a verified role for the complete request, including streamed tool calls.

    Production deployments should have an authenticated proxy strip incoming role
    headers and add an HMAC signature using RBAC_ROLE_SECRET. The local/demo role
    selector is not an authentication mechanism; disable it in production.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            return await self.app(scope, receive, send)
        headers = {key.lower(): value.decode("latin-1") for key, value in scope.get("headers", [])}
        roles = _allowed_roles()
        configured_default = os.getenv("RBAC_DEFAULT_ROLE", "viewer").strip().lower()
        default_role = configured_default if configured_default in roles else ("viewer" if "viewer" in roles else sorted(roles)[0])
        requested = headers.get(b"x-user-role", "").strip().lower()
        signature = headers.get(b"x-user-role-signature", "")
        secret = os.getenv("RBAC_ROLE_SECRET")
        verified = False
        if requested in roles:
            if secret:
                expected = hmac.new(secret.encode(), requested.encode(), hashlib.sha256).hexdigest()
                verified = hmac.compare_digest(signature, expected)
            else:
                verified = _role_switch_enabled()
        token = user_role_context.set(requested if verified else default_role)
        try:
            await self.app(scope, receive, send)
        finally:
            user_role_context.reset(token)


def _capabilities(store, mcp_tools) -> dict:
    guardrail = GuardrailMiddleware.from_env()
    return {
        "model": {**model_status(), "requests_per_second": requests_per_second(),
                  "client_config": client_model.policy()},
        "persistence": persistence.describe(),
        "guardrails": {"enabled": guardrail is not None,
                       "redact_pii": bool(guardrail and guardrail.redact_pii),
                       "blocklist_count": len(guardrail.blocklist) if guardrail else 0},
        "semantic_memory": getattr(store, "index_config", None) is not None,
        "mcp": {"enabled": bool(mcp_tools), "tools": [getattr(t, "name", "tool") for t in mcp_tools]},
        "middleware": ["client_model", "offline_pilot", *(["guardrails"] if guardrail else []),
                       *active_middleware_names(get_llm()), "human_in_the_loop(per_call)"],
        "agui": {"enabled": AGUI_AVAILABLE, "path": AGUI_PATH if AGUI_AVAILABLE else None},
        "graceful_cancel": run_control.CANCEL_SUPPORTED,
        "hitl": {**approval_policy.describe(), **policy.describe()},
        "offline_pilot": using_mock_llm(),
        "github": {"server_token": read_token() is not None, "server_token_writes": write_token() is not None},
        "rbac": {"roles": sorted(_allowed_roles()), "role_switcher": _role_switch_enabled()},
    }


@asynccontextmanager
async def lifespan(app: FastAPI):
    mcp_tools = await load_mcp_tools()
    async with AsyncExitStack() as stack:
        mode = persistence.persistence_mode()
        if mode == "postgres":
            database_url = persistence.database_url()
            if not database_url:
                raise RuntimeError("Postgres persistence requires DATABASE_URL or POSTGRES_URL.")
            if auto_setup_enabled():
                await asyncio.to_thread(ensure_runbook_schema, database_url)
            if os.getenv("DB_AUTO_SETUP", "true").strip().lower() not in {"0", "false", "no"}:
                try:
                    await asyncio.to_thread(ensure_telemetry_schema, database_url)
                except Exception as exc:
                    logger.warning("Mission telemetry schema setup failed (%s)", type(exc).__name__)
            saver, store = await stack.enter_async_context(
                persistence.open_postgres(database_url, index=index_config()))
        elif mode == "sqlite":
            from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

            checkpoint_db = os.getenv("CHECKPOINT_DB")
            if not checkpoint_db:
                raise RuntimeError("SQLite persistence requires CHECKPOINT_DB.")
            saver = await stack.enter_async_context(AsyncSqliteSaver.from_conn_string(checkpoint_db))
            store = build_store()
        else:
            logger.info("Using in-memory MemorySaver (set DATABASE_URL or CHECKPOINT_DB for durability)")
            saver, store = MemorySaver(), build_store()
        app.state.store = store
        app.state.capabilities = _capabilities(store, mcp_tools)
        app.state.graph = M.build_steward_agent(checkpointer=saver, store=store, extra_tools=mcp_tools)
        agui_bind_persistence(saver, store, extra_tools=mcp_tools)
        yield


app = FastAPI(title="OpsSteward", lifespan=lifespan)
mount_agui(app)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[o.strip() for o in os.getenv("CORS_ORIGINS", "*").split(",")],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
# Model settings (X-LLM-*) and the GitHub token (X-GitHub-Token) chosen in the
# UI are scoped to each request and never stored.
app.add_middleware(ClientModelConfigMiddleware)
app.add_middleware(GitHubTokenMiddleware)
app.add_middleware(UserRoleMiddleware)


@app.exception_handler(GitHubError)
async def _github_error(_request: Request, exc: GitHubError):
    return JSONResponse(status_code=400, content={"detail": f"GitHub: {scrub_token(str(exc))}"})


@app.exception_handler(ClientModelConfigError)
async def _client_model_error(_request: Request, exc: ClientModelConfigError):
    return JSONResponse(status_code=400, content={"detail": f"Model settings: {exc}"})


# --- Request models ---------------------------------------------------------
class MissionStart(BaseModel):
    repo: str = SAMPLE_REPO_NAME  # owner/name or a github.com URL
    goal: str
    mission_id: Optional[str] = None
    user_id: Optional[str] = None
    autonomy: str = Field("careful", pattern="^(observe|careful|balanced|autopilot)$")


class Decisions(BaseModel):
    # {interrupt_id: {"type": "approve"} | {"type": "edit", "edited_action": {...}} |
    #                {"type": "reject", "message": "…"} | {"type": "respond", "message": "…"}
    #                | "<answer to a question>"}
    decisions: dict[str, Any]


class FollowUp(BaseModel):
    message: str


class Fork(BaseModel):
    checkpoint_id: str


class Cancel(BaseModel):
    reason: str = "paused by user"


# --- Helpers ----------------------------------------------------------------
def _sse(generator) -> StreamingResponse:
    async def body():
        async for chunk in generator:
            yield f"data: {json.dumps(chunk)}\n\n"

    return StreamingResponse(body(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "Connection": "keep-alive"})


def _config(thread_id: str) -> dict:
    return {"configurable": {"thread_id": thread_id}}


async def _require_thread(graph, thread_id: str):
    state = await graph.aget_state(_config(thread_id))
    if state.values:
        return state
    hint = (" This server keeps state in memory, so a restart — or another serverless instance — loses "
            "missions. Set DATABASE_URL (Postgres) for durable state."
            if persistence.persistence_mode() == "memory" else "")
    raise HTTPException(status_code=404, detail=f"Mission '{thread_id}' not found.{hint}")


def _memory_key(user_id: Optional[str], repo: Optional[str]) -> Optional[str]:
    """Memories are per visitor *and* per repository."""
    return f"{user_id}@{repo}" if user_id and repo else None


def _new_telemetry(thread_id: str, mission_id: Optional[str]) -> MissionTelemetryCallback:
    try:
        model = resolve_model_config().get("model") or ("mock" if using_mock_llm() else None)
    except Exception:
        model = "mock" if using_mock_llm() else None
    return MissionTelemetryCallback(thread_id, mission_id=mission_id, model_used=model)


async def _with_memory(request: Request, memory_key: Optional[str], stream, mission_title: str,
                      telemetry: MissionTelemetryCallback | None = None):
    """Pass through stream events, persist the outcome, and record per-run telemetry."""
    completed = False
    record = None
    stored = False
    try:
        async for event in stream:
            if telemetry is not None and event.get("type") == "state":
                telemetry.set_message_count(event.get("message_count"))
            if event.get("type") == "report" and memory_key:
                summary = (event["report"] or {}).get("summary", "")
                if summary:
                    await save_user_memory(request.app.state.store, memory_key, f"{mission_title}: {summary}")
            yield event
        completed = True
    finally:
        if telemetry is not None:
            record = telemetry.as_record()
            stored = await asyncio.to_thread(save_run, persistence.database_url(), record)
    if completed and record is not None:
        client_record = {**record, "started_at": record["started_at"].isoformat(),
                         "finished_at": record["finished_at"].isoformat(), "available": stored}
        yield {"type": "metrics", "metrics": client_record}


# --- Meta -------------------------------------------------------------------
@app.get("/health")
async def health():
    return {"status": "ok"}


@app.get("/capabilities")
async def capabilities(request: Request):
    return getattr(request.app.state, "capabilities", {})


@app.get("/model/providers")
async def model_providers():
    return {"providers": client_model.public_providers(), "policy": client_model.policy(),
            "server_default": model_status()}


@app.post("/model/test")
async def model_test():
    """Check the model in the request's X-LLM-* headers. Never returns the key."""
    override = client_model.get_override()
    label = (override or {}).get("model") or model_status().get("name")
    started = time.perf_counter()
    try:
        reply = await asyncio.wait_for(get_llm().ainvoke("Reply with the single word: OK"), timeout=30)
        sample = (text_of(getattr(reply, "content", reply)) or "").strip()[:80]
        return {"ok": True, "model": label, "latency_ms": int((time.perf_counter() - started) * 1000),
                "sample": sample}
    except asyncio.TimeoutError:
        error = "Timed out after 30s."
    except Exception as exc:
        error = scrub(f"{type(exc).__name__}: {exc}")[:500]
    return {"ok": False, "model": label, "latency_ms": int((time.perf_counter() - started) * 1000), "error": error}


# --- Missions ---------------------------------------------------------------
@app.get("/repos/inspect")
async def repo_inspect(repo: str, request: Request, user_id: Optional[str] = None):
    """Validate a repo slug/URL, load its board, and say what the visitor can do."""
    slug = normalize_ticket_ref(repo)
    if not slug:
        raise HTTPException(status_code=400, detail="Enter a GitHub repo as owner/name or a Jira project as jira:KEY.")
    board = await asyncio.to_thread(backend_for(slug).load_board)
    memory = await load_user_memory(request.app.state.store, _memory_key(user_id, slug), limit=8)
    jira_board = board.get("provider") == "jira"
    return {
        "repo": board["repo"], "labels": board["labels"], "issues": board["issues"], "pulls": board["pulls"],
        "mode": board["mode"], "can_write": board["can_write"], "rate": board.get("rate", {}),
        "token": "server" if jira_board and JiraAdapter.configured() else
                 "user" if request.headers.get("x-github-token") else ("server" if read_token() else None),
        "memories": [m[2:] for m in memory.splitlines() if m.startswith("- ")],
    }


@app.get("/repos/mine")
async def repos_mine():
    """Repositories the visitor's own GitHub token can access (for the picker)."""
    repos = await asyncio.to_thread(list_user_repos)
    return {"repos": repos, "count": len(repos)}


@app.get("/missions")
async def missions():
    """The gallery: starter missions, connector availability, and sample repo."""
    available_missions = []
    jira_ready = JiraAdapter.configured()
    for mission in catalog.MISSIONS:
        item = dict(mission)
        if item.get("connector") == "jira":
            item["available"] = jira_ready
        available_missions.append(item)
    return {"missions": available_missions, "sample_repo": SAMPLE_REPO_NAME,
            "offline_pilot": using_mock_llm(), "connectors": {"jira": {"configured": jira_ready}}}


@app.get("/missions/graph")
async def graph_topology(request: Request):
    """The LangGraph topology (nodes, edges, tool bindings) for the execution visualizer.

    Read from the compiled graph itself, so the canvas never hardcodes the
    workflow structure — middleware, tools and MCP bindings included.
    """
    graph = request.app.state.graph
    mcp = set(((getattr(request.app.state, "capabilities", {}) or {}).get("mcp") or {}).get("tools") or [])
    return M.graph_topology(graph, mcp)


@app.post("/missions/start")
async def mission_start(data: MissionStart, request: Request):
    graph = request.app.state.graph
    thread_id = str(uuid.uuid4())
    goal = data.goal.strip()
    if not goal:
        raise HTTPException(status_code=400, detail="Tell me what to do.")
    mission_id = data.mission_id or catalog.mission_for_goal(goal)
    mission = catalog.MISSIONS_BY_ID.get(mission_id or "")
    if mission and mission.get("connector") == "jira":
        if not JiraAdapter.configured():
            raise HTTPException(status_code=400, detail="Configure Jira Cloud credentials and JIRA_PROJECT_KEY before starting this mission.")
        slug = normalize_ticket_ref(f"jira:{os.getenv('JIRA_PROJECT_KEY', '')}")
    else:
        slug = normalize_ticket_ref(data.repo)
    if not slug:
        raise HTTPException(status_code=400, detail="Enter a GitHub repo as owner/name or configure a Jira project.")
    telemetry = _new_telemetry(thread_id, mission_id)
    retrieval_started = time.perf_counter()
    board = await asyncio.to_thread(backend_for(slug).load_board)
    telemetry.add_retrieval_ms((time.perf_counter() - retrieval_started) * 1000)
    autonomy = data.autonomy
    if board["mode"] == "live" and not board["can_write"]:
        autonomy = "observe"  # nothing can execute without a provider write credential
    title = (mission["title"] if mission else "") or goal[:60]
    key = _memory_key(data.user_id, slug)
    retrieval_started = time.perf_counter()
    memory = await load_user_memory(request.app.state.store, key, query=goal)
    telemetry.add_retrieval_ms((time.perf_counter() - retrieval_started) * 1000)
    inputs = M.start_input(goal, mission_id, board, autonomy, memory, user_id=key)

    async def gen():
        yield {"type": "thread", "thread_id": thread_id, "mission_id": mission_id, "title": title, "repo": slug,
               "mode": board["mode"], "can_write": board["can_write"], "autonomy": autonomy}
        stream = M.stream_mission(graph, thread_id, inputs, telemetry=telemetry)
        async for event in _with_memory(request, key, stream, title, telemetry):
            yield event

    return _sse(gen())


@app.post("/missions/{thread_id}/decide")
async def mission_decide(thread_id: str, data: Decisions, request: Request):
    """Answer the pending approvals / question (any subset) and resume."""
    graph = request.app.state.graph
    state = await _require_thread(graph, thread_id)
    pending = {getattr(i, "id", None) for i in state.interrupts}
    unknown = [k for k in data.decisions if k not in pending]
    if unknown or not data.decisions:
        raise HTTPException(status_code=409, detail="Those decisions don't match what the mission is waiting on. "
                                                    "Reload to see its current state.")
    values = state.values or {}
    mission = catalog.MISSIONS_BY_ID.get(values.get("mission_id") or "")
    title = (mission["title"] if mission else "") or (values.get("goal") or "")[:60]
    telemetry = _new_telemetry(thread_id, values.get("mission_id"))
    stream = M.stream_mission(graph, thread_id, M.resume_command(data.decisions), telemetry=telemetry)
    return _sse(_with_memory(request, values.get("user_id"), stream, title, telemetry))  # user_id is already the memory key


@app.post("/missions/{thread_id}/continue")
async def mission_continue(thread_id: str, data: FollowUp, request: Request):
    """A follow-up goal on the same thread, with the same world."""
    graph = request.app.state.graph
    state = await _require_thread(graph, thread_id)
    if state.next:
        raise HTTPException(status_code=409, detail="The mission is still waiting on you — decide first.")
    values = state.values or {}
    title = (data.message or "")[:60]
    mission_id = catalog.mission_for_goal(data.message)
    telemetry = _new_telemetry(thread_id, mission_id or values.get("mission_id"))
    stream = M.stream_mission(graph, thread_id, {"messages": [HumanMessage(content=data.message)], "report": None,
                                                 "goal": data.message, "mission_id": mission_id}, telemetry=telemetry)
    return _sse(_with_memory(request, values.get("user_id"), stream, title, telemetry))


@app.post("/missions/{thread_id}/fork")
async def mission_fork(thread_id: str, data: Fork, request: Request):
    """Rewind to a decision point and branch: the approvals come back for new answers."""
    graph = request.app.state.graph
    state = await _require_thread(graph, thread_id)
    try:
        new_config = await M.fork(graph, thread_id, data.checkpoint_id)
    except Exception as exc:
        raise HTTPException(status_code=404, detail=scrub(f"Can't fork there: {exc}")) from None
    values = state.values or {}
    telemetry = _new_telemetry(thread_id, values.get("mission_id"))
    title = (values.get("goal") or "")[:60]
    stream = M.stream_mission(graph, thread_id, None, new_config, telemetry=telemetry)
    return _sse(_with_memory(request, None, stream, title, telemetry))


@app.post("/missions/{thread_id}/cancel")
async def mission_cancel(thread_id: str, data: Cancel):
    if not run_control.CANCEL_SUPPORTED:
        raise HTTPException(status_code=501, detail="Graceful cancel needs LangGraph >= 1.2.")
    return {"requested": run_control.request_cancel(thread_id, data.reason)}


@app.get("/missions/{thread_id}")
async def mission_state(thread_id: str, request: Request):
    graph = request.app.state.graph
    await _require_thread(graph, thread_id)
    return await M.snapshot(graph, _config(thread_id))


@app.get("/missions/{thread_id}/metrics")
async def mission_metrics(thread_id: str, request: Request):
    """Per-invocation latency, token, cost-estimate, and fallback telemetry."""
    await _require_thread(request.app.state.graph, thread_id)
    database_url = persistence.database_url()
    runs = await asyncio.to_thread(runs_for_thread, database_url, thread_id)
    return {"available": bool(database_url), "runs": runs}


@app.get("/missions/{thread_id}/timeline")
async def mission_timeline(thread_id: str, request: Request):
    """The feed as events, rebuilt from the thread's messages (for reloads)."""
    graph = request.app.state.graph
    state = await _require_thread(graph, thread_id)
    events: list[dict] = []
    messages = (state.values or {}).get("messages", [])
    for message_index, m in enumerate(messages):
        if isinstance(m, HumanMessage):
            events.append({"type": "goal", "content": text_of(m.content), "message_index": message_index})
        elif isinstance(m, AIMessage):
            if text_of(m.content):
                events.append({"type": "narration", "content": text_of(m.content), "message_index": message_index})
            if m.tool_calls:
                events.append({"type": "tool_calls", "message_index": message_index,
                               "calls": [{"id": tc["id"], "name": tc["name"], "args": tc["args"]} for tc in m.tool_calls]})
        elif isinstance(m, ToolMessage):
            text = text_of(m.content)
            events.append({"type": "tool_result", "id": m.tool_call_id, "name": m.name, "content": text[:2000],
                           "status": M.result_status(text), "message_index": message_index})
    return {"events": events}


@app.get("/missions/{thread_id}/history")
async def mission_history(thread_id: str, request: Request):
    graph = request.app.state.graph
    await _require_thread(graph, thread_id)
    return {"decision_points": await M.decision_points(graph, thread_id)}


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=int(os.getenv("PORT", "8000")))
