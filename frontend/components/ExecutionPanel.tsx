"use client";

// The execution visualizer panel: live LangGraph canvas on top, trace log
// below, node inspector on click. The topology is fetched once from
// GET /missions/graph; the run state comes from the mission's SSE stream via
// useMission (ui.graph) — one connection, no polling.

import dynamic from "next/dynamic";
import { useEffect, useMemo, useState } from "react";
import { Check, Hand, LoaderCircle, Workflow } from "lucide-react";
import { GraphTopology, getJSON } from "../lib/api";
import { GraphState, fmtMs } from "../lib/agentStream";
import NodeDrawer from "./NodeDrawer";
import TraceLog from "./TraceLog";

// @xyflow/react measures the DOM, so it loads client-side only.
const ExecutionGraph = dynamic(() => import("./ExecutionGraph"), {
  ssr: false,
  loading: () => <div className="flex h-full items-center justify-center text-xs text-stone-400">Loading canvas…</div>,
});

export default function ExecutionPanel({ graph, className = "" }: { graph: GraphState; className?: string }) {
  const [topology, setTopology] = useState<GraphTopology | null>(null);
  const [selected, setSelected] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    getJSON<GraphTopology>("/missions/graph").then((t) => { if (live) setTopology(t); }).catch(() => { /* backend down */ });
    return () => { live = false; };
  }, []);

  const labels = useMemo(() => Object.fromEntries((topology?.nodes ?? []).map((n) => [n.id, n.label])), [topology]);
  const activeLabels = graph.activeNodes.map((id) => labels[id] ?? id);

  return (
    <div className={`card flex h-full min-h-0 flex-col overflow-hidden !p-0 ${className}`}>
      <div className="flex items-center gap-2 border-b border-stone-100 px-3 py-2">
        <Workflow className="h-3.5 w-3.5 shrink-0 text-lavender-600" aria-hidden="true" />
        <span className="text-[11px] font-semibold uppercase tracking-wide text-stone-500">Execution</span>
        <span className="ml-auto flex min-w-0 items-center gap-1.5 text-[11px]">
          {graph.awaitingApproval ? (
            <span className="flex items-center gap-1 text-amber-700"><Hand className="h-3 w-3" aria-hidden="true" /> Waiting on you</span>
          ) : graph.running ? (
            <span className="flex min-w-0 items-center gap-1 text-coral-700">
              <LoaderCircle className="h-3 w-3 shrink-0 animate-spin" aria-hidden="true" />
              <span className="truncate">{activeLabels.length ? activeLabels.join(" · ") : "Running"}…</span>
            </span>
          ) : graph.totalMs != null ? (
            <span className="flex items-center gap-1 text-emerald-700"><Check className="h-3 w-3" aria-hidden="true" /> {fmtMs(graph.totalMs)}</span>
          ) : (
            <span className="text-stone-400">Idle</span>
          )}
        </span>
      </div>

      <div className="relative min-h-0 flex-[3]">
        {topology ? (
          <ExecutionGraph topology={topology} graph={graph} selected={selected} onSelect={setSelected} />
        ) : (
          <div className="flex h-full items-center justify-center px-4 text-center text-xs text-stone-400">
            The graph topology loads with the backend.
          </div>
        )}
        {topology && selected && (
          <NodeDrawer topology={topology} nodeId={selected} run={graph.nodes[selected]} trace={graph.trace} onClose={() => setSelected(null)} />
        )}
      </div>

      <div className="min-h-0 flex-[2] border-t border-stone-100">
        <TraceLog trace={graph.trace} labels={labels} />
      </div>
    </div>
  );
}