"""End-to-end coverage for AG-UI board initialization and tool registration."""
import copy
import json
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import tool

pytest.importorskip("ag_ui_langgraph")

import agui
import main
from steward import agent as steward_agent
from steward.catalog import MISSIONS_BY_ID
from steward.fixture import SAMPLE_REPO_NAME
from steward.github import backend_for, user_token


def _input(thread, goal, state=None):
    return {"threadId": thread, "runId": "run-1", "state": state or {},
            "messages": [{"id": "msg-1", "role": "user", "content": goal}],
            "tools": [], "context": [], "forwardedProps": {}}


def _post(client, payload, headers=None):
    response = client.post("/agui", json=payload, headers={"accept": "text/event-stream", **(headers or {})})
    assert response.status_code == 200
    return [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]


def _state(client, thread):
    return client.portal.call(agui._AGENT.graph.aget_state, {"configurable": {"thread_id": thread}})


@pytest.mark.asyncio
async def test_agui_graph_proxy_attaches_and_persists_telemetry(monkeypatch):
    from langchain_core.outputs import ChatGeneration, LLMResult

    records = []
    monkeypatch.setattr(agui, "save_run", lambda database_url, record: records.append(record))
    monkeypatch.setattr(agui.persistence, "database_url", lambda: "postgresql://unused")

    class FakeGraph:
        async def astream(self, input, config=None, **kwargs):
            callback = config["callbacks"][-1]
            callback.on_llm_start({"kwargs": {"model": "gpt-4o-mini"}}, ["hello"], run_id="agui-llm")
            callback.on_llm_end(LLMResult(
                generations=[[ChatGeneration(message=AIMessage(content="hi"))]],
                llm_output={"model_name": "gpt-4o-mini", "token_usage": {"prompt_tokens": 1, "completion_tokens": 1}},
            ), run_id="agui-llm")
            yield ("updates", {})

    proxy = agui._TelemetryGraph(FakeGraph())
    async for _ in proxy.astream(
        {"messages": [HumanMessage(content=MISSIONS_BY_ID["triage"]["goal"])]},
        config={"configurable": {"thread_id": "agui-telemetry"}},
    ):
        pass
    assert len(records) == 1
    assert records[0]["thread_id"] == "agui-telemetry"
    assert records[0]["mission_id"] == "triage"
    assert records[0]["prompt_tokens"] == records[0]["completion_tokens"] == 1


def test_unseeded_agui_runs_reads_and_resumes_without_reset(monkeypatch):
    load = Mock(wraps=steward_agent.backend_for)
    monkeypatch.setattr(steward_agent, "backend_for", load)
    with TestClient(main.app) as client:
        payload = _input("agui-sample", MISSIONS_BY_ID["welcome"]["goal"])
        events = _post(client, payload)
        assert not [e for e in events if e["type"] == "RUN_ERROR"]
        state = _state(client, "agui-sample")
        assert state.values["world"]["repo"]["full_name"] == SAMPLE_REPO_NAME
        assert state.values["repo"] == SAMPLE_REPO_NAME
        assert state.values["goal"] == MISSIONS_BY_ID["welcome"]["goal"]
        assert any(isinstance(m, ToolMessage) and m.name == "list_issues" for m in state.values["messages"])
        assert not any(isinstance(m, SystemMessage) for m in state.values["messages"])
        assert len(state.interrupts) == 2
        load.assert_called_once_with(SAMPLE_REPO_NAME)

        # The same checkpointer is used when the agent graph is rebuilt.
        agui.bind_persistence(main.app.state.graph.checkpointer, main.app.state.store)
        payload["runId"] = "run-2"
        payload["forwardedProps"] = {"command": {"resume": {i.id: {"type": "approve"} for i in state.interrupts}}}
        resumed = _post(client, payload)
        assert not [e for e in resumed if e["type"] == "RUN_ERROR"]
        state = _state(client, "agui-sample")
        assert len(state.values["world"]["ledger"]) == 2
        assert state.values["world"]["repo"]["full_name"] == SAMPLE_REPO_NAME
        load.assert_called_once()


def test_agui_requested_repo_is_loaded_with_request_token_and_read_only(monkeypatch):
    board = backend_for(SAMPLE_REPO_NAME).load_board()
    board["mode"] = "live"
    board["can_write"] = False
    board["repo"]["full_name"] = "owner/repo"
    observed_tokens = []

    def load_board():
        observed_tokens.append(user_token())
        return copy.deepcopy(board)

    selector = Mock(return_value=Mock(load_board=load_board))
    monkeypatch.setattr(steward_agent, "backend_for", selector)
    with TestClient(main.app) as client:
        events = _post(client, _input("agui-live", MISSIONS_BY_ID["welcome"]["goal"],
                                      {"repo": "https://github.com/owner/repo", "autonomy": "autopilot"}),
                       {"x-github-token": "visitor-secret"})
        assert not [e for e in events if e["type"] == "RUN_ERROR"]
        state = _state(client, "agui-live")
        assert state.values["repo"] == "owner/repo"
        assert state.values["autonomy"] == "observe"
        assert observed_tokens == ["visitor-secret"]
        selector.assert_called_once_with("owner/repo")
        assert state.interrupts


def test_agui_invalid_repo_surfaces_error():
    with TestClient(main.app) as client:
        events = _post(client, _input("bad-repo", "triage", {"repo": "not a repo"}))
        errors = [e for e in events if e["type"] == "RUN_ERROR"]
        assert len(errors) == 1 and "owner/name" in errors[0]["message"]


def test_agui_includes_and_gates_mcp_tools(monkeypatch):
    from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel

    class ToolCallingModel(FakeMessagesListChatModel):
        def bind_tools(self, tools, **kwargs):
            return self

    invoked = []

    @tool
    def external_action(value: str) -> str:
        """Make an external change."""
        invoked.append(value)
        return value

    async def load_tools():
        return [external_action]

    monkeypatch.setattr(main, "load_mcp_tools", load_tools)
    monkeypatch.setattr(steward_agent, "get_llm", lambda: ToolCallingModel(responses=[
        AIMessage(content="", tool_calls=[{"name": "external_action", "args": {"value": "hello"}, "id": "mcp-call"}])
    ]))
    with TestClient(main.app) as client:
        events = _post(client, _input("agui-mcp", "Run the external action"))
        assert not [e for e in events if e["type"] == "RUN_ERROR"]
        state = _state(client, "agui-mcp")
        assert len(state.interrupts) == 1
        assert state.interrupts[0].value["name"] == "external_action"
        assert invoked == []


def test_preseeded_board_is_not_reloaded_and_model_gets_context(monkeypatch):
    from langchain.agents.middleware.types import ModelRequest
    from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel

    board = backend_for(SAMPLE_REPO_NAME).load_board()
    board["ledger"] = [{"summary": "existing change"}]
    middleware = steward_agent.InitializeBoardMiddleware()
    selector = Mock()
    monkeypatch.setattr(steward_agent, "backend_for", selector)
    state = {"world": board, "autonomy": "careful"}
    assert middleware.before_agent(state, None) is None
    selector.assert_not_called()
    request = ModelRequest(model=FakeMessagesListChatModel(responses=[]), messages=[],
                           system_message=SystemMessage(content="Base instructions"), state=state)
    enriched = middleware._with_context(request)
    assert "Base instructions" in enriched.system_message.content
    assert "Repository: acme/pixelforge" in enriched.system_message.content
    assert request.system_message.content == "Base instructions"
    assert board["ledger"] == [{"summary": "existing change"}]


def test_unseeded_agui_reads_files_and_release_context():
    with TestClient(main.app) as client:
        events = _post(client, _input("agui-release", MISSIONS_BY_ID["release"]["goal"]))
        assert not [e for e in events if e["type"] == "RUN_ERROR"]
        state = _state(client, "agui-release")
        results = {m.name: m for m in state.values["messages"] if isinstance(m, ToolMessage)}
        assert "Changelog" in results["read_file"].content
        assert json.loads(results["release_context"].content)["commits"]
        assert any(i.value.get("name") == "create_issue" for i in state.interrupts)
