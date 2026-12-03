"use client";

// Click any node on the canvas: what it is, how long it has taken, the tools
// bound to it (with the approval gate flagged), and its latest execution
// payload — args, result, or the paused approval.

import { useEffect } from "react";
import { Bot, CircleDot, Hand, ShieldCheck, SlidersHorizontal, Wrench, X } from "lucide-react";
import { GraphNodeKind, GraphTopology } from "../lib/api";
import { NodeRun, TraceEntry, fmtMs } from "../lib/agentStream";

const KIND_ICON: Record<GraphNodeKind, any> = {
  agent: Bot, tools: Wrench, approval: ShieldCheck, middleware: SlidersHorizontal,
  entry: CircleDot, exit: CircleDot, custom: CircleDot,
};

const KIND_BLURB: Partial<Record<GraphNodeKind, string>> = {
  agent: "The model reasons about the board and chooses the next tools.",
  tools: "Executes tool calls. Gated actions pause here until you decide.",
  approval: "The human-in-the-loop gate — risky actions stop here first.",
  middleware: "Context and cost guardrails around each model call.",
};

const STATUS_LABEL: Record<string, { label: string; cls: string }> = {
  idle: { label: "Idle", cls: "border-stone-200 bg-stone-50 text-stone-600" },
  running: { label: "Running", cls: "border-coral-200 bg-coral-50 text-coral-700" },
  completed: { label: "Completed", cls: "border-emerald-200 bg-emerald-50 text-emerald-700" },
  awaiting_approval: { label: "Waiting on you", cls: "border-amber-200 bg-amber-50 text-amber-800" },
  error: { label: "Error", cls: "border-coral-300 bg-coral-50 text-coral-800" },
};

export default function NodeDrawer({ topology, nodeId, run, trace, onClose }: {
  topology: GraphTopology; nodeId: string; run?: NodeRun; trace: TraceEntry[]; onClose: () => void;
}) {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  const def = topology.nodes.find((n) => n.id === nodeId);
  if (!def) return null;
  const Icon = KIND_ICON[def.kind] ?? CircleDot;
  const catalog = new Map(topology.tools.map((t) => [t.name, t]));
  const status = STATUS_LABEL[run?.status ?? "idle"] ?? STATUS_LABEL.idle;
  const last = [...trace].reverse().find((e) =>
    e.node === nodeId && (e.kind === "tool" || e.kind === "interrupt"));

  return (
    <div className="absolute inset-0 z-20 flex justify-end bg-black/25" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <aside role="dialog" aria-modal="true" aria-label={`${def.label} node`}
             className="flex h-full w-full max-w-[330px] flex-col border-l border-white/40 bg-white/90 shadow-lift animate-slide-in">
        <header className="flex items-start gap-2.5 border-b border-stone-100 px-4 py-3">
          <Icon className="mt-0.5 h-4 w-4 shrink-0 text-lavender-600" aria-hidden="true" />
          <div className="min-w-0 flex-1">
            <h3 className="truncate text-sm font-semibold text-ink">{def.label}</h3>
            <p className="truncate font-mono text-[10.5px] text-stone-400" title={def.id}>{def.id}</p>
          </div>
          <button type="button" onClick={onClose} className="rounded-full p-1 text-stone-500 hover:bg-stone-100" aria-label="Close node inspector">
            <X className="h-4 w-4" aria-hidden="true" />
          </button>
        </header>

        <div className="min-h-0 flex-1 space-y-4 overflow-y-auto px-4 py-3">
          <section className="space-y-2">
            <div className="flex flex-wrap items-center gap-1.5">
              <span className={`chip ${status.cls}`}>{status.label}</span>
              {run && run.runs > 0 && <span className="chip border-stone-200 bg-white text-stone-600">{run.runs} run{run.runs === 1 ? "" : "s"}</span>}
              {run && run.totalMs > 0 && <span className="chip border-stone-200 bg-white tabular text-stone-600">{fmtMs(run.totalMs)} total</span>}
              {run?.lastMs != null && <span className="chip border-stone-200 bg-white tabular text-stone-600">last {fmtMs(run.lastMs)}</span>}
            </div>
            {KIND_BLURB[def.kind] && <p className="text-[12px] leading-relaxed text-stone-600">{KIND_BLURB[def.kind]}</p>}
            {run?.lastError && <p className="rounded-lg bg-coral-50 px-2 py-1.5 text-[11.5px] text-coral-800">{run.lastError}</p>}
          </section>

          {def.tools.length > 0 && (
            <section>
              <h4 className="text-[10.5px] font-semibold uppercase tracking-wide text-stone-500">
                Bound tools · {def.tools.length}{topology.mcp?.enabled ? ` · ${topology.mcp.tools.length} via MCP` : ""}
              </h4>
              <ul className="mt-1.5 space-y-1.5">
                {def.tools.map((name) => {
                  const tool = catalog.get(name);
                  const gated = tool?.gated ?? false;
                  return (
                    <li key={name} className="rounded-lg border border-stone-100 bg-white/70 px-2 py-1.5">
                      <div className="flex items-center gap-1.5">
                        <span className="truncate font-mono text-[11.5px] font-medium text-ink">{name}</span>
                        <span className={`ml-auto shrink-0 rounded-full px-1.5 py-px text-[9.5px] font-semibold uppercase tracking-wide ${
                          gated ? "bg-amber-50 text-amber-700" : "bg-emerald-50 text-emerald-700"}`}>
                          {gated ? "approval" : "read-only"}
                        </span>
                        {tool?.source === "mcp" && <span className="shrink-0 rounded-full bg-lavender-50 px-1.5 py-px text-[9.5px] font-semibold uppercase tracking-wide text-lavender-700">mcp</span>}
                      </div>
                      {tool?.description && <p className="mt-0.5 line-clamp-2 text-[11px] leading-snug text-stone-500">{tool.description}</p>}
                    </li>
                  );
                })}
              </ul>
            </section>
          )}

          {last && (
            <section>
              <h4 className="text-[10.5px] font-semibold uppercase tracking-wide text-stone-500">Latest execution</h4>
              <div className="mt-1.5 rounded-lg border border-stone-100 bg-white/70 px-2 py-1.5 text-[12px]">
                {last.kind === "interrupt" ? (
                  <p className="flex items-start gap-1.5 text-amber-800">
                    <Hand className="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden="true" />
                    <span className="min-w-0">{last.interrupt?.question ?? `Waiting to run ${last.interrupt?.action}`}</span>
                  </p>
                ) : (
                  <p className="truncate text-stone-700" title={last.text}>{last.text}</p>
                )}
                {last.args != null && (
                  <pre className="mt-1 max-h-28 overflow-auto whitespace-pre-wrap break-words rounded bg-stone-50 p-1.5 font-mono text-[10.5px] text-stone-600">{JSON.stringify(last.args, null, 1)}</pre>
                )}
                {last.result != null && (
                  <pre className="mt-1 max-h-28 overflow-auto whitespace-pre-wrap break-words rounded bg-stone-50 p-1.5 font-mono text-[10.5px] text-stone-600">{last.result.slice(0, 2000)}</pre>
                )}
              </div>
            </section>
          )}
        </div>
      </aside>
    </div>
  );
}