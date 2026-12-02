"""Coverage for optional graph environment and deployment configuration."""
import inspect
import json
import os
from pathlib import Path

import yaml
from langchain_core.messages import HumanMessage, ToolMessage

from steward import agent
from steward.catalog import MISSIONS_BY_ID
from steward.fixture import SAMPLE_REPO_NAME

ROOT = Path(__file__).resolve().parents[1]


def test_graph_env_is_optional_and_does_not_override_process_env(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    monkeypatch.setattr(agent, "_BACKEND_ENV", env_file)
    monkeypatch.delenv("OPSSTEWARD_CONFIG_TEST", raising=False)
    monkeypatch.setenv("USE_MOCK_LLM", "true")
    agent.langgraph_agent()
    assert "OPSSTEWARD_CONFIG_TEST" not in os.environ

    env_file.write_text("OPSSTEWARD_CONFIG_TEST=from_file\n")
    agent.langgraph_agent()
    assert os.environ["OPSSTEWARD_CONFIG_TEST"] == "from_file"
    monkeypatch.setenv("OPSSTEWARD_CONFIG_TEST", "from_process")
    agent.langgraph_agent()
    assert os.environ["OPSSTEWARD_CONFIG_TEST"] == "from_process"


def test_langgraph_entrypoint_initializes_a_board(monkeypatch, tmp_path):
    monkeypatch.setenv("USE_MOCK_LLM", "true")
    monkeypatch.setattr(agent, "_BACKEND_ENV", tmp_path / "missing.env")
    config = json.loads((ROOT / "langgraph.json").read_text())
    assert "env" not in config
    name = config["graphs"]["ops_steward"].split(":")[1]
    factory = getattr(agent, name)
    assert not inspect.signature(factory).parameters
    state = factory().invoke({"messages": [HumanMessage(content=MISSIONS_BY_ID["release"]["goal"])]})
    assert state["world"]["repo"]["full_name"] == SAMPLE_REPO_NAME
    assert any(isinstance(m, ToolMessage) and m.name == "release_context" for m in state["messages"])


def test_compose_makes_backend_env_optional_and_sets_frontend_build_arg():
    config = yaml.safe_load((ROOT / "docker-compose.yml").read_text())
    backend = config["services"]["backend"]
    assert backend["env_file"] == [{"path": "backend/.env", "required": False}]
    frontend = config["services"]["frontend"]
    assert frontend["build"]["args"]["NEXT_PUBLIC_API_URL"] == "${NEXT_PUBLIC_API_URL:-http://localhost:8000}"
    assert "NEXT_PUBLIC_API_URL" not in frontend.get("environment", {})
