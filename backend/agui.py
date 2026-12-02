"""AG-UI protocol adapter — expose the agent to any AG-UI frontend.

[AG-UI](https://docs.ag-ui.com) (Agent–User Interaction Protocol) is an open
standard for streaming agent events to a frontend. Its flagship capability is
*pausing mid-run to ask a human for approval* — OpsSteward's core pattern —
so exposing the agent over AG-UI lets it plug into any AG-UI client (e.g.
[CopilotKit](https://www.copilotkit.ai), or React/Vue/Angular AG-UI widgets)
**without changing the bundled Next.js UI**, which keeps using the ``/missions/*``
SSE endpoints.

This is additive and optional: if ``ag-ui-langgraph`` isn't installed, the app
still boots and ``mount_agui`` is a no-op.

For a new AG-UI thread, ``state.repo`` can be an ``owner/name`` slug or a
GitHub URL. When omitted, the agent uses the ``acme/pixelforge`` sample repo.
The server loads the board once and keeps it in the checkpoint across resumes;
start a new thread to choose another repo. ``state.autonomy`` defaults to
``careful``; live repositories without a write token use ``observe``.
Clients can send ``X-GitHub-Token`` directly to this endpoint for live access.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from langgraph.checkpoint.memory import MemorySaver
from langchain_core.messages import HumanMessage

from llm import resolve_model_config, text_of
from middleware_pack import MissionTelemetryCallback
from mission_telemetry import save_run
import persistence
from steward import catalog
from steward.agent import build_steward_agent

logger = logging.getLogger(__name__)

# The path the AG-UI endpoint is mounted at.
AGUI_PATH = "/agui"

# Set at import time; ``mount_agui`` reflects whether the adapter is available.
try:
    from ag_ui_langgraph import LangGraphAgent, add_langgraph_fastapi_endpoint

    AGUI_AVAILABLE = True
except Exception as exc:  # pragma: no cover - only when ag-ui-langgraph is missing
    logger.info("AG-UI adapter disabled (install 'ag-ui-langgraph'): %s", exc)
    AGUI_AVAILABLE = False


# The mounted AG-UI agent, so the app lifespan can swap in a durable graph.
_AGENT = None


class _TelemetryGraph:
    """Transparent graph proxy that instruments AG-UI's own graph.astream runs."""

    def __init__(self, graph: Any) -> None:
        self._graph = graph

    def __getattr__(self, name: str) -> Any:
        return getattr(self._graph, name)

    async def astream(self, input: Any, config: dict | None = None, *args: Any, **kwargs: Any):
        graph_config = dict(config or {})
        configurable = dict(graph_config.get("configurable") or {})
        thread_id = configurable.get("thread_id")
        if not thread_id:
            async for item in self._graph.astream(input, graph_config, *args, **kwargs):
                yield item
            return

        mission_id = input.get("mission_id") if isinstance(input, dict) else None
        if not mission_id and isinstance(input, dict):
            messages = input.get("messages") or []
            last_user = next((message for message in reversed(messages)
                              if isinstance(message, HumanMessage) or
                              (isinstance(message, dict) and message.get("role") in {"user", "human"})), None)
            goal = text_of(getattr(last_user, "content", "") if last_user is not None else "")
            if isinstance(last_user, dict):
                goal = text_of(last_user.get("content", ""))
            mission_id = catalog.mission_for_goal(goal)
        if not mission_id:
            try:
                snapshot = await self._graph.aget_state(graph_config)
                mission_id = (snapshot.values or {}).get("mission_id")
            except Exception:
                mission_id = None

        try:
            model = resolve_model_config().get("model") or "mock"
        except Exception:
            model = "mock"
        telemetry = MissionTelemetryCallback(str(thread_id), mission_id=mission_id, model_used=model)
        callbacks = graph_config.get("callbacks")
        if callbacks is None:
            graph_config["callbacks"] = [telemetry]
        elif isinstance(callbacks, list):
            graph_config["callbacks"] = [*callbacks, telemetry]
        else:
            graph_config["callbacks"] = [callbacks, telemetry]

        try:
            async for item in self._graph.astream(input, graph_config, *args, **kwargs):
                yield item
        finally:
            try:
                final_state = await self._graph.aget_state(graph_config)
                telemetry.set_message_count(len((final_state.values or {}).get("messages", [])))
            except Exception:
                pass
            await asyncio.to_thread(save_run, persistence.database_url(), telemetry.as_record())


def _instrument_graph(graph: Any) -> _TelemetryGraph:
    return graph if isinstance(graph, _TelemetryGraph) else _TelemetryGraph(graph)


def bind_persistence(checkpointer, store=None, extra_tools=None) -> None:
    """Rebuild the AG-UI agent's graph on the app's durable checkpointer.

    The endpoint must be mounted at import time (route registration), before the
    lifespan opens the database — so it starts on an in-memory checkpointer and
    is re-pointed here. Without this, AG-UI pauses wouldn't survive across
    serverless instances.
    """
    if _AGENT is None:
        return
    graph = build_steward_agent(checkpointer=checkpointer, store=store, extra_tools=extra_tools, initialize_board=True)
    _AGENT.graph = _instrument_graph(graph)


def mount_agui(app, store=None) -> bool:
    """Mount the AG-UI endpoint on ``app`` at :data:`AGUI_PATH`.

    Returns ``True`` when mounted, ``False`` when the adapter isn't installed.
    Uses a dedicated agent instance so AG-UI runs are independent of the
    ``/missions/*`` SSE endpoints; see :func:`bind_persistence`.
    """
    global _AGENT
    if not AGUI_AVAILABLE:
        return False
    try:
        graph = build_steward_agent(checkpointer=MemorySaver(), store=store, initialize_board=True)
        agent = LangGraphAgent(
            name="ops_steward",
            description="Maintainer agent for a GitHub repository — pauses for approval before anything public.",
            graph=_instrument_graph(graph),
        )
        add_langgraph_fastapi_endpoint(app, agent, path=AGUI_PATH)
        _AGENT = agent
        logger.info("AG-UI endpoint mounted at %s", AGUI_PATH)
        return True
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning("Failed to mount AG-UI endpoint: %s", exc)
        return False
