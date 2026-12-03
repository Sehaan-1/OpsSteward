"""The OpsSteward agent: ``create_agent`` + the repo board in state + HITL.

Middleware, outermost first: the browser-chosen model, the offline pilot (when
the model is the mock), guardrails, the power-pack, and
``HumanInTheLoopMiddleware`` with the per-call policy from :mod:`steward.policy`.

State carries ``world`` (the board, reduced by :func:`world_reducer`), the
``autonomy`` level and the final ``report`` — all checkpointed, so a mission
can be paused for days, resumed on another instance, forked or rewound.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from pathlib import Path
from typing import Annotated, Any, AsyncIterator, Iterable, Optional

from dotenv import load_dotenv
from langchain.agents import AgentState, create_agent
from langchain.agents.middleware import AgentMiddleware, HumanInTheLoopMiddleware
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langgraph.types import Command
from typing_extensions import NotRequired

import run_control
from client_model import ClientModelMiddleware, scrub
from guardrails import GuardrailMiddleware
from llm import MockChatModel, get_llm, text_of
from middleware_pack import build_middleware_pack
from steward import catalog, policy
from steward.fixture import SAMPLE_REPO_NAME
from steward.github import GitHubError
from steward.tickets import normalize_ticket_ref, ticket_adapter_for as backend_for
from steward.pilot import StewardPilot
from steward.tools import ALL_TOOLS
from steward.world import world_reducer

logger = logging.getLogger(__name__)
_BACKEND_ENV = Path(__file__).resolve().parents[1] / ".env"

SYSTEM_PROMPT = """You are OpsSteward: an agent for GitHub repositories and business-ops ticket queues. You triage issues, review pull requests, sweep stale threads, draft releases, welcome contributors, and handle Jira Support/Ops tickets — while asking before any public or operational change.

How to work:
- Start by reading what you need: list_issues / list_pulls (the board is already loaded), read_issue for threads, \
read_file for README, CONTRIBUTING and code, search_runbooks for role-authorized runbook guidance, find_similar for duplicates, read_pull for diffs. Call several at once.
- Act with the acting tools: add_labels, comment, close_issue, retitle, create_issue, assign, request_reviewers, \
merge_pull, jira_set_priority. For Jira Support/Ops missions, inspect due dates and priority, search_runbooks, and only propose ticket changes grounded in the ticket and runbook. Only use labels that exist on the board unless a new one is clearly needed. Comments are public: be \
warm, specific and brief; cite files or lines when you answer from the code; preserve [S#] runbook citations when acting on runbook guidance; never promise timelines.
- Some actions pause for the maintainer's approval; they may approve, edit, reject with a reason, or reply. \
If rejected, do not retry the same action — adjust or move on.
- Use ask_user only for a decision you can't make from the repository.
- Keep each message to one or two short sentences before your tool calls. No markdown headers.
- When the goal is done (or blocked), call finish_mission exactly once, then reply with one closing sentence.
- Respect what you remember about this repository's conventions."""


class StewardState(AgentState):
    world: NotRequired[Annotated[dict, world_reducer]]
    autonomy: NotRequired[str]  # observe | careful | balanced | autopilot
    report: NotRequired[dict]
    mission_id: NotRequired[Optional[str]]
    goal: NotRequired[str]
    user_id: NotRequired[Optional[str]]
    repo: NotRequired[str]


class PilotMiddleware(AgentMiddleware):
    """Replace the offline mock model with the scripted mission pilot."""

    def _swap(self, request):
        if isinstance(request.model, MockChatModel):
            board = (request.state or {}).get("world") or {}
            maintainer = (board.get("repo") or {}).get("maintainer")
            return request.override(model=StewardPilot(maintainer=maintainer))
        return request

    def wrap_model_call(self, request, handler):
        return handler(self._swap(request))

    async def awrap_model_call(self, request, handler):
        return await handler(self._swap(request))


class InitializeBoardMiddleware(AgentMiddleware):
    """Initialize an unseeded AG-UI thread, without resetting an existing board."""

    @staticmethod
    def _repo(state: dict) -> str:
        repo = state.get("repo") or SAMPLE_REPO_NAME
        slug = normalize_ticket_ref(repo) if isinstance(repo, str) else None
        if not slug:
            raise GitHubError("Enter a GitHub repo as owner/name or a Jira project as jira:KEY.")
        return slug

    @staticmethod
    def _needs_board(state: dict) -> bool:
        return not ((state.get("world") or {}).get("repo") or {}).get("full_name")

    @staticmethod
    def _update(state: dict, board: dict) -> dict:
        goal = next((text_of(m.content) for m in reversed(state.get("messages") or [])
                     if isinstance(m, HumanMessage)), "")
        autonomy = state.get("autonomy") or "careful"
        if autonomy not in policy.AUTONOMY_LEVELS:
            raise ValueError("Invalid autonomy level.")
        if board.get("mode") == "live" and not board.get("can_write"):
            autonomy = "observe"
        seeded = start_input(goal, state.get("mission_id") or catalog.mission_for_goal(goal), board, autonomy, "",
                             user_id=state.get("user_id"))
        # AG-UI already supplied the user's message; do not duplicate it or
        # append a system message after it (some model providers reject that).
        seeded.pop("messages")
        return seeded

    @staticmethod
    def _with_context(request):
        state = request.state or {}
        board = state.get("world") or {}
        if not (board.get("repo") or {}).get("full_name"):
            return request
        context = start_input("", None, board, state.get("autonomy") or "careful", "")["messages"][0].content
        original = text_of(request.system_message.content) if request.system_message else ""
        return request.override(system_message=SystemMessage(content=f"{original}\n\n{context}"))

    def wrap_model_call(self, request, handler):
        return handler(self._with_context(request))

    async def awrap_model_call(self, request, handler):
        return await handler(self._with_context(request))

    def before_agent(self, state, runtime):
        if not self._needs_board(state):
            return None
        return self._update(state, backend_for(self._repo(state)).load_board())

    async def abefore_agent(self, state, runtime):
        if not self._needs_board(state):
            return None
        board = await asyncio.to_thread(backend_for(self._repo(state)).load_board)
        return self._update(state, board)


def build_steward_agent(checkpointer: Any | None = None, store: Any | None = None,
                        extra_tools: Optional[list] = None, initialize_board: bool = False):
    """Build the graph; extra tools are gated and AG-UI can opt into board initialization."""
    # LangGraph CLI imports the graph without going through main.py. A local
    # backend/.env is optional, and never overrides the process environment.
    load_dotenv(_BACKEND_ENV, override=False)
    model = get_llm()
    extra_tools = list(extra_tools or [])
    hitl = HumanInTheLoopMiddleware(
        interrupt_on=policy.build_interrupt_on([t.name for t in extra_tools]),
        description_prefix="OpsSteward wants to act on the repository and needs your approval",
        interrupt_mode="per_call",
    )
    middleware: list = ([InitializeBoardMiddleware()] if initialize_board else []) + [ClientModelMiddleware(), PilotMiddleware()]
    guardrail = GuardrailMiddleware.from_env()
    if guardrail is not None:
        middleware.append(guardrail)
    middleware.extend(build_middleware_pack(model)[0])
    middleware.append(hitl)
    return create_agent(
        model,
        tools=ALL_TOOLS + extra_tools,
        system_prompt=SYSTEM_PROMPT,
        middleware=middleware,
        state_schema=StewardState,
        checkpointer=checkpointer,
        store=store,
    )


def langgraph_agent():
    """Zero-argument entry point for the LangGraph development server."""
    return build_steward_agent(initialize_board=True)


# --- Topology for the execution visualizer -----------------------------------
def _classify_node(node_id: str, has_tools: bool) -> tuple[str, str]:
    """Kind + short label for a compiled-graph node, derived from its data.

    Deliberately structural (not workflow-specific): the ``create_agent``
    engine names its nodes ``model`` and ``tools``, middleware nodes are
    ``<Middleware>.<hook>``, and the tool executor exposes ``_tools_by_name``.
    """
    if node_id == "__start__":
        return "entry", "Start"
    if node_id == "__end__":
        return "exit", "End"
    if has_tools:
        return "tools", "Tools"
    if "." in node_id:
        base, _, hook = node_id.partition(".")
        short = base[: -len("Middleware")] if base.endswith("Middleware") else base
        if "HumanInTheLoop" in base:
            return "approval", "Approval gate"
        return "middleware", short
    if node_id in ("model", "agent"):
        return "agent", "Agent"
    return "custom", node_id


def _node_tools_by_name(node: Any) -> dict:
    data = getattr(node, "data", None)
    found = data.get("_tools_by_name") if isinstance(data, dict) else getattr(data, "_tools_by_name", None)
    return found if isinstance(found, dict) else {}


def graph_topology(graph, mcp_tools: Optional[Iterable[str]] = None) -> dict:
    """The compiled graph as the visualizer needs it: nodes, edges, tool bindings.

    Everything the canvas renders comes from here — the frontend never
    hardcodes the workflow structure. ``nodes[].tools`` are names into the
    top-level ``tools`` catalog, which flags each tool as gated (pauses for
    approval) or free, and marks MCP-provided tools.
    """
    compiled = graph.get_graph()
    mcp = {str(t) for t in (mcp_tools or ())}
    acting = set(policy.ACTING_TOOLS)
    reading = set(policy.READ_TOOLS)

    executor: dict = {}
    for node in compiled.nodes.values():
        executor = _node_tools_by_name(node)
        if executor:
            break

    def tool_def(name: str, tool: Any) -> dict:
        description = (getattr(tool, "description", "") or "").strip().splitlines()
        first = (description[0] if description else "").strip()
        gated = name in acting or name in mcp or name not in reading
        return {"name": name, "description": first[:160], "gated": gated,
                "source": "mcp" if name in mcp else "builtin"}

    catalog = {name: tool_def(name, tool) for name, tool in executor.items()}
    nodes = []
    for node_id, node in compiled.nodes.items():
        kind, label = _classify_node(node_id, bool(_node_tools_by_name(node)))
        phase = (node_id.partition(".")[2] or None) if "." in node_id else None
        bound = list(executor) if kind in ("tools", "agent") else []
        nodes.append({"id": node_id, "label": label, "kind": kind, "phase": phase, "tools": bound})
    edges = [{"source": e.source, "target": e.target, "conditional": bool(e.conditional)}
             for e in compiled.edges]
    return {"nodes": nodes, "edges": edges, "tools": list(catalog.values()),
            "mcp": {"enabled": bool(mcp), "tools": sorted(mcp & set(catalog))}}


EDIT_NOTICE_PREFIX = "Note: a human reviewer replaced this tool call"


def result_status(text: str) -> str:
    """How a tool result came about: ran as asked, ran edited, or was rejected."""
    if text.startswith("User rejected"):
        return "rejected"
    if text.startswith(EDIT_NOTICE_PREFIX):
        return "edited"
    return "ok"


# --- Interrupts → UI ---------------------------------------------------------
_RUNBOOK_CITATION = re.compile(r"^\[S(?P<id>\d+)\]\s+(?P<title>.+?)\s+—\s+(?P<source>.+)$", re.MULTILINE)


def _runbook_citations(messages: Any) -> list[dict[str, str]]:
    """Recover cited runbook metadata from this mission's search tool results."""
    messages = list(messages or [])
    last_goal = max((i for i, message in enumerate(messages) if isinstance(message, HumanMessage)), default=-1)
    citations: dict[str, dict[str, str]] = {}
    for message in messages[last_goal + 1:]:
        if not isinstance(message, ToolMessage) or getattr(message, "name", None) != "search_runbooks":
            continue
        for match in _RUNBOOK_CITATION.finditer(text_of(message.content)):
            citation = match.groupdict()
            citations[citation["id"]] = citation
    return sorted(citations.values(), key=lambda citation: int(citation["id"]))


def pending_from(interrupts: Any, messages: Any = None) -> dict:
    """Normalise pending interrupts: tool approvals (with risk/citations) and questions."""
    citations = _runbook_citations(messages)
    approvals, question = [], None
    for intr in interrupts or []:
        value = getattr(intr, "value", intr)
        if not isinstance(value, dict):
            continue
        if value.get("type") == "tool_approval":
            approvals.append({
                "interrupt_id": getattr(intr, "id", None),
                "tool_call_id": value.get("tool_call_id"),
                "name": value.get("name"),
                "args": value.get("args", {}),
                "description": value.get("description", ""),
                "allowed": policy.ALLOWED,
                "response_schema": getattr(intr, "response_schema", None),
                "risk": policy.assessment_for(value.get("tool_call_id")),
                "citations": citations,
            })
        elif value.get("type") == "question":
            question = {"interrupt_id": getattr(intr, "id", None), "question": value.get("question"),
                        "options": value.get("options") or []}
    return {"approvals": approvals, "question": question}


async def snapshot(graph, config: dict) -> dict:
    """The thread's state as the UI wants it."""
    state = await graph.aget_state(config)
    values = state.values or {}
    messages = values.get("messages", [])
    pending = pending_from(state.interrupts, messages)
    last_ai = next((m for m in reversed(messages) if isinstance(m, AIMessage) and not m.tool_calls), None)
    status = ("awaiting_approval" if pending["approvals"] else "awaiting_answer" if pending["question"]
              else "running" if state.next else "completed" if values.get("report") else "idle")
    return {
        "type": "state",
        "status": status,
        "requires_input": bool(state.next),
        "pending": pending,
        "world": values.get("world") or {},
        "report": values.get("report"),
        "autonomy": values.get("autonomy", "careful"),
        "goal": values.get("goal"),
        "mission_id": values.get("mission_id"),
        "repo": values.get("repo"),
        "closing": text_of(last_ai.content) if last_ai else "",
        "checkpoint_id": state.config.get("configurable", {}).get("checkpoint_id"),
        "step": state.metadata.get("step") if state.metadata else None,
        "message_count": len(messages),
    }


def start_input(goal: str, mission_id: Optional[str], board: dict, autonomy: str, memory: str,
                user_id: Optional[str] = None) -> dict:
    messages: list[BaseMessage] = []
    repo = board.get("repo", {})
    context = (f"Repository: {repo.get('full_name')} — {repo.get('description') or ''}\n"
               f"Default branch: {repo.get('default_branch')}. Labels available: "
               f"{', '.join(label['name'] for label in board.get('labels', [])) or 'none'}.\n"
               f"Board: {len(board.get('issues', []))} open issues, {len(board.get('pulls', []))} open pull requests "
               f"({'live repository' if board.get('mode') == 'live' else 'sample repository'}; "
               f"{'write access' if board.get('can_write') else 'read-only: actions will be recorded as proposals'}).")
    if memory:
        context += f"\n\nWhat you remember about this repository:\n{memory}"
    messages.append(SystemMessage(content=context))
    messages.append(HumanMessage(content=goal))
    return {
        "messages": messages,
        "world": {"reset": {**board, "ledger": []}},
        "autonomy": autonomy,
        "mission_id": mission_id,
        "goal": goal,
        "user_id": user_id,
        "repo": repo.get("full_name"),
    }


def resume_command(decisions: dict[str, Any]) -> Command:
    """``{interrupt_id: decision}`` — approvals and question answers alike."""
    return Command(resume=decisions)


def _epoch_ms() -> int:
    return int(time.time() * 1000)


def _interrupt_event(intr: Any, node: str, epoch: int) -> Optional[dict]:
    """Normalise a LangGraph interrupt into a flat SSE event for the visualizer.

    ``HumanInTheLoopMiddleware`` pauses inside a ``tools`` task and ``ask_user``
    pauses inside its own tool call; both surface here as task-result
    interrupts with a typed ``value`` (``tool_approval`` or ``question``).
    """
    if isinstance(intr, dict):
        value, interrupt_id = intr.get("value", intr), intr.get("id")
    else:
        value, interrupt_id = getattr(intr, "value", intr), getattr(intr, "id", None)
    if not isinstance(value, dict):
        return None
    return {"type": "interrupt", "node": node, "ts": epoch, "interrupt_id": interrupt_id,
            "kind": value.get("type"), "action": value.get("name"), "payload": value.get("args") or {},
            "tool_call_id": value.get("tool_call_id"), "question": value.get("question")}


async def stream_mission(graph, thread_id: str, command_input, config: Optional[dict] = None,
                         telemetry: Any = None) -> AsyncIterator[dict]:
    """Run or resume a mission and stream rich events, then a closing ``state``.

    Alongside the feed events (``token``, ``tool_calls``, ``tool_result``,
    ``world_ops``, ``report`` …) the stream carries the node lifecycle the
    execution visualizer renders: ``node_start`` / ``node_end`` (with
    ``duration_ms``) from LangGraph's ``tasks`` mode, one ``interrupt`` per
    paused approval or question, and a closing ``done`` with ``total_ms``.
    """
    config = dict(config or {"configurable": {"thread_id": thread_id}})
    if telemetry is not None:
        callbacks = config.get("callbacks")
        if callbacks is None:
            config["callbacks"] = [telemetry]
        elif isinstance(callbacks, list):
            config["callbacks"] = [*callbacks, telemetry]
        else:
            config["callbacks"] = [callbacks, telemetry]
    control = run_control.new_control(thread_id)
    cancelled = False
    started_perf = time.perf_counter()
    # Node lifecycle bookkeeping for the visualizer: node -> (running tasks,
    # first start epoch ms, first start perf). A node with several parallel
    # tasks (one per tool call) lights up once and reports one duration.
    live_nodes: dict[str, tuple[int, int, float]] = {}
    interrupted_phase: dict[str, bool] = {}
    try:
        stream_options = {"control": control} if control is not None else {}
        async for mode, data in graph.astream(command_input, config=config,
                                              stream_mode=["updates", "messages", "custom", "tasks"],
                                              **stream_options):
            if mode == "custom":
                event = data if isinstance(data, dict) else {"message": str(data)}
                event.setdefault("type", "progress")
                yield event
            elif mode == "messages":
                chunk, meta = data
                if isinstance(chunk, ToolMessage):
                    continue
                token = text_of(getattr(chunk, "content", None))
                if token and meta.get("langgraph_node") == "model":
                    yield {"type": "token", "content": token}
            elif mode == "tasks" and isinstance(data, dict):
                name = data.get("name")
                if not name:
                    continue
                epoch = _epoch_ms()
                is_result = "result" in data or "error" in data or "interrupts" in data
                if not is_result:
                    # Task start — real time, so the canvas pulses while the
                    # node (often the LLM) is still running.
                    count, start_epoch, start_perf = live_nodes.get(name, (0, epoch, time.perf_counter()))
                    if count == 0:
                        live_nodes[name] = (1, epoch, time.perf_counter())
                        interrupted_phase[name] = False
                        yield {"type": "node_start", "node": name, "ts": epoch}
                    else:
                        live_nodes[name] = (count + 1, start_epoch, start_perf)
                    continue
                # Task result — may carry the interrupts that paused the run.
                count, start_epoch, start_perf = live_nodes.get(name, (0, epoch, time.perf_counter()))
                count = max(0, count - 1)
                interrupts = list(data.get("interrupts") or [])
                if interrupts:
                    interrupted_phase[name] = True
                for intr in interrupts:
                    normalized = _interrupt_event(intr, name, epoch)
                    if normalized is not None:
                        yield normalized
                if count:
                    live_nodes[name] = (count, start_epoch, start_perf)
                    continue
                live_nodes.pop(name, None)
                error = data.get("error")
                end = {"type": "node_end", "node": name, "ts": epoch,
                       "duration_ms": max(0, int((time.perf_counter() - start_perf) * 1000)),
                       "interrupted": bool(interrupted_phase.pop(name, False))}
                if error is not None:
                    end["error"] = scrub(f"{type(error).__name__}: {error}")[:300]
                yield end
            elif mode == "updates" and isinstance(data, dict):
                for node, update in data.items():
                    if node == "__interrupt__":
                        continue
                    if not isinstance(update, dict):
                        continue
                    for m in update.get("messages") or []:
                        if isinstance(m, AIMessage) and m.tool_calls:
                            yield {"type": "tool_calls", "node": node, "ts": _epoch_ms(), "calls": [
                                {"id": tc["id"], "name": tc["name"], "args": tc["args"]} for tc in m.tool_calls]}
                        elif isinstance(m, ToolMessage):
                            text = text_of(m.content)
                            yield {"type": "tool_result", "id": m.tool_call_id, "name": m.name,
                                   "content": text[:2000], "status": result_status(text),
                                   "node": node, "ts": _epoch_ms()}
                    if (update.get("world") or {}).get("ops"):
                        yield {"type": "world_ops", "ops": update["world"]["ops"]}
                    if update.get("report"):
                        yield {"type": "report", "report": update["report"]}
    except run_control.GraphDrained:
        cancelled = True
        yield {"type": "cancelled", "message": "Mission paused — everything so far is saved."}
    except Exception as exc:  # surfaced to the UI, key scrubbed
        logger.exception("Steward stream error")
        yield {"type": "error", "content": scrub(f"{type(exc).__name__}: {exc}")}
        return
    finally:
        run_control.release(thread_id)
    # Always read the thread head: a fork's config pins an older checkpoint.
    final = await snapshot(graph, {"configurable": {"thread_id": thread_id}})
    if cancelled:
        final["status"] = "paused"
    yield final
    yield {"type": "done", "thread_id": thread_id,
           "total_ms": max(0, int((time.perf_counter() - started_perf) * 1000))}


def new_branch_config(thread_id: str, checkpoint_id: str) -> dict:
    return {"configurable": {"thread_id": thread_id, "checkpoint_ns": "", "checkpoint_id": checkpoint_id}}


async def fork(graph, thread_id: str, checkpoint_id: str) -> dict:
    """Branch the thread from a decision point; the pending approvals come back.

    ``aupdate_state`` at an old checkpoint creates a new child checkpoint (a
    branch) instead of overwriting history; resuming from it re-runs the gated
    tools, which raise their interrupts again — now with your new answers.
    """
    return await graph.aupdate_state(new_branch_config(thread_id, checkpoint_id), {"messages": []}, as_node="model")


async def decision_points(graph, thread_id: str) -> list[dict]:
    """Checkpoints where the mission was waiting on you — the time-travel scrubber."""
    points = []
    async for state in graph.aget_state_history({"configurable": {"thread_id": thread_id}}):
        pending = pending_from(state.interrupts, (state.values or {}).get("messages", []))
        if not pending["approvals"] and not pending["question"]:
            continue
        world = (state.values or {}).get("world") or {}
        points.append({
            "checkpoint_id": state.config["configurable"]["checkpoint_id"],
            "step": (state.metadata or {}).get("step"),
            "created_at": state.created_at,
            "approvals": [{"name": a["name"], "args": a["args"]} for a in pending["approvals"]],
            "question": pending["question"]["question"] if pending["question"] else None,
            "ledger_len": len(world.get("ledger") or []),
        })
    points.reverse()
    return points
