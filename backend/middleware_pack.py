"""Prebuilt middleware "power-pack" for the agent engine.

LangChain v1 ships a catalog of production-ready middleware. This module wires a
curated, env-configurable subset onto the agent (composed *alongside* the custom
guardrail and human-in-the-loop middleware in ``agent.py``):

- **SummarizationMiddleware** — compresses old messages as the conversation
  grows, so long-running threads never overflow the context window.
- **ModelCallLimitMiddleware** — caps model calls per run (a runaway / cost
  guardrail).
- **ToolCallLimitMiddleware** — caps tool calls per run (opt-in).
- **ModelRetryMiddleware** — retries transient model/endpoint errors with
  exponential backoff.
- **TodoListMiddleware** — gives the agent a ``write_todos`` planning tool so it
  can decompose and track multi-step work (opt-in — adds a tool).
- **ModelFallbackMiddleware** — falls back to another model on failure (opt-in;
  needs a second model configured).
- **MissionTelemetryCallback** — attached per graph invocation to measure LLM/retrieval
  latency, token usage, estimated cost, and whether the configured fallback ran.

Everything has a sensible default and is controlled by environment variables, so
the zero-config demo is unaffected. Defaults are conservative enough that they
never trigger during a short conversation.
"""

from __future__ import annotations

import logging
import os
import re
import threading
import time
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from langchain_core.callbacks import BaseCallbackHandler

from langchain.agents.middleware import (
    ModelCallLimitMiddleware,
    ModelRetryMiddleware,
    SummarizationMiddleware,
    ToolCallLimitMiddleware,
)

logger = logging.getLogger(__name__)


class MissionTelemetryCallback(BaseCallbackHandler):
    """Collect model/retrieval timings and provider-reported token usage per graph run."""

    raise_error = False

    def __init__(self, thread_id: str, mission_id: str | None = None, model_used: str | None = None,
                 fallback_model: str | None = None) -> None:
        self.run_id = str(uuid4())
        self.thread_id = thread_id
        self.mission_id = mission_id
        self.started_at = datetime.now(timezone.utc)
        self._run_started = time.perf_counter()
        self._fallback_model = (fallback_model or os.getenv("AGENT_FALLBACK_MODEL") or "").strip()
        self._model_used = model_used or "mock"
        self._fallback_triggered = False
        self._token_counts_estimated = False
        self._llm_starts: dict[str, tuple[float, int, str]] = {}
        self._retrieval_starts: dict[str, float] = {}
        self._retrieval_ms = 0.0
        self._llm_ms = 0.0
        self._prompt_tokens = 0
        self._completion_tokens = 0
        self._llm_completed = 0
        self._cost = 0.0
        self._cost_known = True
        self._message_count: int | None = None
        self._lock = threading.Lock()

    @staticmethod
    def _model_name(serialized: dict | None, kwargs: dict | None = None) -> str | None:
        serialized = serialized or {}
        kwargs = kwargs or {}
        fields = serialized.get("kwargs") or {}
        for value in (kwargs.get("invocation_params") or {}).get("model_name"), (kwargs.get("invocation_params") or {}).get("model"), \
                     fields.get("model_name"), fields.get("model"), fields.get("model_id"), kwargs.get("ls_model_name"):
            if value:
                return str(value)[:160]
        names = serialized.get("id") or []
        return str(names[-1])[:160] if names else None

    @staticmethod
    def _model_aliases(value: str | None) -> set[str]:
        """Normalize provider-qualified IDs without confusing model-name prefixes."""
        if not value:
            return set()
        normalized = value.strip().casefold()
        aliases = {normalized}
        for separator in (":", "/"):
            if separator in normalized:
                aliases.add(normalized.rsplit(separator, 1)[-1])
        # Provider responses sometimes append an immutable model release date.
        aliases |= {re.sub(r"-\d{4}-\d{2}-\d{2}$", "", alias) for alias in aliases}
        return {alias for alias in aliases if alias}

    def _set_model(self, value: str | None) -> None:
        if not value:
            return
        self._model_used = value[:160]
        fallback_aliases = self._model_aliases(self._fallback_model)
        if fallback_aliases and fallback_aliases.intersection(self._model_aliases(value)):
            self._fallback_triggered = True

    def _llm_started(self, serialized: dict | None, prompt_chars: int, run_id: Any, kwargs: dict) -> None:
        name = self._model_name(serialized, kwargs)
        with self._lock:
            self._llm_starts[str(run_id)] = (time.perf_counter(), prompt_chars, name or "")
            self._set_model(name)

    def on_llm_start(self, serialized: dict, prompts: list[str], *, run_id: Any, **kwargs: Any) -> None:
        self._llm_started(serialized, sum(len(p or "") for p in prompts), run_id, kwargs)

    def on_chat_model_start(self, serialized: dict, messages: list[list[Any]], *, run_id: Any, **kwargs: Any) -> None:
        prompt_chars = sum(len(str(getattr(message, "content", message) or "")) for group in messages for message in group)
        self._llm_started(serialized, prompt_chars, run_id, kwargs)

    @staticmethod
    def _usage(response: Any) -> tuple[int | None, int | None, str | None, int]:
        input_tokens = output_tokens = None
        model = None
        completion_chars = 0
        output = getattr(response, "llm_output", None) or {}
        model = output.get("model_name") or output.get("model")
        usage = output.get("token_usage") or output.get("usage") or output.get("usage_metadata") or {}
        input_tokens = usage.get("prompt_tokens", usage.get("input_tokens"))
        output_tokens = usage.get("completion_tokens", usage.get("output_tokens"))
        if input_tokens is None or output_tokens is None:
            for group in getattr(response, "generations", []) or []:
                for generation in group:
                    message = getattr(generation, "message", None)
                    metadata = getattr(message, "usage_metadata", None) or {}
                    if input_tokens is None:
                        input_tokens = metadata.get("input_tokens")
                    if output_tokens is None:
                        output_tokens = metadata.get("output_tokens")
                    if not model and message is not None:
                        model = (getattr(message, "response_metadata", None) or {}).get("model_name")
                    content = getattr(message, "content", None) if message is not None else getattr(generation, "text", "")
                    completion_chars += len(content if isinstance(content, str) else str(content or ""))
        return (int(input_tokens) if input_tokens is not None else None,
                int(output_tokens) if output_tokens is not None else None,
                str(model)[:160] if model else None, completion_chars)

    @staticmethod
    def _rates(model: str) -> tuple[float, float] | None:
        try:
            if os.getenv("AGENT_COST_INPUT_PER_1M") and os.getenv("AGENT_COST_OUTPUT_PER_1M"):
                return float(os.environ["AGENT_COST_INPUT_PER_1M"]), float(os.environ["AGENT_COST_OUTPUT_PER_1M"])
        except ValueError:
            logger.warning("Invalid AGENT_COST_*_PER_1M value; using built-in model rates")
        name = model.casefold()
        rates = {
            "gpt-4o-mini": (0.15, 0.60), "gpt-4o": (2.50, 10.0),
            "gpt-4.1-nano": (0.10, 0.40), "gpt-4.1-mini": (0.40, 1.60), "gpt-4.1": (2.0, 8.0),
            "claude-3-5-haiku": (0.80, 4.0), "claude-3-5-sonnet": (3.0, 15.0),
            "gemini-2.0-flash": (0.10, 0.40), "gemini-2.5-flash": (0.30, 2.50),
        }
        if name == "mock" or "mockchatmodel" in name:
            return 0.0, 0.0
        return next((rate for key, rate in rates.items() if key in name), None)

    def _finish_llm(self, response: Any, run_id: Any) -> None:
        now = time.perf_counter()
        input_tokens, output_tokens, response_model, completion_chars = self._usage(response)
        with self._lock:
            started = self._llm_starts.pop(str(run_id), None)
            if started:
                start, prompt_chars, start_model = started
                self._llm_ms += (now - start) * 1000
                self._llm_completed += 1
                model = response_model or start_model or self._model_used
                if input_tokens is None:
                    input_tokens = max(1, prompt_chars // 4) if prompt_chars else 0
                    self._token_counts_estimated = True
                if output_tokens is None:
                    output_tokens = max(1, completion_chars // 4) if completion_chars else 0
                    self._token_counts_estimated = True
                self._prompt_tokens += input_tokens
                self._completion_tokens += output_tokens
                self._set_model(model)
                rates = self._rates(model)
                if rates is None:
                    self._cost_known = False
                else:
                    self._cost += (input_tokens * rates[0] + output_tokens * rates[1]) / 1_000_000

    def on_llm_end(self, response: Any, *, run_id: Any, **kwargs: Any) -> None:
        self._finish_llm(response, run_id)

    def on_chat_model_end(self, response: Any, *, run_id: Any, **kwargs: Any) -> None:
        self._finish_llm(response, run_id)

    def on_llm_error(self, error: BaseException, *, run_id: Any, **kwargs: Any) -> None:
        with self._lock:
            started = self._llm_starts.pop(str(run_id), None)
            if started:
                self._llm_ms += (time.perf_counter() - started[0]) * 1000

    def on_chat_model_error(self, error: BaseException, *, run_id: Any, **kwargs: Any) -> None:
        self.on_llm_error(error, run_id=run_id, **kwargs)

    @staticmethod
    def _is_retrieval(name: str) -> bool:
        lowered = name.casefold()
        return "retriev" in lowered or lowered in {"search_runbooks", "find_similar", "list_issues", "read_issue"}

    def on_tool_start(self, serialized: dict, input_str: str, *, run_id: Any, **kwargs: Any) -> None:
        name = str((serialized or {}).get("name") or "")
        if self._is_retrieval(name):
            with self._lock:
                self._retrieval_starts[str(run_id)] = time.perf_counter()

    def on_tool_end(self, output: Any, *, run_id: Any, **kwargs: Any) -> None:
        with self._lock:
            started = self._retrieval_starts.pop(str(run_id), None)
            if started is not None:
                self._retrieval_ms += (time.perf_counter() - started) * 1000

    def on_tool_error(self, error: BaseException, *, run_id: Any, **kwargs: Any) -> None:
        self.on_tool_end(None, run_id=run_id, **kwargs)

    def on_retriever_start(self, serialized: dict, query: str, *, run_id: Any, **kwargs: Any) -> None:
        with self._lock:
            self._retrieval_starts[str(run_id)] = time.perf_counter()

    def on_retriever_end(self, documents: Any, *, run_id: Any, **kwargs: Any) -> None:
        self.on_tool_end(documents, run_id=run_id, **kwargs)

    def on_retriever_error(self, error: BaseException, *, run_id: Any, **kwargs: Any) -> None:
        self.on_tool_end(None, run_id=run_id, **kwargs)

    def add_retrieval_ms(self, milliseconds: float) -> None:
        with self._lock:
            self._retrieval_ms += max(0.0, milliseconds)

    def set_message_count(self, count: int | None) -> None:
        with self._lock:
            self._message_count = max(0, int(count)) if count is not None else None

    def as_record(self, finished_at: datetime | None = None) -> dict[str, Any]:
        with self._lock:
            return {
                "run_id": self.run_id, "thread_id": self.thread_id, "mission_id": self.mission_id,
                "started_at": self.started_at,
                "finished_at": finished_at or datetime.now(timezone.utc),
                "retrieval_ms": round(self._retrieval_ms), "llm_ms": round(self._llm_ms),
                "prompt_tokens": self._prompt_tokens, "completion_tokens": self._completion_tokens,
                "token_counts_estimated": self._token_counts_estimated,
                "message_count": self._message_count,
                "est_cost_usd": round(self._cost, 8) if (self._cost_known and self._llm_completed > 0) else None,
                "model_used": self._model_used, "fallback_triggered": self._fallback_triggered,
                "elapsed_ms": round((time.perf_counter() - self._run_started) * 1000),
            }


def _truthy(value: str | None, default: bool = False) -> bool:
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def _int_env(name: str, default: int | None) -> int | None:
    raw = os.getenv(name, "").strip()
    if raw == "":
        return default
    try:
        value = int(raw)
        return value if value > 0 else None
    except ValueError:
        return default


def _describe_tool_error(*args: Any, **kwargs: Any) -> str:
    """``ToolErrorMiddleware`` handler: turn a tool exception into a message.

    Returning a string converts the exception into a ``ToolMessage`` with
    ``status="error"`` so the model can recover (retry differently, or tell the
    user) instead of the whole run crashing.
    """
    exc = next((a for a in args if isinstance(a, BaseException)), None)
    detail = f"{type(exc).__name__}: {exc}" if exc else "unknown error"
    return (
        f"The tool failed ({detail}). Try a different approach or explain the "
        "problem to the user — do not pretend the tool succeeded."
    )


def build_middleware_pack(model: Any) -> tuple[list, list[str]]:
    """Return ``(middleware, active_names)`` for the configured power-pack.

    ``model`` is the chat model the summarization middleware uses to condense
    history. The returned middleware are meant to sit between the guardrail and
    the human-in-the-loop middleware in ``build_agent``.
    """
    middleware: list = []
    active: list[str] = []

    # 1) Summarization — protect against context overflow on long threads.
    if _truthy(os.getenv("AGENT_SUMMARIZATION"), default=True):
        trigger_messages = _int_env("AGENT_SUMMARIZATION_TRIGGER_MESSAGES", 40) or 40
        keep_messages = _int_env("AGENT_SUMMARIZATION_KEEP_MESSAGES", 20) or 20
        middleware.append(
            SummarizationMiddleware(
                model=model,
                trigger=("messages", trigger_messages),
                keep=("messages", keep_messages),
            )
        )
        active.append(f"summarization(>{trigger_messages} msgs)")

    # 2) Model-call limit — runaway / cost guardrail.
    model_call_limit = _int_env("AGENT_MODEL_CALL_LIMIT", 25)
    if model_call_limit:
        middleware.append(
            ModelCallLimitMiddleware(run_limit=model_call_limit, exit_behavior="end")
        )
        active.append(f"model_call_limit({model_call_limit})")

    # 3) Tool-call limit — opt-in cap on tool invocations per run.
    tool_call_limit = _int_env("AGENT_TOOL_CALL_LIMIT", None)
    if tool_call_limit:
        middleware.append(
            ToolCallLimitMiddleware(run_limit=tool_call_limit, exit_behavior="continue")
        )
        active.append(f"tool_call_limit({tool_call_limit})")

    # 4) Model retry — recover from transient endpoint errors.
    if _truthy(os.getenv("AGENT_MODEL_RETRY"), default=True):
        retries = _int_env("AGENT_MODEL_RETRIES", 2) or 2
        middleware.append(ModelRetryMiddleware(max_retries=retries))
        active.append(f"model_retry({retries})")

    # 5) TodoList planning tool — opt-in (adds a `write_todos` tool).
    if _truthy(os.getenv("AGENT_TODO_LIST"), default=False):
        from langchain.agents.middleware import TodoListMiddleware

        middleware.append(TodoListMiddleware())
        active.append("todo_list")

    # 6) Model fallback — opt-in; needs a second model id.
    fallback_model = os.getenv("AGENT_FALLBACK_MODEL", "").strip()
    if fallback_model:
        try:
            from langchain.agents.middleware import ModelFallbackMiddleware

            middleware.append(ModelFallbackMiddleware(fallback_model))
            active.append(f"model_fallback({fallback_model})")
        except Exception as exc:  # pragma: no cover - defensive
            logger.warning("Could not enable model fallback: %s", exc)

    # 7) Tool resilience — a failing tool becomes an error message the model can
    #    recover from (instead of crashing the run), with retries for transient
    #    failures. On by default; both are langchain>=1.3.14.
    if _truthy(os.getenv("AGENT_TOOL_RESILIENCE"), default=True):
        try:
            from langchain.agents.middleware import ToolErrorMiddleware, ToolRetryMiddleware

            tool_retries = _int_env("AGENT_TOOL_RETRIES", 2) or 2
            # Build both first so a constructor error can't leave the lists out of step.
            resilience = [
                ToolRetryMiddleware(max_retries=tool_retries),
                ToolErrorMiddleware(on_error=_describe_tool_error),
            ]
            middleware.extend(resilience)
            active.extend([f"tool_retry({tool_retries})", "tool_error_recovery"])
        except Exception as exc:  # pragma: no cover - older langchain
            logger.warning("Tool resilience middleware unavailable: %s", exc)

    # 8) Context editing — opt-in; clears stale tool outputs once the context
    #    grows past a token budget (complements summarization on long threads).
    context_budget = _int_env("AGENT_CONTEXT_EDIT_TOKENS", None)
    if context_budget:
        try:
            from langchain.agents.middleware import ClearToolUsesEdit, ContextEditingMiddleware

            middleware.append(
                ContextEditingMiddleware(edits=[ClearToolUsesEdit(trigger=context_budget)])
            )
            active.append(f"context_editing(>{context_budget} tokens)")
        except Exception as exc:  # pragma: no cover - older langchain
            logger.warning("Context editing middleware unavailable: %s", exc)

    return middleware, active


def active_middleware_names(model: Any) -> list[str]:
    """Just the active-name list (for reporting in /capabilities)."""
    return build_middleware_pack(model)[1]
