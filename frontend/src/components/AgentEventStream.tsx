import { useEffect, useRef } from "react";
import type { StreamEvent } from "../hooks/useAgentStream";
import type { EventPhase, ConnectionStatus } from "../types";
import { toTimestamp } from "../lib/time";

interface AgentEventStreamProps {
  events: StreamEvent[];
  connection: ConnectionStatus;
  onClear: () => void;
}

const AI_LABEL = "✨ AI-drafted";

/** Per-phase color coding for the terminal lines. */
const PHASE_STYLE: Record<EventPhase, { text: string; label: string }> = {
  MONITOR: { text: "text-amber-300", label: "MONITOR" },
  CALCULATE: { text: "text-cyan-300", label: "CALC" },
  EXECUTE: { text: "text-emerald-300", label: "EXEC" },
  ALERT: { text: "text-rose-300", label: "ALERT" },
  INFO: { text: "text-slate-400", label: "INFO" },
  DONE: { text: "text-violet-300", label: "DONE" },
};

function phaseStyle(phase: string) {
  return (
    PHASE_STYLE[phase as EventPhase] ?? {
      text: "text-slate-300",
      label: phase,
    }
  );
}

/** True for a line drafted live by Qwen (Alibaba Cloud DashScope). */
function isAiDrafted(evt: StreamEvent): boolean {
  return (evt.data as Record<string, unknown> | undefined)?.type === "AI_DRAFTED";
}

/** Right column: scrollable, terminal-like agent thought-trace stream. */
export function AgentEventStream({
  events,
  connection,
  onClear,
}: AgentEventStreamProps) {
  const scrollRef = useRef<HTMLDivElement>(null);

  // Auto-scroll to the newest line as events arrive.
  useEffect(() => {
    const el = scrollRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [events.length]);

  const aiDraftedCount = events.filter(isAiDrafted).length;

  return (
    <section className="flex h-full flex-col rounded-2xl border border-slate-800 bg-slate-900/40">
      <div className="flex items-center justify-between border-b border-slate-800 px-4 py-3">
        <div className="flex items-center gap-2">
          <div className="flex gap-1.5">
            <span className="h-3 w-3 rounded-full bg-rose-500/70" />
            <span className="h-3 w-3 rounded-full bg-amber-500/70" />
            <span className="h-3 w-3 rounded-full bg-emerald-500/70" />
          </div>
          <h2 className="ml-2 text-sm font-semibold uppercase tracking-wider text-slate-400">
            Agent Event Stream
          </h2>
        </div>
        <div className="flex items-center gap-3">
          {aiDraftedCount > 0 && (
            <span
              className="rounded-full border border-violet-500/30 bg-violet-500/10 px-2 py-0.5 text-[11px] font-medium text-violet-300"
              title="Messages drafted live by Qwen via Alibaba Cloud DashScope"
            >
              {AI_LABEL} × {aiDraftedCount}
            </span>
          )}
          <span className="text-xs text-slate-500">{events.length} events</span>
          <button
            onClick={onClear}
            className="rounded-md border border-slate-700 px-2 py-1 text-xs text-slate-400 transition hover:bg-slate-800 hover:text-slate-200"
          >
            Clear
          </button>
        </div>
      </div>

      <div
        ref={scrollRef}
        className="flex-1 overflow-y-auto scroll-smooth p-4 font-mono text-[13px] leading-relaxed"
      >
        {events.length === 0 ? (
          <div className="flex h-full items-center justify-center text-center text-slate-600">
            <p>
              {connection === "open"
                ? "Connected. Waiting for agent activity…"
                : "Awaiting connection…"}
            </p>
          </div>
        ) : (
          events.map((evt) => {
            const style = phaseStyle(evt.phase);
            const aiDrafted = isAiDrafted(evt);
            return (
              <div
                key={evt.localId}
                className="flex animate-fade-in items-start gap-3 py-0.5"
              >
                <span className="shrink-0 select-none text-slate-600">
                  {toTimestamp(evt.timestamp || evt.receivedAt)}
                </span>
                <span
                  className={`w-14 shrink-0 select-none font-semibold ${style.text}`}
                >
                  {style.label}
                </span>
                <span className="min-w-0 flex-1 text-slate-200">
                  <span className="text-slate-500">{evt.agent}</span>{" "}
                  <span className="text-slate-400">›</span> {evt.message}
                  {aiDrafted && (
                    <span className="ml-2 text-violet-400">{AI_LABEL}</span>
                  )}
                </span>
              </div>
            );
          })
        )}
      </div>
    </section>
  );
}
