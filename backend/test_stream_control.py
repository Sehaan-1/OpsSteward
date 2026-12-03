"""Regression coverage for cancellation across LangGraph versions."""
from unittest.mock import AsyncMock, Mock

import pytest

from steward.agent import stream_mission
import run_control


@pytest.mark.asyncio
async def test_stream_omits_control_for_older_langgraph(monkeypatch):
    class OldGraph:
        async def astream(self, command_input, *, config, stream_mode):
            assert command_input == {"input": "goal"}
            assert config == {"configurable": {"thread_id": "old"}}
            assert stream_mode == ["updates", "messages", "custom", "tasks"]
            yield "custom", {"message": "working"}

    monkeypatch.setattr(run_control, "CANCEL_SUPPORTED", False)
    release = Mock(wraps=run_control.release)
    monkeypatch.setattr(run_control, "release", release)
    monkeypatch.setattr("steward.agent.snapshot", AsyncMock(return_value={"type": "state", "status": "completed"}))
    events = [e async for e in stream_mission(OldGraph(), "old", {"input": "goal"})]
    assert [e["type"] for e in events] == ["progress", "state", "done"]
    assert events[0] == {"type": "progress", "message": "working"}
    assert events[-1]["type"] == "done" and events[-1]["thread_id"] == "old" and events[-1]["total_ms"] >= 0
    release.assert_called_once_with("old")
    assert not run_control.is_active("old")


@pytest.mark.asyncio
async def test_stream_passes_control_and_releases_after_drain(monkeypatch):
    sentinel = object()
    monkeypatch.setattr(run_control, "new_control", Mock(return_value=sentinel))
    release = Mock()
    monkeypatch.setattr(run_control, "release", release)
    monkeypatch.setattr("steward.agent.snapshot", AsyncMock(return_value={"type": "state", "status": "running"}))

    class DrainedGraph:
        async def astream(self, command_input, *, config, stream_mode, control):
            assert control is sentinel
            yield "custom", {"message": "working"}
            raise run_control.GraphDrained("stopped")

    events = [e async for e in stream_mission(DrainedGraph(), "new", None)]
    assert [e["type"] for e in events] == ["progress", "cancelled", "state", "done"]
    assert events[2]["status"] == "paused"
    release.assert_called_once_with("new")


@pytest.mark.asyncio
async def test_stream_releases_control_after_error(monkeypatch):
    sentinel = object()
    monkeypatch.setattr(run_control, "new_control", Mock(return_value=sentinel))
    release = Mock()
    monkeypatch.setattr(run_control, "release", release)

    class BrokenGraph:
        async def astream(self, command_input, *, config, stream_mode, control):
            assert control is sentinel
            raise ValueError("stream failed")
            yield  # make this an async generator

    events = [e async for e in stream_mission(BrokenGraph(), "broken", None)]
    assert events == [{"type": "error", "content": "ValueError: stream failed"}]
    release.assert_called_once_with("broken")
