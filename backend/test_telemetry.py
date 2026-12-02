from langchain_core.messages import AIMessage
from datetime import datetime, timezone
import os
from uuid import uuid4

import pytest
from langchain_core.outputs import ChatGeneration, LLMResult

from middleware_pack import MissionTelemetryCallback
from mission_telemetry import ensure_telemetry_schema, runs_for_thread, save_run


def test_telemetry_callback_collects_usage_latency_and_fallback(monkeypatch):
    monkeypatch.setenv("AGENT_FALLBACK_MODEL", "gpt-4o-mini")
    callback = MissionTelemetryCallback("thread-1", mission_id="triage", model_used="gpt-4o")
    run_id = "llm-run-1"
    callback.on_chat_model_start(
        {"kwargs": {"model": "gpt-4o-mini"}},
        [[AIMessage(content="Question for the model")]],
        run_id=run_id,
    )
    callback.on_llm_end(
        LLMResult(
            generations=[[ChatGeneration(message=AIMessage(content="A concise answer"))]],
            llm_output={"model_name": "gpt-4o-mini", "token_usage": {
                "prompt_tokens": 120, "completion_tokens": 24,
            }},
        ),
        run_id=run_id,
    )
    callback.on_tool_start({"name": "search_runbooks"}, "SLA response", run_id="tool-1")
    callback.on_tool_end("[S1] Escalation guidance", run_id="tool-1")

    record = callback.as_record()
    assert record["thread_id"] == "thread-1" and record["mission_id"] == "triage"
    assert record["prompt_tokens"] == 120 and record["completion_tokens"] == 24
    assert record["llm_ms"] >= 0 and record["retrieval_ms"] >= 0
    assert record["model_used"] == "gpt-4o-mini"
    assert record["fallback_triggered"] is True
    assert record["token_counts_estimated"] is False
    assert record["est_cost_usd"] == (120 * 0.15 + 24 * 0.60) / 1_000_000


def test_fallback_matching_is_exact_and_accepts_provider_prefixes():
    primary_overlap = MissionTelemetryCallback(
        "thread-a", model_used="gpt-4o-mini", fallback_model="gpt-4o"
    )
    primary_overlap._set_model("gpt-4o-mini")
    assert primary_overlap.as_record()["fallback_triggered"] is False

    provider_qualified = MissionTelemetryCallback(
        "thread-b", model_used="gpt-4o", fallback_model="openai:gpt-4o-mini"
    )
    provider_qualified._set_model("gpt-4o-mini-2024-07-18")
    assert provider_qualified.as_record()["fallback_triggered"] is True


def test_telemetry_tracks_retriever_callbacks_and_unknown_cost_as_unavailable():
    callback = MissionTelemetryCallback("thread-2", model_used="custom/unknown")
    callback.on_llm_start({"kwargs": {"model": "custom/unknown"}}, ["Prompt"], run_id="llm-2")
    callback.on_llm_end(
        LLMResult(generations=[[ChatGeneration(message=AIMessage(content="Response"))]],
                  llm_output={"model_name": "custom/unknown"}),
        run_id="llm-2",
    )
    callback.on_retriever_start({}, "query", run_id="retriever-1")
    callback.on_retriever_end([], run_id="retriever-1")
    record = callback.as_record()
    assert record["retrieval_ms"] >= 0
    assert record["token_counts_estimated"] is True
    assert record["est_cost_usd"] is None
    assert record["fallback_triggered"] is False


def test_telemetry_reports_unavailable_cost_when_no_llm_call_completes():
    callback = MissionTelemetryCallback("thread-err", model_used="openai/gpt-4o-mini")
    callback.on_llm_start({"kwargs": {"model": "openai/gpt-4o-mini"}}, ["Prompt"], run_id="llm-err")
    callback.on_llm_error(RuntimeError("402 Payment Required"), run_id="llm-err")
    record = callback.as_record()
    assert record["llm_ms"] >= 0
    assert record["est_cost_usd"] is None


@pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"), reason="Postgres integration database is not configured")
def test_postgres_telemetry_round_trip():
    database_url = os.environ["TEST_DATABASE_URL"]
    thread_id = f"telemetry-test-{uuid4()}"
    now = datetime.now(timezone.utc)
    row = {
        "run_id": str(uuid4()), "thread_id": thread_id, "mission_id": "triage",
        "started_at": now, "finished_at": now, "retrieval_ms": 23, "llm_ms": 456, "elapsed_ms": 501,
        "prompt_tokens": 120, "completion_tokens": 24, "token_counts_estimated": False, "message_count": 4,
        "est_cost_usd": 0.0000324, "model_used": "gpt-4o-mini", "fallback_triggered": True,
    }
    ensure_telemetry_schema(database_url)
    assert save_run(database_url, row)
    stored = runs_for_thread(database_url, thread_id)
    assert len(stored) == 1
    assert stored[0]["run_id"] == row["run_id"]
    assert stored[0]["mission_id"] == "triage"
    assert stored[0]["retrieval_ms"] == 23 and stored[0]["llm_ms"] == 456
    assert stored[0]["elapsed_ms"] == 501
    assert stored[0]["prompt_tokens"] == 120 and stored[0]["completion_tokens"] == 24
    assert stored[0]["token_counts_estimated"] is False
    assert stored[0]["message_count"] == 4
    assert stored[0]["est_cost_usd"] == row["est_cost_usd"]
    assert stored[0]["fallback_triggered"] is True
