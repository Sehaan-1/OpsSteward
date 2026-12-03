import { afterEach, describe, expect, it } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { GraphTopology } from "../lib/api";
import { GraphState, applyAgentEvent, fmtMs, initialGraphState, layoutGraph } from "../lib/agentStream";
import TraceLog from "../components/TraceLog";
import NodeDrawer from "../components/NodeDrawer";

afterEach(cleanup);

// A miniature of what GET /missions/graph returns: entry → agent → approval
// gate → executor, with the loop back edge and a conditional exit.
const TOPOLOGY: GraphTopology = {
  nodes: [
    { id: "__start__", label: "Start", kind: "entry", phase: null, tools: [] },
    { id: "SummarizationMiddleware.before_model", label: "Summarization", kind: "middleware", phase: "before_model", tools: [] },
    { id: "model", label: "Agent", kind: "agent", phase: null, tools: ["list_issues", "comment"] },
    { id: "HumanInTheLoopMiddleware.after_model", label: "Approval gate", kind: "approval", phase: "after_model", tools: [] },
    { id: "tools", label: "Tools", kind: "tools", phase: null, tools: ["list_issues", "comment"] },
    { id: "__end__", label: "End", kind: "exit", phase: null, tools: [] },
  ],
  edges: [
    { source: "__start__", target: "SummarizationMiddleware.before_model", conditional: false },
    { source: "SummarizationMiddleware.before_model", target: "model", conditional: false },
    { source: "model", target: "HumanInTheLoopMiddleware.after_model", conditional: false },
    { source: "HumanInTheLoopMiddleware.after_model", target: "tools", conditional: true },
    { source: "HumanInTheLoopMiddleware.after_model", target: "__end__", conditional: true },
    { source: "tools", target: "SummarizationMiddleware.before_model", conditional: true },
  ],
  tools: [
    { name: "list_issues", description: "Open tickets on the board.", gated: false, source: "builtin" },
    { name: "comment", description: "Post a comment on an issue.", gated: true, source: "builtin" },
  ],
  mcp: { enabled: false, tools: [] },
};

function run(events: any[]): GraphState {
  return events.reduce((state, ev) => applyAgentEvent(state, ev), initialGraphState());
}

describe("applyAgentEvent — graphState", () => {
  it("lights a node up while it runs and badges it with its duration when it ends", () => {
    const g = run([
      { type: "thread", thread_id: "t1" },
      { type: "node_start", node: "model", ts: 100 },
    ]);
    expect(g.running).toBe(true);
    expect(g.nodes.model.status).toBe("running");
    expect(g.activeNodes).toEqual(["model"]);

    const done = applyAgentEvent(g, { type: "node_end", node: "model", ts: 900, duration_ms: 800, interrupted: false });
    expect(done.nodes.model.status).toBe("completed");
    expect(done.nodes.model.lastMs).toBe(800);
    expect(done.nodes.model.totalMs).toBe(800);
    expect(done.activeNodes).toEqual([]);
  });

  it("counts parallel tasks on one node as a single run", () => {
    let g = initialGraphState();
    g = applyAgentEvent(g, { type: "node_start", node: "tools", ts: 1 });
    g = applyAgentEvent(g, { type: "node_start", node: "tools", ts: 2 });
    expect(g.nodes.tools.runs).toBe(1);
    g = applyAgentEvent(g, { type: "node_end", node: "tools", ts: 50, duration_ms: 48, interrupted: false });
    expect(g.nodes.tools.runs).toBe(1);
    expect(g.nodes.tools.status).toBe("completed");
  });

  it("keeps an interrupted node amber and clears it when the run resumes", () => {
    const paused = run([
      { type: "node_start", node: "tools", ts: 10 },
      { type: "interrupt", node: "tools", ts: 90, kind: "tool_approval", action: "comment",
        payload: { number: 7 }, interrupt_id: "i1", tool_call_id: "c1" },
      { type: "node_end", node: "tools", ts: 95, duration_ms: 85, interrupted: true },
      { type: "state", status: "awaiting_approval", pending: { approvals: [{}], question: null } },
      { type: "done", thread_id: "t1", total_ms: 100 },
    ]);
    expect(paused.nodes.tools.status).toBe("awaiting_approval");
    expect(paused.awaitingApproval).toBe(true);
    expect(paused.running).toBe(false); // done does not clear a pending approval
    expect(paused.nodes.tools.interrupts).toBe(1); // counted once, by the interrupt event — not the node_end flag

    const resumed = applyAgentEvent(paused, { type: "node_start", node: "tools", ts: 500 });
    expect(resumed.nodes.tools.status).toBe("running");
    expect(resumed.awaitingApproval).toBe(false);
    expect(resumed.nodes.tools.runs).toBe(2);
  });

  it("accumulates timings across runs and reports the segment total on done", () => {
    const g = run([
      { type: "node_start", node: "model", ts: 0 },
      { type: "node_end", node: "model", ts: 300, duration_ms: 300 },
      { type: "node_start", node: "model", ts: 400 },
      { type: "node_end", node: "model", ts: 900, duration_ms: 500 },
      { type: "done", thread_id: "t1", total_ms: 1840 },
    ]);
    expect(g.nodes.model.runs).toBe(2);
    expect(g.nodes.model.totalMs).toBe(800);
    expect(g.nodes.model.lastMs).toBe(500);
    expect(g.totalMs).toBe(1840);
  });

  it("marks a failed node and never leaves one spinning after a closing state", () => {
    const failed = run([{ type: "node_start", node: "model", ts: 1 },
                        { type: "node_end", node: "model", ts: 2, duration_ms: 1, error: "RuntimeError: boom" }]);
    expect(failed.nodes.model.status).toBe("error");
    expect(failed.nodes.model.lastError).toBe("RuntimeError: boom");

    const stranded = applyAgentEvent(initialGraphState(), { type: "cancelled", message: "paused" });
    expect(stranded.running).toBe(false);
    const closed = applyAgentEvent(
      applyAgentEvent(initialGraphState(), { type: "node_start", node: "model", ts: 1 }),
      { type: "state", status: "completed", pending: { approvals: [], question: null } });
    expect(closed.nodes.model.status).toBe("completed");
    expect(closed.activeNodes).toEqual([]);
  });
});

describe("applyAgentEvent — traceLog", () => {
  it("pairs tool calls with results, measuring duration and keeping approval outcomes", () => {
    const g = run([
      { type: "tool_calls", node: "model", ts: 100, calls: [{ id: "c1", name: "comment", args: { number: 7, body: "hi" } }] },
      { type: "tool_result", id: "c1", name: "comment", node: "tools", ts: 340, content: "Commented on #7.", status: "ok" },
      { type: "tool_calls", node: "model", ts: 400, calls: [{ id: "c2", name: "close_issue", args: { number: 5 } }] },
      { type: "tool_result", id: "c2", name: "close_issue", node: "tools", ts: 460, content: "User rejected: keep it open", status: "rejected" },
      { type: "tool_calls", node: "model", ts: 500, calls: [{ id: "c3", name: "read_file", args: { path: "x.md" } }] },
      { type: "tool_result", id: "c3", name: "read_file", node: "tools", ts: 520, content: "Couldn't read x.md: 404", status: "error" },
    ]);
    const tools = g.trace.filter((e) => e.kind === "tool");
    expect(tools).toHaveLength(3);
    expect(tools[0]).toMatchObject({ tool: "comment", callId: "c1", status: "ok", durationMs: 240, node: "tools" });
    expect(tools[1]).toMatchObject({ tool: "close_issue", status: "rejected", durationMs: 60 });
    expect(tools[2]).toMatchObject({ tool: "read_file", status: "error", durationMs: 20 }); // errors stay errors
    expect(tools[0].result).toBe("Commented on #7.");
    expect(tools[0].args).toEqual({ number: 7, body: "hi" });
  });

  it("records interrupts, guardrails and ignores events it does not know", () => {
    const g = run([
      { type: "interrupt", node: "tools", ts: 5, kind: "question", question: "Which repo?", interrupt_id: "i9" },
      { type: "guardrail", action: "redacted", count: 2 },
      { type: "narration", content: "hello" },
    ]);
    expect(g.trace.map((e) => e.kind)).toEqual(["interrupt", "guardrail"]);
    expect(g.trace[0].interrupt).toMatchObject({ kind: "question", question: "Which repo?", interruptId: "i9" });
    expect(g.trace[1].tone).toBe("warn");
  });
});

describe("layoutGraph", () => {
  it("layers nodes top-to-bottom from __start__ and is deterministic", () => {
    const first = layoutGraph(TOPOLOGY);
    expect(first).toEqual(layoutGraph(TOPOLOGY));
    expect(Object.keys(first)).toHaveLength(TOPOLOGY.nodes.length);
    expect(first["__start__"].y).toBeLessThan(first.model.y);
    expect(first.model.y).toBeLessThan(first.tools.y);
    // The conditional exit shares the executor's layer.
    expect(first.tools.y).toBe(first["__end__"].y);
    // A single chain: one column. React Flow anchors top-left, so each node is
    // offset by half its width — the spine (x + half-width) is visually centered.
    expect(first["__start__"].x).toBe(-48);  // 96px pill
    expect(first.model.x).toBe(-100);        // 200px card
    expect(first["__start__"].x + 48).toBe(first.model.x + 100);
  });

  it("spreads parallel nodes within a layer and survives a missing __start__", () => {
    const pos = layoutGraph(TOPOLOGY);
    expect(pos.tools.x).toBeLessThan(0);
    expect(pos["__end__"].x).toBeGreaterThan(0);

    const headless: GraphTopology = {
      nodes: [
        { id: "model", label: "Agent", kind: "agent", phase: null, tools: [] },
        { id: "tools", label: "Tools", kind: "tools", phase: null, tools: [] },
        { id: "__end__", label: "End", kind: "exit", phase: null, tools: [] },
      ],
      edges: [
        { source: "model", target: "tools", conditional: true },
        { source: "model", target: "__end__", conditional: true },
      ],
      tools: [],
    };
    const laid = layoutGraph(headless);
    expect(laid.model.y).toBe(0);
    expect(laid.tools.y).toBe(104);
    expect(laid.tools.x).toBeLessThan(laid["__end__"].x);
    expect(layoutGraph(null)).toEqual({});
  });
});

describe("fmtMs", () => {
  it("formats milliseconds and seconds", () => {
    expect(fmtMs(820)).toBe("820ms");
    expect(fmtMs(1840)).toBe("1.8s");
    expect(fmtMs(null)).toBe("");
  });
});

describe("TraceLog", () => {
  it("renders steps and expands a tool row to its args and result", () => {
    const g = run([
      { type: "tool_calls", node: "model", ts: 100, calls: [{ id: "c1", name: "comment", args: { number: 7, body: "hi" } }] },
      { type: "tool_result", id: "c1", name: "comment", node: "tools", ts: 340, content: "Commented on #7.", status: "ok" },
    ]);
    render(<TraceLog trace={g.trace} labels={{ model: "Agent", tools: "Tools" }} />);
    expect(screen.getByText("Trace")).toBeTruthy();
    expect(screen.getByText(/Comment on #7/)).toBeTruthy();
    expect(screen.queryByText(/"number": 7/)).toBeNull(); // collapsed by default
    fireEvent.click(screen.getByRole("button", { expanded: false }));
    expect(screen.getByText(/"number": 7/)).toBeTruthy();
    expect(screen.getByText("Commented on #7.")).toBeTruthy();
  });
});

describe("NodeDrawer", () => {
  it("shows the node's tools, their approval gate, and its latest payload", () => {
    const g = run([
      { type: "node_start", node: "tools", ts: 1 },
      { type: "tool_calls", node: "model", ts: 2, calls: [{ id: "c1", name: "comment", args: { number: 7, body: "hi" } }] },
      { type: "interrupt", node: "tools", ts: 3, kind: "tool_approval", action: "comment", payload: { number: 7, body: "hi" }, interrupt_id: "i1" },
    ]);
    render(<NodeDrawer topology={TOPOLOGY} nodeId="tools" run={g.nodes.tools} trace={g.trace} onClose={() => {}} />);
    expect(screen.getByRole("dialog", { name: "Tools node" })).toBeTruthy();
    expect(screen.getAllByText("comment").length).toBeGreaterThan(0);
    expect(screen.getByText("read-only")).toBeTruthy();
    expect(screen.getAllByText("approval").length).toBeGreaterThan(0);
    expect(screen.getByText(/Waiting to run comment/)).toBeTruthy();
  });
});