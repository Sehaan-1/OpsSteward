import { afterEach, expect, it, vi } from "vitest";
import { act, cleanup, renderHook } from "@testing-library/react";
import { useMission } from "../lib/useMission";
import { getJSON } from "../lib/api";

vi.mock("../lib/api", async (importOriginal) => ({ ...(await importOriginal<typeof import("../lib/api")>()), getJSON: vi.fn() }));
afterEach(() => { cleanup(); vi.clearAllMocks(); });

it("restores completed decisions and leaves only the unanswered question pending", async () => {
  const args = { number: 1, labels: ["bug"] };
  vi.mocked(getJSON).mockImplementation(async (path) => {
    if (path.endsWith("/timeline")) return { events: [
      { type: "tool_calls", calls: [{ id: "a", name: "add_labels", args }, { id: "q1", name: "ask_user", args: { question: "Same?" } }] },
      { type: "tool_result", id: "a", content: "done" },
      { type: "tool_result", id: "q1", content: "yes" },
      { type: "tool_calls", calls: [{ id: "q2", name: "ask_user", args: { question: "Same?" } }] },
    ] } as any;
    if (path.endsWith("/history")) return { decision_points: [
      { checkpoint_id: "cp1", approvals: [{ name: "add_labels", args }], question: null },
      { checkpoint_id: "cp2", approvals: [], question: "Same?" },
      { checkpoint_id: "cp3", approvals: [], question: "Same?" },
    ] } as any;
    return { goal: "Goal", mission_id: null, repo: "owner/repo", world: { mode: "fixture", can_write: true },
      status: "awaiting_answer", pending: { approvals: [], question: { interrupt_id: "i", question: "Same?", options: [] } }, report: null, autonomy: "careful" } as any;
  });
  const { result } = renderHook(() => useMission());
  await act(async () => { await result.current.restore("thread", "Title"); });
  expect(result.current.ui.decisionsMade).toBe(2);
  expect(result.current.ui.history).toHaveLength(3);
  const calls = result.current.ui.feed.flatMap((e) => e.kind === "tools" ? e.calls : []);
  expect(calls.map((c) => c.status)).toEqual(["ok", "ok", "pending"]);
});

it("does not count an unanswered approval as a completed decision", async () => {
  const args = { number: 7, labels: ["bug"] };
  vi.mocked(getJSON).mockImplementation(async (path) => {
    if (path.endsWith("/timeline")) return { events: [
      { type: "tool_calls", calls: [{ id: "a", name: "add_labels", args }] },
    ] } as any;
    if (path.endsWith("/history")) return { decision_points: [
      { checkpoint_id: "cp", approvals: [{ name: "add_labels", args }], question: null },
    ] } as any;
    return { goal: "Goal", mission_id: null, repo: "owner/repo", world: { mode: "fixture", can_write: true },
      status: "awaiting_approval", pending: { approvals: [{ tool_call_id: "a" }], question: null }, report: null, autonomy: "careful" } as any;
  });
  const { result } = renderHook(() => useMission());
  await act(async () => { await result.current.restore("thread", "Title"); });
  expect(result.current.ui.decisionsMade).toBe(0);
  const calls = result.current.ui.feed.flatMap((e) => e.kind === "tools" ? e.calls : []);
  expect(calls[0].status).toBe("pending");
});

it("counts edited calls on restore even when their names or arguments changed", async () => {
  const original = { number: 7, body: "original" };
  vi.mocked(getJSON).mockImplementation(async (path) => {
    if (path.endsWith("/timeline")) return { events: [
      { type: "tool_calls", calls: [
        { id: "edited", name: "comment", args: { number: 7, body: "changed" } },
        { id: "renamed", name: "retitle", args: { number: 8, title: "new" } },
        { id: "unchanged", name: "comment", args: original },
        { id: "read", name: "read_issue", args: { number: 7 } },
        { id: "pending", name: "comment", args: original },
      ] },
      { type: "tool_result", id: "edited", status: "edited", content: "edited result" },
      { type: "tool_result", id: "renamed", status: "edited", content: "edited result" },
      { type: "tool_result", id: "unchanged", status: "edited", content: "edited result" },
      { type: "tool_result", id: "read", status: "ok", content: "read result" },
    ] } as any;
    if (path.endsWith("/history")) return { decision_points: [
      { checkpoint_id: "cp", approvals: [{ name: "comment", args: original }, { name: "comment", args: { number: 8, body: "other" } }], question: null },
    ] } as any;
    return { goal: "Goal", mission_id: null, repo: "owner/repo", world: { mode: "fixture", can_write: true },
      status: "awaiting_approval", pending: { approvals: [{ tool_call_id: "pending" }], question: null }, report: null, autonomy: "careful" } as any;
  });
  const { result } = renderHook(() => useMission());
  await act(async () => { await result.current.restore("thread", "Title"); });
  expect(result.current.ui.decisionsMade).toBe(3);
  const calls = result.current.ui.feed.flatMap((e) => e.kind === "tools" ? e.calls : []);
  expect(calls.map((c) => c.status)).toEqual(["edited", "edited", "edited", "ok", "pending"]);
});

it("restores one telemetry strip per recorded mission run", async () => {
  const run = {
    run_id: "run-1", thread_id: "thread", mission_id: "triage", started_at: "2026-12-01T00:00:00Z",
    finished_at: "2026-12-01T00:00:01Z", retrieval_ms: 40, llm_ms: 800, elapsed_ms: 950, message_count: 2,
    prompt_tokens: 100, completion_tokens: 20, est_cost_usd: 0.0001, model_used: "gpt-4o-mini", fallback_triggered: true,
  };
  vi.mocked(getJSON).mockImplementation(async (path) => {
    if (path.endsWith("/timeline")) return { events: [
      { type: "goal", content: "Goal", message_index: 0 },
      { type: "narration", content: "Thinking", message_index: 1 },
      { type: "tool_calls", calls: [{ id: "call-1", name: "list_issues", args: {} }], message_index: 2 },
    ] } as any;
    if (path.endsWith("/history")) return { decision_points: [] } as any;
    if (path.endsWith("/metrics")) return { available: true, runs: [run] } as any;
    return { goal: "Goal", mission_id: "triage", repo: "owner/repo", world: { mode: "fixture", can_write: true },
      status: "completed", pending: { approvals: [], question: null }, report: null, autonomy: "careful" } as any;
  });
  const { result } = renderHook(() => useMission());
  await act(async () => { await result.current.restore("thread", "Triage"); });
  expect(result.current.ui.feed).toContainEqual({ kind: "metrics", id: "run-1", metrics: run });
  expect(result.current.ui.feed.map((entry) => entry.kind)).toEqual(["goal", "narration", "metrics", "tools"]);
});
