"use client";

// The trace drawer: every node transition, tool call (args → result), approval
// pause and guardrail hit, in order — collapsible rows synced with the graph.
// Tool rows show measured latency (the backend timestamps both ends), approval
// status (ok / edited / rejected) and the raw JSON on demand.

import { useEffect, useRef, useState } from "react";
import { Check, ChevronDown, ChevronRight, CircleDot, Hand, Info, LoaderCircle, ShieldAlert, TriangleAlert, Wrench } from "lucide-react";
import { describeCall } from "../lib/api";
import { TraceEntry, fmtMs } from "../lib/agentStream";

function StatusIcon({ status }: { status?: string }) {
  if (status === "running") return <LoaderCircle className="h-3 w-3 shrink-0 animate-spin text-coral-500" aria-label="running" />;
  if (status === "pending") return <Hand className="h-3 w-3 shrink-0 text-amber-600" aria-label="waiting on you" />;
  if (status === "rejected") return <TriangleAlert className="h-3 w-3 shrink-0 text-coral-500" aria-label="rejected" />;
  if (status === "edited") return <Check className="h-3 w-3 shrink-0 text-sky-600" aria-label="edited then approved" />;
  if (status === "error") return <TriangleAlert className="h-3 w-3 shrink-0 text-coral-600" aria-label="error" />;
  if (status === "ok") return <Check className="h-3 w-3 shrink-0 text-emerald-600" aria-label="ok" />;
  return <CircleDot className="h-3 w-3 shrink-0 text-stone-300" aria-hidden="true" />;
}

function entryText(e: TraceEntry, labels: Record<string, string>): string {
  switch (e.kind) {
    case "node": return `${labels[e.node ?? ""] ?? e.node} ${e.status === "running" ? "started" : e.text ? `— ${e.text}` : "finished"}`;
    case "tool": return describeCall(e.tool ?? "?", e.args ?? {});
    case "interrupt": return e.text ?? "Paused for you";
    default: return e.text ?? "";
  }
}

function Row({ e, labels, open, onToggle }: { e: TraceEntry; labels: Record<string, string>; open: boolean; onToggle: () => void }) {
  const expandable = e.kind === "tool" || e.kind === "interrupt";
  const icon = e.kind === "tool" ? <Wrench className="h-3 w-3 shrink-0 text-stone-400" aria-hidden="true" />
    : e.kind === "interrupt" ? <Hand className="h-3 w-3 shrink-0 text-amber-600" aria-hidden="true" />
    : e.kind === "guardrail" ? <ShieldAlert className="h-3 w-3 shrink-0 text-amber-600" aria-hidden="true" />
    : e.kind === "system" ? <Info className={`h-3 w-3 shrink-0 ${e.tone === "error" ? "text-coral-600" : "text-stone-400"}`} aria-hidden="true" />
    : <StatusIcon status={e.status} />;
  const body = (
    <>
      <span className="flex min-w-0 flex-1 items-center gap-1.5">
        {expandable
          ? <span className="min-w-0 truncate">{open ? <ChevronDown className="h-3 w-3 shrink-0 text-stone-400" aria-hidden="true" /> : <ChevronRight className="h-3 w-3 shrink-0 text-stone-400" aria-hidden="true" />}</span>
          : null}
        {icon}
        <span className={`min-w-0 truncate text-[12px] ${e.kind === "node" ? "font-medium text-stone-600" : "text-stone-800"} ${e.status === "rejected" ? "text-stone-400 line-through" : ""} ${e.tone === "error" ? "text-coral-700" : ""}`}
              title={entryText(e, labels)}>{entryText(e, labels)}</span>
      </span>
      {e.kind === "node" && e.node && <span className="shrink-0 font-mono text-[10px] text-stone-300">{e.node.split(".").pop()}</span>}
      {e.durationMs != null && e.kind !== "interrupt" && (
        <span className="tabular shrink-0 rounded-full bg-stone-100 px-1.5 py-px text-[10px] font-medium text-stone-500">{fmtMs(e.durationMs)}</span>
      )}
      {expandable && open && (
        <span className="block w-full space-y-1.5 pb-1 pt-0.5">
          {e.kind === "tool" && e.args != null && (
            <span className="block">
              <span className="block text-[10px] font-semibold uppercase tracking-wide text-stone-400">args</span>
              <pre className="max-h-28 overflow-auto whitespace-pre-wrap break-words rounded-lg bg-stone-50 p-2 font-mono text-[10.5px] text-stone-700">{JSON.stringify(e.args, null, 1)}</pre>
            </span>
          )}
          {e.interrupt?.question != null && (
            <span className="block text-[11px] text-amber-800">{e.interrupt.question}</span>
          )}
          {e.interrupt?.payload != null && Object.keys(e.interrupt.payload).length > 0 && (
            <span className="block">
              <span className="block text-[10px] font-semibold uppercase tracking-wide text-stone-400">payload</span>
              <pre className="max-h-28 overflow-auto whitespace-pre-wrap break-words rounded-lg bg-amber-50/60 p-2 font-mono text-[10.5px] text-stone-700">{JSON.stringify(e.interrupt.payload, null, 1)}</pre>
            </span>
          )}
          {e.result != null && (
            <span className="block">
              <span className="block text-[10px] font-semibold uppercase tracking-wide text-stone-400">result</span>
              <pre className="max-h-32 overflow-auto whitespace-pre-wrap break-words rounded-lg bg-stone-50 p-2 font-mono text-[10.5px] text-stone-700">{e.result.slice(0, 4000)}</pre>
            </span>
          )}
        </span>
      )}
    </>
  );
  return expandable ? (
    <li>
      <button type="button" onClick={onToggle} aria-expanded={open}
              className="flex w-full flex-wrap items-center gap-1.5 rounded-lg px-1.5 py-1 text-left hover:bg-stone-50">
        {body}
      </button>
    </li>
  ) : (
    <li className="flex flex-wrap items-center gap-1.5 px-1.5 py-1">{body}</li>
  );
}

export default function TraceLog({ trace, labels }: { trace: TraceEntry[]; labels: Record<string, string> }) {
  const [open, setOpen] = useState<string | null>(null);
  const [collapsed, setCollapsed] = useState(false);
  const scroll = useRef<HTMLDivElement>(null);

  // Follow the action, like a tail -f.
  useEffect(() => {
    const el = scroll.current;
    if (el && !collapsed) el.scrollTop = el.scrollHeight;
  }, [trace.length, collapsed]);

  const steps = trace.filter((e) => e.kind === "tool" || e.kind === "interrupt").length;
  return (
    <div className="flex h-full min-h-0 flex-col">
      <button type="button" onClick={() => setCollapsed((v) => !v)} aria-expanded={!collapsed}
              className="flex items-center gap-1.5 px-3 py-1.5 text-left text-[11px] font-semibold uppercase tracking-wide text-stone-500 hover:text-ink">
        {collapsed ? <ChevronRight className="h-3 w-3" aria-hidden="true" /> : <ChevronDown className="h-3 w-3" aria-hidden="true" />}
        Trace <span className="font-normal normal-case text-stone-400">· {steps} step{steps === 1 ? "" : "s"}</span>
        {trace.some((e) => e.tone === "error") && <span className="ml-auto h-1.5 w-1.5 rounded-full bg-coral-500" aria-label="errors in trace" />}
      </button>
      {!collapsed && (
        <div ref={scroll} className="min-h-0 flex-1 overflow-y-auto px-2 pb-2 scrollbar-none">
          {trace.length === 0
            ? <p className="px-1.5 py-2 text-[12px] text-stone-400">Nothing yet — the steward is reading the board.</p>
            : <ul className="divide-y divide-stone-100/70">{trace.map((e) => (
                <Row key={e.id} e={e} labels={labels} open={open === e.id} onToggle={() => setOpen(open === e.id ? null : e.id)} />
              ))}</ul>}
        </div>
      )}
    </div>
  );
}