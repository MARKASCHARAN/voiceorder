import { useState } from "react";
import { Check, Copy, X } from "lucide-react";
import type { CallEventItem } from "../types/voiceorder";

interface Props {
  events: CallEventItem[];
  isOpen: boolean;
  title?: string;
  subtitle?: string;
  onClose: () => void;
}

export function TraceDrawer({
  events,
  isOpen,
  title = "Agent Trace & Error Analysis Drawer",
  subtitle = "Live tool invocations, LLM failovers, retries, and OTel trace IDs",
  onClose,
}: Props) {
  const [filter, setFilter] = useState<"all" | "errors" | "tools" | "turns">("all");
  const [copiedId, setCopiedId] = useState<string | null>(null);

  if (!isOpen) return null;

  const filtered = events.filter((ev) => {
    if (filter === "errors") {
      return ev.severity === "error" || ev.severity === "warning" || ev.event_type.includes("fallback");
    }
    if (filter === "tools") return ev.event_type.startsWith("tool:");
    if (filter === "turns") return ev.event_type === "turn_completed";
    return true;
  });

  function copyTrace(traceId: string) {
    navigator.clipboard.writeText(traceId);
    setCopiedId(traceId);
    window.setTimeout(() => setCopiedId(null), 1500);
  }

  return (
    <div className="fixed inset-0 z-50 flex justify-end bg-black/35 backdrop-blur-[2px]">
      <div className="flex h-full w-full max-w-2xl flex-col border-l border-[#EAE5DD] bg-white shadow-2xl">
        <div className="flex items-center justify-between border-b border-[#EAE5DD] px-5 py-4">
          <div>
            <h3 className="text-base font-semibold text-[#111111]">{title}</h3>
            <p className="text-xs text-[#57534E]">{subtitle}</p>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="rounded-lg border border-[#EAE5DD] bg-[#FAF8F5] p-1.5 text-[#57534E] hover:border-[#D6CFC4] hover:text-[#111111]"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <div className="flex gap-2 border-b border-[#EAE5DD] bg-[#FAF8F5] px-5 py-2.5">
          {(["all", "errors", "tools", "turns"] as const).map((tab) => (
            <button
              key={tab}
              type="button"
              onClick={() => setFilter(tab)}
              className={`rounded-lg px-3 py-1 text-xs font-medium capitalize transition ${
                filter === tab
                  ? "bg-[#111111] text-white"
                  : "border border-[#EAE5DD] bg-white text-[#57534E] hover:text-[#111111]"
              }`}
            >
              {tab}
            </button>
          ))}
        </div>

        <div className="flex-1 space-y-2.5 overflow-y-auto bg-[#FAF8F5] p-5">
          {filtered.map((ev) => (
            <div
              key={ev.id}
              className="rounded-xl border border-[#EAE5DD] bg-white p-3 text-xs shadow-[0_1px_2px_rgba(17,17,17,0.03)]"
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <span
                    className={`rounded-full px-2 py-0.5 font-mono text-[10px] font-semibold uppercase ${
                      ev.severity === "error"
                        ? "bg-rose-50 text-rose-700 ring-1 ring-rose-200"
                        : ev.severity === "warning"
                        ? "bg-[#FFF4EC] text-[#C2410C] ring-1 ring-[#FED7AA]"
                        : "bg-emerald-50 text-emerald-700 ring-1 ring-emerald-200"
                    }`}
                  >
                    {ev.severity}
                  </span>
                  <span className="font-mono font-semibold text-[#111111]">{ev.event_type}</span>
                  {ev.shop_name && <span className="text-[#57534E]">· {ev.shop_name}</span>}
                </div>

                <div className="flex items-center gap-2">
                  {ev.trace_id && (
                    <button
                      type="button"
                      onClick={() => copyTrace(ev.trace_id!)}
                      className="inline-flex items-center gap-1 rounded-md border border-[#EAE5DD] bg-[#FAF8F5] px-2 py-0.5 font-mono text-[10px] text-[#57534E] hover:border-[#EA580C] hover:text-[#C2410C]"
                    >
                      {copiedId === ev.trace_id ? (
                        <Check className="h-3 w-3 text-emerald-600" />
                      ) : (
                        <Copy className="h-3 w-3" />
                      )}
                      {ev.trace_id.slice(0, 12)}…
                    </button>
                  )}
                  <span className="text-[10px] text-[#57534E]">
                    {new Date(ev.created_at).toLocaleTimeString()}
                  </span>
                </div>
              </div>

              <pre className="mt-2 overflow-x-auto rounded-lg border border-[#EAE5DD] bg-[#FAF8F5] p-2 font-mono text-[11px] text-[#111111]">
                {JSON.stringify(ev.payload, null, 2)}
              </pre>
            </div>
          ))}

          {filtered.length === 0 && (
            <p className="py-12 text-center text-xs text-[#57534E]">
              No trace events match this filter yet.
            </p>
          )}
        </div>
      </div>
    </div>
  );
}
