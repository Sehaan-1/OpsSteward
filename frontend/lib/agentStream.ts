// The execution visualizer's state machine — the "useAgentStream" layer.
//
// The SSE plumbing (fetch + ReadableStream reader, model/token headers, abort
// handling) already lives in api.ts `stream()` and `useMission`, so there is
// exactly one connection per mission — the same stream that drives the feed.
// This module folds the node-lifecycle events the backend adds on top
// (``node_start`` / ``node_end`` / ``interrupt`` / ``done``, plus ``node`` and
// ``ts`` attribution on tool events) into the two typed states the visualizer
// renders:
//
//   graphState — per-node run status and timings for the React Flow canvas
//   traceLog   — the ordered, inspectable record of what actually ran
//
// Everything is additive: unknown events are ignored, so a stream from an
// older backend simply leaves the graph idle.

import { GraphTopology } from "./api";

export type NodeStatus = "idle" | "running" | "completed" | "awaiting_approval" | "error";

export interface NodeRun {
  status: NodeStatus;
  /** How many times this node ran across the whole mission (resumes included). */
  runs: number;
  totalMs: number;
  lastMs: number | null;
  lastError: string | null;
  interrupts: number;
  lastAt: number | null;
}

export type TraceStatus = "running" | "ok" | "error" | "pending" | "rejected" | "edited" | "responded";

export interface TraceEntry {
  id: string;
  /** Epoch ms — the backend's ``ts`` when available, else receipt time. */
  at: number;
  kind: "node" | "tool" | "interrupt" | "guardrail" | "system";
  node?: string;
  tool?: string;
  callId?: string;
  args?: Record<string, any> | null;
  result?: string | null;
  status?: TraceStatus;
  durationMs?: number | null;
  text?: string;
  tone?: "info" | "warn" | "error";
  interrupt?: {
    kind?: string | null; action?: string | null; payload?: Record<string, any> | null;
    question?: string | null; interruptId?: string | null; toolCallId?: string | null;
  };
}

export interface GraphState {
  running: boolean;
  startedAt: number | null;
  finishedAt: number | null;
  /** Wall time of the latest run segment, from the backend's ``done`` event. */
  totalMs: number | null;
  nodes: Record<string, NodeRun>;
  /** Nodes with a task in flight right now (a node can run several tasks). */
  activeNodes: string[];
  awaitingApproval: boolean;
  interrupts: number;
  trace: TraceEntry[];
}

export function initialGraphState(): GraphState {
  return {
    running: false, startedAt: null, finishedAt: null, totalMs: null, nodes: {},
    activeNodes: [], awaitingApproval: false, interrupts: 0, trace: [],
  };
}

let seq = 0;
const uid = () => `t${++seq}`;
const now = () => Date.now();

function runOf(state: GraphState, name: string): NodeRun {
  return state.nodes[name] ?? { status: "idle", runs: 0, totalMs: 0, lastMs: null, lastError: null, interrupts: 0, lastAt: null };
}

function withRun(state: GraphState, name: string, next: NodeRun): GraphState {
  return { ...state, nodes: { ...state.nodes, [name]: next } };
}

function withTrace(state: GraphState, entry: TraceEntry): GraphState {
  return { ...state, trace: [...state.trace, entry] };
}

/** Fold one SSE event into the graph state. Pure — safe in a reducer. */
export function applyAgentEvent(state: GraphState, ev: any): GraphState {
  switch (ev?.type) {
    case "thread":
      return { ...state, running: true, startedAt: state.startedAt ?? now(), finishedAt: null };

    case "node_start": {
      const at: number = ev.ts ?? now();
      const prev = runOf(state, ev.node);
      // A node already in flight is the same phase (parallel tasks, or a
      // replayed event) — count the run once.
      const again = state.activeNodes.includes(ev.node);
      let next = withRun(state, ev.node, { ...prev, status: "running", runs: prev.runs + (again ? 0 : 1), lastError: null, lastAt: at });
      const activeNodes = again ? next.activeNodes : [...next.activeNodes, ev.node];
      next = { ...next, activeNodes, running: true, finishedAt: null, awaitingApproval: false };
      return again ? next : withTrace(next, { id: uid(), at, kind: "node", node: ev.node, status: "running" });
    }

    case "node_end": {
      const at: number = ev.ts ?? now();
      const prev = runOf(state, ev.node);
      // An interrupted node is paused, not done: it stays amber until the run resumes.
      // (`interrupted` drives the status only — pauses are counted once, by the
      // `interrupt` event that precedes it.)
      const status: NodeStatus = ev.error ? "error" : ev.interrupted ? "awaiting_approval" : "completed";
      const next = withRun(state, ev.node, {
        ...prev, status,
        totalMs: prev.totalMs + (ev.duration_ms || 0),
        lastMs: ev.duration_ms ?? null,
        lastError: ev.error ?? null,
        lastAt: at,
      });
      return withTrace(
        { ...next, activeNodes: next.activeNodes.filter((n) => n !== ev.node) },
        { id: uid(), at, kind: "node", node: ev.node, status: status === "error" ? "error" : "ok",
          durationMs: ev.duration_ms ?? null, text: ev.error ?? undefined },
      );
    }

    case "interrupt": {
      const at: number = ev.ts ?? now();
      let next: GraphState = { ...state, awaitingApproval: true };
      if (ev.node) {
        const prev = runOf(state, ev.node);
        next = withRun(next, ev.node, { ...prev, status: "awaiting_approval", interrupts: prev.interrupts + 1, lastAt: at });
      }
      const what = ev.question ? `Asks: ${ev.question}` : `Wants to run ${ev.action}`;
      return withTrace(next, {
        id: uid(), at, kind: "interrupt", node: ev.node, status: "pending", text: what,
        interrupt: { kind: ev.kind ?? null, action: ev.action ?? null, payload: ev.payload ?? null,
                     question: ev.question ?? null, interruptId: ev.interrupt_id ?? null, toolCallId: ev.tool_call_id ?? null },
      });
    }

    case "tool_calls": {
      const at: number = ev.ts ?? now();
      let next = state;
      for (const c of ev.calls ?? []) {
        next = withTrace(next, { id: uid(), at, kind: "tool", node: ev.node, tool: c.name,
                                 callId: c.id, args: c.args ?? null, status: "running" });
      }
      return next;
    }

    case "tool_result": {
      const at: number = ev.ts ?? now();
      const status: TraceStatus = ev.status === "rejected" || ev.status === "edited" || ev.status === "error"
        ? ev.status : "ok";
      const trace = state.trace.slice();
      for (let i = trace.length - 1; i >= 0; i--) {
        const e = trace[i];
        if (e.kind === "tool" && e.callId === ev.id && e.status === "running") {
          trace[i] = { ...e, node: ev.node ?? e.node, result: ev.content ?? null, status,
                       durationMs: ev.ts != null && e.at != null ? Math.max(0, ev.ts - e.at) : null };
          return { ...state, trace };
        }
      }
      // A result without its call (e.g. rebuilt after a reload) still lands in the log.
      return withTrace(state, { id: uid(), at, kind: "tool", node: ev.node, tool: ev.name, callId: ev.id,
                                result: ev.content ?? null, status });
    }

    case "guardrail": {
      const text = ev.action === "redacted"
        ? `Guardrail masked ${ev.count} piece${ev.count === 1 ? "" : "s"} of personal data before the model saw them.`
        : `Guardrail blocked a phrase: “${ev.phrase}”.`;
      return withTrace(state, { id: uid(), at: now(), kind: "guardrail", text, tone: "warn" });
    }

    case "state": {
      // The closing snapshot of a stream segment: nothing is mid-flight anymore.
      const awaiting = ev.status === "awaiting_approval" || ev.status === "awaiting_answer";
      const nodes = { ...state.nodes };
      for (const name of state.activeNodes) {
        const prev = nodes[name];
        if (prev) nodes[name] = { ...prev, status: awaiting ? "awaiting_approval" : prev.status === "running" ? "completed" : prev.status };
      }
      return { ...state, nodes, activeNodes: [], running: false, awaitingApproval: awaiting };
    }

    case "cancelled":
      return withTrace({ ...state, running: false, activeNodes: [] },
        { id: uid(), at: now(), kind: "system", text: ev.message ?? "Paused", tone: "info" });

    case "error":
      return withTrace({ ...state, running: false },
        { id: uid(), at: now(), kind: "system", text: ev.content ?? "Stream error", tone: "error" });

    case "done": {
      const at = now();
      const totalMs = ev.total_ms ?? (state.startedAt != null ? at - state.startedAt : null);
      return withTrace({ ...state, running: false, finishedAt: at, totalMs, activeNodes: [] },
        { id: uid(), at, kind: "system", tone: "info",
          text: totalMs != null ? `Run finished in ${(totalMs / 1000).toFixed(1)}s` : "Run finished" });
    }

    default:
      return state;
  }
}

/** ``820`` → ``820ms`` · ``1840`` → ``1.8s`` */
export function fmtMs(ms?: number | null): string {
  if (ms == null) return "";
  return ms < 1000 ? `${ms}ms` : `${(ms / 1000).toFixed(1)}s`;
}

// --- Layout --------------------------------------------------------------------
// One deterministic top-to-bottom pass: layers by BFS depth from __start__,
// nodes spread horizontally inside a layer. The graph is small and fixed (an
// agent loop with middleware), so a computed layout beats a layout engine —
// and back edges (tools → before_model) simply curve back up.
export interface Point { x: number; y: number }

const COL_GAP = 248;
const ROW_GAP = 104;
// React Flow anchors a node at its top-left corner, so each node is shifted
// back by half its rendered width to keep the vertical spine visually
// centered. Keep in sync with ExecutionGraph's `w-[200px]` cards and
// `w-[96px]` entry/exit pills.
const CARD_HALF_W = 100;
const PILL_HALF_W = 48;

export function layoutGraph(topology: GraphTopology | null): Record<string, Point> {
  const positions: Record<string, Point> = {};
  if (!topology?.nodes?.length) return positions;
  const outgoing = new Map<string, string[]>();
  for (const e of topology.edges) {
    const list = outgoing.get(e.source) ?? [];
    list.push(e.target);
    outgoing.set(e.source, list);
  }
  const depth = new Map<string, number>();
  const root = topology.nodes.some((n) => n.id === "__start__") ? "__start__" : topology.nodes[0].id;
  depth.set(root, 0);
  const queue = [root];
  for (let i = 0; i < queue.length; i++) {
    const id = queue[i];
    for (const next of outgoing.get(id) ?? []) {
      if (depth.has(next)) continue;
      depth.set(next, (depth.get(id) ?? 0) + 1);
      queue.push(next);
    }
  }
  // Defensive: anything unreachable (no __start__, disconnected node) gets the last layer.
  const maxDepth = Math.max(0, ...depth.values());
  const layers = new Map<number, string[]>();
  const kinds = new Map(topology.nodes.map((n) => [n.id, n.kind]));
  for (const n of topology.nodes) {
    const d = depth.get(n.id) ?? maxDepth + 1;
    const list = layers.get(d) ?? [];
    list.push(n.id);
    layers.set(d, list);
  }
  for (const [d, ids] of layers) {
    ids.forEach((id, i) => {
      const center = (i - (ids.length - 1) / 2) * COL_GAP;
      const kind = kinds.get(id);
      const half = kind === "entry" || kind === "exit" ? PILL_HALF_W : CARD_HALF_W;
      positions[id] = { x: center - half, y: d * ROW_GAP };
    });
  }
  return positions;
}