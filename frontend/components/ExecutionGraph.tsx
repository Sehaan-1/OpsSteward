"use client";

// The live execution canvas: the compiled LangGraph topology (fetched once
// from GET /missions/graph) rendered with @xyflow/react, lit up by the node
// lifecycle events folded from the mission SSE stream (lib/agentStream).
//
// Read-only by design: pan, zoom and click to inspect — the layout is computed
// once (lib/agentStream `layoutGraph`) and nodes are not draggable, so the
// canvas always matches the graph the backend actually runs.

import { useMemo } from "react";
import "@xyflow/react/dist/style.css";
import { Background, Controls, Handle, Position, ReactFlow, type Edge, type Node, type NodeProps } from "@xyflow/react";
import { Bot, Check, CircleDot, Hand, LoaderCircle, ShieldCheck, SlidersHorizontal, TriangleAlert, Wrench } from "lucide-react";
import { GraphNodeDef, GraphNodeKind, GraphTopology } from "../lib/api";
import { GraphState, NodeRun, fmtMs, layoutGraph } from "../lib/agentStream";

const KIND_ICON: Record<GraphNodeKind, any> = {
  agent: Bot, tools: Wrench, approval: ShieldCheck, middleware: SlidersHorizontal,
  entry: CircleDot, exit: CircleDot, custom: CircleDot,
};

type CardData = { def: GraphNodeDef; run?: NodeRun };
type FlowNode = Node<CardData, "steward">;

function StewardCard({ data, selected }: NodeProps<FlowNode>) {
  const { def, run } = data as CardData;
  const status = run?.status ?? "idle";
  const Icon = KIND_ICON[def.kind] ?? CircleDot;
  const pill = def.kind === "entry" || def.kind === "exit";

  if (pill) {
    return (
      <div className={`flex h-7 w-[96px] items-center justify-center gap-1 rounded-full border bg-white/90 text-[11px] font-medium text-stone-500 shadow-sm
                       ${selected ? "border-ink/40" : "border-stone-200"}`}>
        {def.kind === "entry"
          ? <><Handle type="source" position={Position.Bottom} className="!h-1.5 !w-1.5 !border-0 !bg-stone-300" />{def.label}</>
          : <>{def.label}<Handle type="target" position={Position.Top} className="!h-1.5 !w-1.5 !border-0 !bg-stone-300" /></>}
      </div>
    );
  }

  const shell = status === "running" ? "border-coral-300 bg-coral-50/70 ring-2 ring-coral-200"
    : status === "awaiting_approval" ? "border-amber-300 bg-amber-50/80 ring-2 ring-amber-200"
    : status === "error" ? "border-coral-400 bg-coral-50"
    : status === "completed" ? "border-emerald-200 bg-white/90"
    : `border-stone-200 bg-white/90${selected ? " ring-2 ring-ink/20" : ""}`;

  return (
    <div className={`w-[200px] rounded-xl border px-2.5 py-1.5 shadow-sm transition-colors ${shell} ${selected && status !== "running" && status !== "awaiting_approval" ? "ring-2 ring-ink/20" : ""}`}>
      {def.kind !== "exit" && <Handle type="source" position={Position.Bottom} className="!h-1.5 !w-1.5 !border-0 !bg-stone-300" />}
      {def.kind !== "entry" && <Handle type="target" position={Position.Top} className="!h-1.5 !w-1.5 !border-0 !bg-stone-300" />}
      <div className="flex items-center gap-1.5">
        <Icon className={`h-3.5 w-3.5 shrink-0 ${status === "awaiting_approval" ? "text-amber-600" : status === "running" ? "text-coral-600"
          : status === "error" ? "text-coral-600" : def.kind === "agent" ? "text-lavender-600" : "text-stone-500"}`} aria-hidden="true" />
        <span className="truncate text-[12px] font-semibold text-ink" title={def.id}>{def.label}</span>
        <span className="ml-auto flex shrink-0 items-center gap-1">
          {run && run.runs > 1 && <span className="tabular text-[10px] text-stone-400">×{run.runs}</span>}
          {status === "running" && <LoaderCircle className="h-3.5 w-3.5 animate-spin text-coral-500" aria-label="running" />}
          {status === "completed" && run?.lastMs != null && <span className="tabular text-[10px] font-semibold text-emerald-700">{fmtMs(run.lastMs)}</span>}
          {status === "awaiting_approval" && <Hand className="h-3.5 w-3.5 text-amber-600" aria-label="awaiting approval" />}
          {status === "error" && <TriangleAlert className="h-3.5 w-3.5 text-coral-600" aria-label="error" />}
        </span>
      </div>
      <div className="mt-0.5 flex items-center gap-1 truncate text-[10px] text-stone-500">
        {def.phase && <span className="shrink-0">{def.phase.replaceAll("_", " ")}</span>}
        {def.kind === "tools" && <span className="truncate">{def.tools.length} tools · gated actions pause here</span>}
        {def.kind === "agent" && <span className="truncate">{def.tools.length} tools bound</span>}
        {def.kind === "approval" && <span className="truncate">human-in-the-loop gate</span>}
        {def.kind === "middleware" && !def.phase && <span className="truncate">guardrail</span>}
        {def.kind === "custom" && <span className="truncate">{def.id}</span>}
      </div>
    </div>
  );
}

const nodeTypes = { steward: StewardCard };

export default function ExecutionGraph({ topology, graph, selected, onSelect }: {
  topology: GraphTopology; graph: GraphState; selected: string | null; onSelect: (id: string | null) => void;
}) {
  const positions = useMemo(() => layoutGraph(topology), [topology]);
  const active = useMemo(() => new Set(graph.activeNodes), [graph.activeNodes]);

  const nodes = useMemo<FlowNode[]>(() => topology.nodes.map((n) => ({
    id: n.id, type: "steward", position: positions[n.id] ?? { x: 0, y: 0 },
    data: { def: n, run: graph.nodes[n.id] }, selected: selected === n.id,
  })), [topology, positions, graph.nodes, selected]);

  const edges = useMemo<Edge[]>(() => topology.edges.map((e, i) => {
    // Only the edge *into* the running node pulses — the transition that just
    // happened — so a running node's not-yet-taken outgoing edges stay still.
    const live = active.has(e.target);
    return {
      id: `${e.source}->${e.target}#${i}`, source: e.source, target: e.target, animated: live,
      style: live ? { stroke: "rgb(var(--c-coral-500))", strokeWidth: 1.8 }
                  : e.conditional ? { strokeDasharray: "5 3" } : undefined,
    };
  }), [topology, active]);

  return (
    <ReactFlow
      nodes={nodes} edges={edges} nodeTypes={nodeTypes}
      onNodeClick={(_, node) => onSelect(node.id)} onPaneClick={() => onSelect(null)}
      fitView fitViewOptions={{ padding: 0.14 }} minZoom={0.25} maxZoom={1.6}
      nodesDraggable={false} nodesConnectable={false} elevateNodesOnSelect={false} deleteKeyCode={null}
      aria-label="Agent execution graph"
    >
      <Background gap={18} size={1} color="rgb(0 0 0 / 0.05)" />
      <Controls showInteractive={false} />
    </ReactFlow>
  );
}