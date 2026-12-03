"""The execution visualizer's contract: the topology endpoint and the node
lifecycle events (``node_start`` / ``node_end`` / ``interrupt`` / ``done``)
that light up the React Flow canvas over the existing mission SSE streams.

Run with: USE_MOCK_LLM=true python -m pytest -q
"""

import json
import os
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, ToolMessage

os.environ.setdefault("USE_MOCK_LLM", "true")

from main import app  # noqa: E402
from steward.agent import stream_mission  # noqa: E402
from steward.catalog import MISSIONS_BY_ID  # noqa: E402
from steward.fixture import SAMPLE_REPO_NAME  # noqa: E402
import run_control  # noqa: E402


@pytest.fixture()
def client():
    with TestClient(app) as test_client:
        yield test_client


def _sse(client, method, url, **kwargs):
    events = []
    with client.stream(method, url, **kwargs) as response:
        assert response.status_code == 200, response.read()
        for line in response.iter_lines():
            if line and line.startswith("data: "):
                events.append(json.loads(line[6:]))
    return events


def _start(client, mission_id, repo=SAMPLE_REPO_NAME, **extra):
    events = _sse(client, "POST", "/missions/start",
                  json={"repo": repo, "goal": MISSIONS_BY_ID[mission_id]["goal"], "mission_id": mission_id, **extra})
    thread = next(e for e in events if e["type"] == "thread")["thread_id"]
    return thread, events


def _state(events):
    return [e for e in events if e["type"] == "state"][-1]


# --- Topology endpoint --------------------------------------------------------
def test_topology_endpoint_describes_the_compiled_graph(client):
    data = client.get("/missions/graph").json()
    nodes = {n["id"]: n for n in data["nodes"]}
    assert {"__start__", "__end__", "model", "tools"} <= set(nodes)
    assert nodes["model"]["kind"] == "agent"
    assert nodes["tools"]["kind"] == "tools"
    assert nodes["__start__"]["kind"] == "entry" and nodes["__end__"]["kind"] == "exit"
    kinds = {n["kind"] for n in data["nodes"]}
    assert {"approval", "middleware"} <= kinds
    approval = next(n for n in data["nodes"] if n["kind"] == "approval")
    assert "HumanInTheLoop" in approval["id"] and approval["label"] == "Approval gate"
    middleware = [n for n in data["nodes"] if n["kind"] == "middleware"]
    assert middleware and all(n["phase"] for n in middleware)

    catalog = {t["name"]: t for t in data["tools"]}
    assert catalog["comment"]["gated"] is True and catalog["list_issues"]["gated"] is False
    assert catalog["merge_pull"]["source"] == "builtin"
    # Node bindings are names into the catalog; the agent and the executor bind every tool.
    assert set(nodes["tools"]["tools"]) <= set(catalog)
    assert set(nodes["model"]["tools"]) == set(catalog)
    assert all(n["tools"] == [] for n in data["nodes"] if n["kind"] not in ("tools", "agent"))

    edges = data["edges"]
    assert any(e["source"] == "__start__" for e in edges)
    assert any(e["target"] == "__end__" for e in edges)
    assert any(e["conditional"] for e in edges)
    assert all(e["source"] in nodes and e["target"] in nodes for e in edges)
    assert data["mcp"]["enabled"] is False


# --- Node lifecycle events (unit, fake graph) ---------------------------------
class _Interrupt:
    """Stands in for ``langgraph.types.Interrupt``."""

    def __init__(self, interrupt_id: str, value: dict):
        self.id = interrupt_id
        self.value = value


@pytest.mark.asyncio
async def test_stream_emits_node_lifecycle_and_interrupts(monkeypatch):
    monkeypatch.setattr(run_control, "CANCEL_SUPPORTED", False)
    monkeypatch.setattr("steward.agent.snapshot",
                        AsyncMock(return_value={"type": "state", "status": "awaiting_approval"}))

    class TasksGraph:
        async def astream(self, command_input, *, config, stream_mode, control=None):
            assert stream_mode == ["updates", "messages", "custom", "tasks"]
            yield "tasks", {"id": "t1", "name": "model", "input": {}, "triggers": ()}
            yield "tasks", {"id": "t1", "name": "model", "error": None, "result": {}, "interrupts": []}
            # Two parallel tool tasks: the node lights up once, reports once.
            yield "tasks", {"id": "t2", "name": "tools", "input": {}, "triggers": ()}
            yield "tasks", {"id": "t3", "name": "tools", "input": {}, "triggers": ()}
            yield "tasks", {"id": "t2", "name": "tools", "error": None, "result": {"messages": []},
                            "interrupts": [_Interrupt("i-1", {"type": "tool_approval", "tool_call_id": "c-1",
                                                              "name": "comment", "args": {"number": 7}})]}
            yield "tasks", {"id": "t3", "name": "tools", "error": None, "result": {}, "interrupts": []}

    events = [e async for e in stream_mission(TasksGraph(), "thr", None)]
    assert [e["type"] for e in events] == ["node_start", "node_end", "node_start",
                                           "interrupt", "node_end", "state", "done"]
    model_end = events[1]
    assert model_end["node"] == "model" and model_end["interrupted"] is False
    assert isinstance(model_end["duration_ms"], int) and model_end["duration_ms"] >= 0
    interrupt = events[3]
    assert interrupt["node"] == "tools" and interrupt["kind"] == "tool_approval"
    assert interrupt["action"] == "comment" and interrupt["payload"] == {"number": 7}
    assert interrupt["interrupt_id"] == "i-1" and interrupt["tool_call_id"] == "c-1"
    tools_end = events[4]
    assert tools_end["node"] == "tools" and tools_end["interrupted"] is True
    assert events[6]["thread_id"] == "thr" and events[6]["total_ms"] >= 0
    for start, end in ((events[0], events[1]), (events[2], events[4])):
        assert start["ts"] <= end["ts"]


@pytest.mark.asyncio
async def test_stream_reports_failed_nodes(monkeypatch):
    monkeypatch.setattr(run_control, "CANCEL_SUPPORTED", False)
    monkeypatch.setattr("steward.agent.snapshot", AsyncMock(return_value={"type": "state", "status": "idle"}))

    class BrokenGraph:
        async def astream(self, command_input, *, config, stream_mode, control=None):
            yield "tasks", {"id": "t1", "name": "model", "input": {}, "triggers": ()}
            yield "tasks", {"id": "t1", "name": "model", "error": RuntimeError("boom"),
                            "result": None, "interrupts": []}

    events = [e async for e in stream_mission(BrokenGraph(), "thr", None)]
    end = next(e for e in events if e["type"] == "node_end")
    assert end["node"] == "model" and "RuntimeError: boom" in end["error"]


@pytest.mark.asyncio
async def test_stream_attributes_tool_events_to_nodes(monkeypatch):
    monkeypatch.setattr(run_control, "CANCEL_SUPPORTED", False)
    monkeypatch.setattr("steward.agent.snapshot", AsyncMock(return_value={"type": "state", "status": "completed"}))

    class UpdateGraph:
        async def astream(self, command_input, *, config, stream_mode, control=None):
            yield "updates", {"model": {"messages": [AIMessage(
                content="", tool_calls=[{"id": "c1", "name": "comment", "args": {"number": 1}, "type": "tool_call"}])]}}
            yield "updates", {"tools": {"messages": [ToolMessage("ok", tool_call_id="c1", name="comment")]}}

    events = [e async for e in stream_mission(UpdateGraph(), "thr", None)]
    calls = next(e for e in events if e["type"] == "tool_calls")
    result = next(e for e in events if e["type"] == "tool_result")
    assert calls["node"] == "model" and isinstance(calls["ts"], int)
    assert result["node"] == "tools" and isinstance(result["ts"], int) and result["status"] == "ok"


# --- End-to-end over the real graph (offline pilot) ----------------------------
def test_mission_stream_lights_up_nodes_and_pauses_on_interrupt(client):
    thread, events = _start(client, "triage")
    starts = [e for e in events if e["type"] == "node_start"]
    ends = [e for e in events if e["type"] == "node_end"]
    assert starts and ends
    assert {"model", "tools"} <= {e["node"] for e in starts}
    for end in ends:
        assert isinstance(end["duration_ms"], int) and end["duration_ms"] >= 0
        assert isinstance(end["interrupted"], bool)
        assert any(s["node"] == end["node"] and s["ts"] <= end["ts"] for s in starts)

    interrupts = [e for e in events if e["type"] == "interrupt"]
    assert interrupts
    for intr in interrupts:
        assert intr["kind"] == "tool_approval" and intr["node"] == "tools"
        assert intr["action"] in {"add_labels", "comment", "close_issue"}
        assert isinstance(intr["payload"], dict) and intr["interrupt_id"]
    last_state = max(i for i, e in enumerate(events) if e["type"] == "state")
    assert max(i for i, e in enumerate(events) if e["type"] == "interrupt") < last_state
    assert _state(events)["status"] == "awaiting_approval"

    done = next(e for e in reversed(events) if e["type"] == "done")
    assert done["thread_id"] == thread and done["total_ms"] >= 0
    # Trace-log attribution: every tool event names its node and carries a timestamp.
    calls = [e for e in events if e["type"] == "tool_calls"]
    results = [e for e in events if e["type"] == "tool_result"]
    assert calls and all(e["node"] and isinstance(e["ts"], int) for e in calls)
    assert results and all(e["node"] and isinstance(e["ts"], int) for e in results)


def test_resume_replays_node_events_and_completes(client):
    thread, events = _start(client, "triage")
    decisions = {a["interrupt_id"]: {"type": "approve"} for a in _state(events)["pending"]["approvals"]}
    resumed = _sse(client, "POST", f"/missions/{thread}/decide", json={"decisions": decisions})
    assert _state(resumed)["status"] == "completed"
    assert any(e["type"] == "node_start" and e["node"] == "tools" for e in resumed)
    assert any(e["type"] == "node_end" and e["node"] == "tools" for e in resumed)
    done = next(e for e in reversed(resumed) if e["type"] == "done")
    assert done["thread_id"] == thread