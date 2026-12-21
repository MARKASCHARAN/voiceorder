import { useEffect, useState } from "react";
import {
  Activity,
  AlertCircle,
  Archive,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Clock,
  Copy,
  Eye,
  EyeOff,
  ExternalLink,
  FileText,
  ListTree,
  Phone,
  PhoneForwarded,
  PhoneMissed,
  RefreshCw,
  RotateCcw,
  ShieldAlert,
  SlidersHorizontal,
  TrendingUp,
  Volume2,
  Wrench,
} from "lucide-react";
import { maskPhoneNumber } from "../utils/receipt";
import {
  formatCallbackStatus,
  formatEventType,
  formatHandoffReason,
  formatProviderState,
  formatSessionStatus,
} from "../utils/formatters";
import {
  acceptHandoff,
  archiveOpenDrafts,
  fetchCall,
  fetchDashboardOverview,
  fetchTelephonyStatus,
  markCallbackDone,
  markHandoffUnanswered,
  resetProviderCooldowns,
  resolveHandoff,
  submitCallback,
  updateSimFlags,
} from "../api/client";
import type {
  CallEventItem,
  DashboardOverview,
  SimFlags,
  TelephonyStatus,
} from "../types/voiceorder";
import { AgentVoiceSettingsCard } from "./AgentVoiceSettingsCard";
import { SimulationBar } from "./SimulationBar";
import { TraceDrawer } from "./TraceDrawer";
import { WhatsAppSlipModal } from "./WhatsAppSlipModal";

type DashboardSubTab = "operations" | "voice" | "system";

function formatIstDateTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  try {
    return new Intl.DateTimeFormat("en-IN", {
      timeZone: "Asia/Kolkata",
      day: "2-digit",
      month: "short",
      hour: "2-digit",
      minute: "2-digit",
      hour12: true,
    }).format(new Date(iso));
  } catch {
    return new Date(iso).toLocaleString();
  }
}

function isTestOrSeedOrder(idempotencyKey: string | null | undefined): boolean {
  if (!idempotencyKey) return false;
  return (
    idempotencyKey.startsWith("seed-") ||
    idempotencyKey.startsWith("call-5-") ||
    idempotencyKey.startsWith("call-12345")
  );
}

function statusBadgeClass(status: string): string {
  switch (status) {
    case "confirmed":
    case "human_connected":
    case "done":
      return "border-emerald-200 bg-emerald-50 text-emerald-700";
    case "handoff_requested":
    case "pending":
    case "awaiting_confirmation":
      return "border-[#FED7AA] bg-[#FFF4EC] text-[#C2410C]";
    case "no_answer":
    case "unanswered":
    case "failed":
      return "border-rose-200 bg-rose-50 text-rose-700";
    default:
      return "border-[#EAE5DD] bg-[#FAF8F5] text-[#57534E]";
  }
}

function escalationCategoryTag(reason: string | null | undefined): { label: string; cls: string } {
  const r = (reason || "").toLowerCase();
  if (r.includes("schedule_h1") || r.includes("h1")) {
    return { label: "Rx / Schedule H1", cls: "border-rose-200 bg-rose-50 text-rose-800" };
  }
  if (r.includes("schedule_h") || r.includes("rx") || r.includes("prescription")) {
    return { label: "Rx / Schedule H", cls: "border-rose-200 bg-rose-50 text-rose-800" };
  }
  if (r.includes("license") || r.includes("syrup") || r.includes("20b") || r.includes("477")) {
    return { label: "2026 Syrup License", cls: "border-amber-200 bg-amber-50 text-amber-800" };
  }
  if (r.includes("dosage") || r.includes("medical")) {
    return { label: "Dosage Query", cls: "border-amber-200 bg-amber-50 text-amber-800" };
  }
  if (r.includes("discount") || r.includes("price") || r.includes("credit")) {
    return { label: "Discount / Credit", cls: "border-[#FED7AA] bg-[#FFF4EC] text-[#C2410C]" };
  }
  if (r.includes("dtmf")) {
    return { label: "DTMF 0", cls: "border-[#EAE5DD] bg-white text-[#111111]" };
  }
  return { label: "Pharmacist Review", cls: "border-amber-200 bg-amber-50 text-amber-800" };
}

export function DashboardView({
  inspectorMode = false,
  activeCallId,
  onSelectCall,
  onOpenCall,
  onAttentionCountChange,
}: {
  inspectorMode?: boolean;
  activeCallId?: string | null;
  onSelectCall?: (callId: string) => void;
  onOpenCall?: (callId: string) => void;
  onAttentionCountChange?: (count: number) => void;
}) {
  const openCall = onOpenCall ?? onSelectCall;
  const [subTab, setSubTab] = useState<DashboardSubTab>("operations");
  const [data, setData] = useState<DashboardOverview | null>(null);
  const [telephony, setTelephony] = useState<TelephonyStatus | null>(null);
  const [activeSimFlags, setActiveSimFlags] = useState<SimFlags>({});
  const [loading, setLoading] = useState(true);

  const [drawerOpen, setDrawerOpen] = useState(false);
  const [inspectedCallEvents, setInspectedCallEvents] = useState<CallEventItem[] | null>(null);
  const [inspectedCallTitle, setInspectedCallTitle] = useState<string | undefined>(undefined);

  const [diagnosticsOpen, setDiagnosticsOpen] = useState(false);
  const [copiedKey, setCopiedKey] = useState<string | null>(null);
  const [actionBusyId, setActionBusyId] = useState<string | null>(null);
  const [expandedHandoffs, setExpandedHandoffs] = useState<Record<string, boolean>>({});
  const [expandedOrders, setExpandedOrders] = useState<Record<number, boolean>>({});
  const [hideTestOrders, setHideTestOrders] = useState<boolean>(true);
  const [maskPhones, setMaskPhones] = useState<boolean>(true);
  const [archiveResult, setArchiveResult] = useState<string | null>(null);
  const [slipOrder, setSlipOrder] = useState<DashboardOverview["confirmed_orders"][number] | null>(null);

  async function refresh() {
    try {
      const [overview, tel] = await Promise.all([
        fetchDashboardOverview(),
        fetchTelephonyStatus(),
      ]);
      setData(overview);
      setTelephony(tel);
      onAttentionCountChange?.(overview.kpis.needs_attention);
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    refresh();
    const timer = window.setInterval(refresh, 2000);
    return () => window.clearInterval(timer);
  }, []);

  useEffect(() => {
    if (!activeCallId) {
      setActiveSimFlags({});
      return;
    }
    fetchCall(activeCallId)
      .then((b) => setActiveSimFlags(b.session.sim_flags || {}))
      .catch(() => {});
  }, [activeCallId]);

  async function handleAccept(callId: string) {
    setActionBusyId(callId);
    try {
      await acceptHandoff(callId);
      await refresh();
    } finally {
      setActionBusyId(null);
    }
  }

  async function handleUnanswered(callId: string) {
    setActionBusyId(callId);
    try {
      await markHandoffUnanswered(callId);
      await refresh();
    } finally {
      setActionBusyId(null);
    }
  }

  async function handleResolve(callId: string) {
    setActionBusyId(callId);
    try {
      await resolveHandoff(callId);
      await refresh();
    } finally {
      setActionBusyId(null);
    }
  }

  async function handleQuickCallbackFromHandoff(callId: string, reason: string) {
    setActionBusyId(callId);
    try {
      await submitCallback(callId, "Within 30 minutes", reason || "Shopkeeper follow-up");
      await refresh();
    } finally {
      setActionBusyId(null);
    }
  }

  async function handleMarkCallbackDone(cbId: number) {
    setActionBusyId(`cb-${cbId}`);
    try {
      await markCallbackDone(cbId);
      await refresh();
    } finally {
      setActionBusyId(null);
    }
  }

  async function handleInspectCall(callId: string, shopName: string) {
    try {
      const bundle = await fetchCall(callId);
      setInspectedCallEvents(bundle.events || []);
      setInspectedCallTitle(`Call ${callId.slice(0, 8)} · ${shopName}`);
      setDrawerOpen(true);
    } catch {
      openCall?.(callId);
    }
  }

  async function handleArchiveOpenDrafts() {
    const res = await archiveOpenDrafts();
    setArchiveResult(`Archived ${res.archived_count} stale open draft(s).`);
    await refresh();
    window.setTimeout(() => setArchiveResult(null), 3000);
  }

  async function handleResetCooldowns() {
    await resetProviderCooldowns();
    await refresh();
  }

  async function handleToggleDiagnosticFlag(key: keyof SimFlags, nextValue: boolean) {
    const targetCallId = activeCallId || data?.live_calls[0]?.call_id;
    if (!targetCallId) return;
    const updated = await updateSimFlags(targetCallId, { [key]: nextValue });
    setActiveSimFlags(updated.session.sim_flags || {});
  }

  function copyValue(key: string, val: string) {
    navigator.clipboard.writeText(val);
    setCopiedKey(key);
    window.setTimeout(() => setCopiedKey(null), 1500);
  }

  if (loading && !data) {
    return (
      <div className="py-20 text-center text-sm text-[#57534E]">
        Loading Wholesaler Dashboard...
      </div>
    );
  }

  if (!data) return null;

  const kpiCards = [
    {
      label: "Today's Order Value (IST)",
      value: data.kpis.today_order_value_inr || "₹0",
      accent: "border-t-emerald-600",
      valueClass: "text-emerald-700 tabular-nums",
    },
    {
      label: "Confirmed Orders (IST)",
      value: data.kpis.confirmed_orders,
      accent: "border-t-[#111111]",
      valueClass: "text-[#111111] tabular-nums",
    },
    {
      label: "Pharmacist Queue",
      value: data.kpis.needs_attention,
      accent: "border-t-[#EA580C]",
      valueClass: "text-[#EA580C] tabular-nums",
      dot: data.kpis.needs_attention > 0,
    },
    {
      label: "Pending Callbacks",
      value: data.kpis.pending_callbacks,
      accent: "border-t-stone-400",
      valueClass: "text-[#111111] tabular-nums",
    },
  ];

  const diagnosticCallId = activeCallId || data.live_calls[0]?.call_id || null;
  const hiddenTestCount = data.confirmed_orders.filter(
    (o) => Boolean(o.is_legacy) || isTestOrSeedOrder(o.idempotency_key)
  ).length;
  const visibleOrders = hideTestOrders
    ? data.confirmed_orders.filter(
        (o) => !o.is_legacy && !isTestOrSeedOrder(o.idempotency_key)
      )
    : data.confirmed_orders;

  const filteredErrors =
    data.error_events ||
    data.recent_events.filter(
      (ev) =>
        ev.severity === "error" ||
        ev.severity === "warning" ||
        ev.event_type.includes("fallback") ||
        ev.event_type === "human_handoff_requested"
    );

  return (
    <div className="space-y-5">
      {/* Top Action Header */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-lg font-bold tracking-tight text-[#111111]">
            Pharmacist & Operations Desk
          </h2>
          <p className="text-xs text-[#57534E]">
            Live IST chemist order oversight, Schedule H/H1 review queue & missed demand tracking
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={() => setMaskPhones((v) => !v)}
            className="inline-flex items-center gap-1.5 rounded-xl border border-[#EAE5DD] bg-white px-3 py-1.5 text-xs font-medium text-[#57534E] transition hover:text-[#111111]"
            title="Mask or reveal chemist phone numbers"
          >
            {maskPhones ? <Eye className="h-3.5 w-3.5" /> : <EyeOff className="h-3.5 w-3.5" />}
            {maskPhones ? "Reveal Phones" : "Mask Phones"}
          </button>

          {inspectorMode && (
            <>
              <button
                type="button"
                onClick={() => {
                  setInspectedCallEvents(null);
                  setInspectedCallTitle(undefined);
                  setDrawerOpen(true);
                }}
                className="inline-flex items-center gap-1.5 rounded-xl border border-[#EAE5DD] bg-white px-3 py-1.5 text-xs font-semibold text-[#111111] transition hover:border-[#D6CFC4]"
              >
                <ListTree className="h-3.5 w-3.5 text-[#EA580C]" />
                Trace & Error Drawer
              </button>

              <a
                href={data.phoenix_url}
                target="_blank"
                rel="noreferrer"
                className="inline-flex items-center gap-1.5 rounded-xl bg-[#111111] px-3 py-1.5 text-xs font-semibold text-white transition hover:bg-stone-800"
              >
                Open Phoenix Traces
                <ExternalLink className="h-3.5 w-3.5" />
              </a>
            </>
          )}

          <button
            type="button"
            onClick={refresh}
            className="inline-flex items-center rounded-xl border border-[#EAE5DD] bg-white p-2 text-[#57534E] transition hover:border-[#D6CFC4] hover:text-[#111111]"
            title="Refresh now"
          >
            <RefreshCw className="h-3.5 w-3.5" />
          </button>
        </div>
      </div>

      {/* Persistent 4-KPI Strip (IST) */}
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
        {kpiCards.map((k) => (
          <div key={k.label} className={`vo-card border-t-2 ${k.accent} p-4`}>
            <div className="flex items-center gap-1.5 text-[11px] font-semibold uppercase tracking-wider text-[#57534E]">
              {"dot" in k && k.dot && (
                <span className="h-1.5 w-1.5 rounded-full bg-[#EA580C] animate-pulse" />
              )}
              {k.label}
            </div>
            <div className={`mt-1.5 text-2xl font-bold ${k.valueClass}`}>{k.value}</div>
          </div>
        ))}
      </div>

      {/* Clean Sub-Tab Navigation */}
      <div className="flex flex-wrap items-center gap-2 border-b border-[#EAE5DD] pb-3">
        {[
          { id: "operations" as const, label: "Operations", icon: PhoneForwarded },
          { id: "voice" as const, label: "Voice & Languages", icon: Volume2 },
          { id: "system" as const, label: "System & Developer", icon: SlidersHorizontal },
        ].map(({ id, label, icon: Icon }) => {
          const active = subTab === id;
          return (
            <button
              key={id}
              type="button"
              onClick={() => setSubTab(id)}
              className={`inline-flex items-center gap-1.5 rounded-xl px-4 py-2 text-xs font-semibold transition ${
                active
                  ? "bg-[#EA580C] text-white shadow-sm"
                  : "border border-[#EAE5DD] bg-white text-[#57534E] hover:border-[#D6CFC4] hover:text-[#111111]"
              }`}
            >
              <Icon className="h-3.5 w-3.5" />
              {label}
              {id === "operations" && data.kpis.needs_attention > 0 && (
                <span
                  className={`ml-1 rounded-full px-1.5 py-0.2 text-[10px] font-bold ${
                    active ? "bg-white text-[#EA580C]" : "bg-[#FFF4EC] text-[#C2410C]"
                  }`}
                >
                  {data.kpis.needs_attention}
                </span>
              )}
            </button>
          );
        })}
      </div>

      {/* TAB 1: OPERATIONS */}
      {subTab === "operations" && (
        <div className="space-y-5">
          <div className="grid gap-4 lg:grid-cols-12">
            {/* Pharmacist Review Queue */}
            <div className="vo-card p-4 sm:p-5 lg:col-span-7">
              <div className="mb-3 flex items-center justify-between">
                <div className="flex items-center gap-2">
                  <ShieldAlert className="h-4 w-4 text-[#EA580C]" />
                  <h3 className="text-sm font-semibold text-[#111111]">
                    Pharmacist Review Queue
                  </h3>
                </div>
                <span className="text-xs font-medium text-[#57534E]">
                  {data.handoff_queue.length} open
                </span>
              </div>

              <div className="space-y-3">
                {data.handoff_queue.length === 0 && (
                  <p className="py-8 text-center text-xs text-[#57534E]">
                    No Rx or license escalations waiting right now.
                  </p>
                )}

                {data.handoff_queue.map((h) => {
                  const summary = (h.handoff_summary || {}) as Record<string, unknown>;
                  const draftItems = Array.isArray(summary.draft_items) ? summary.draft_items : [];
                  const escalations = Array.isArray(summary.escalations)
                    ? (summary.escalations as Array<Record<string, unknown>>)
                    : [];
                  const isConnected = h.status === "human_connected";
                  const isMissed = h.status === "no_answer" || h.status === "unanswered";
                  const isExpanded = Boolean(expandedHandoffs[h.call_id]);
                  const escTag = escalationCategoryTag(h.handoff_reason);
                  const dlNo = h.drug_license_no || String(summary.drug_license_no || "");
                  const dlStatus = h.drug_license_status || String(summary.drug_license_status || "");
                  const phoneDisplay = maskPhones
                    ? maskPhoneNumber(h.retailer_phone)
                    : h.retailer_phone;
                  const headline =
                    escalations.length > 0
                      ? `${formatHandoffReason(String(escalations[0].reason || h.handoff_reason || ""))}: ${String(
                          escalations[0].summary || ""
                        )}`
                      : `${formatHandoffReason(h.handoff_reason || String(summary.reason || ""))}${
                          summary.summary ? ` — ${String(summary.summary)}` : ""
                        }`;

                  return (
                    <div key={h.call_id} className="vo-subcard p-3.5 text-xs space-y-2.5">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="flex flex-wrap items-center gap-2">
                          <span className="text-sm font-semibold text-[#111111]">
                            {h.shop_name}
                          </span>
                          <span className="tabular-nums text-[#57534E]">
                            {phoneDisplay || "Walk-in"}
                          </span>
                          {dlNo && (
                            <span
                              className={`rounded-full border px-2 py-0.5 font-mono text-[10px] font-semibold ${
                                dlStatus === "EXPIRED"
                                  ? "border-rose-200 bg-rose-50 text-rose-800"
                                  : "border-emerald-200 bg-emerald-50 text-emerald-800"
                              }`}
                            >
                              DL {dlNo}
                            </span>
                          )}
                        </div>
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span className={`rounded-full border px-2 py-0.5 text-[10px] font-semibold ${escTag.cls}`}>
                            {escTag.label}
                          </span>
                          <span
                            className={`rounded-full border px-2.5 py-0.5 text-[10px] font-semibold uppercase ${statusBadgeClass(
                              h.status
                            )}`}
                          >
                            {formatSessionStatus(h.status)}
                          </span>
                          <button
                            type="button"
                            onClick={() =>
                              setExpandedHandoffs((prev) => ({
                                ...prev,
                                [h.call_id]: !prev[h.call_id],
                              }))
                            }
                            className="inline-flex items-center gap-0.5 rounded-lg border border-[#EAE5DD] bg-white px-2 py-0.5 text-[10px] font-medium text-[#57534E] hover:text-[#111111]"
                          >
                            Details
                            <ChevronDown
                              className={`h-3 w-3 transition ${isExpanded ? "rotate-180" : ""}`}
                            />
                          </button>
                        </div>
                      </div>

                      <div className="rounded-lg border border-[#EAE5DD] bg-white px-3 py-2 text-[#111111]">
                        <p className="line-clamp-2 leading-relaxed">{headline}</p>
                        {draftItems.length > 0 && (
                          <div className="mt-1.5 text-[11px] font-medium text-[#57534E]">
                            Draft ({String(summary.draft_total_inr || "₹0")}):{" "}
                            {draftItems
                              .map(
                                (it: Record<string, unknown>) =>
                                  `${it.product_label} ×${it.quantity}`
                              )
                              .join(", ")}
                          </div>
                        )}

                        {isExpanded && escalations.length > 1 && (
                          <div className="mt-2 space-y-1.5 border-t border-[#EAE5DD] pt-2 text-[11px]">
                            {escalations.slice(1).map((esc, idx) => (
                              <div key={idx}>
                                <span className="font-semibold text-[#C2410C]">
                                  {formatHandoffReason(String(esc.reason || "Follow-up"))}:
                                </span>{" "}
                                <span className="text-[#57534E]">
                                  {String(esc.summary || "")}
                                </span>
                              </div>
                            ))}
                          </div>
                        )}
                      </div>

                      <div className="flex flex-wrap items-center gap-2">
                        {isConnected ? (
                          <>
                            <button
                              type="button"
                              disabled={actionBusyId === h.call_id}
                              onClick={() => handleResolve(h.call_id)}
                              className="inline-flex items-center gap-1.5 rounded-lg bg-[#111111] px-3 py-1.5 text-xs font-semibold text-white hover:bg-stone-800 disabled:opacity-40"
                            >
                              <CheckCircle2 className="h-3.5 w-3.5" />
                              Mark Resolved
                            </button>
                            <button
                              type="button"
                              disabled={actionBusyId === h.call_id}
                              onClick={() =>
                                handleQuickCallbackFromHandoff(
                                  h.call_id,
                                  h.handoff_reason || "Shopkeeper follow-up"
                                )
                              }
                              className="inline-flex items-center gap-1.5 rounded-lg border border-[#EAE5DD] bg-white px-3 py-1.5 text-xs font-semibold text-[#111111] hover:border-[#EA580C] disabled:opacity-40"
                            >
                              <Clock className="h-3.5 w-3.5 text-[#EA580C]" />
                              Schedule Callback
                            </button>
                          </>
                        ) : isMissed ? (
                          <button
                            type="button"
                            disabled={actionBusyId === h.call_id}
                            onClick={() => handleResolve(h.call_id)}
                            className="inline-flex items-center gap-1.5 rounded-lg bg-[#111111] px-3 py-1.5 text-xs font-semibold text-white hover:bg-stone-800 disabled:opacity-40"
                          >
                            <CheckCircle2 className="h-3.5 w-3.5" />
                            Mark Resolved
                          </button>
                        ) : (
                          <>
                            <button
                              type="button"
                              disabled={actionBusyId === h.call_id}
                              onClick={() => handleAccept(h.call_id)}
                              className="inline-flex items-center gap-1.5 rounded-lg bg-[#EA580C] px-3 py-1.5 text-xs font-semibold text-white hover:bg-[#C2410C] disabled:opacity-40"
                            >
                              <CheckCircle2 className="h-3.5 w-3.5" />
                              Accept Call
                            </button>
                            <button
                              type="button"
                              disabled={actionBusyId === h.call_id}
                              onClick={() => handleUnanswered(h.call_id)}
                              className="inline-flex items-center gap-1.5 rounded-lg border border-rose-200 bg-rose-50 px-3 py-1.5 text-xs font-semibold text-rose-700 hover:bg-rose-100 disabled:opacity-40"
                            >
                              <PhoneMissed className="h-3.5 w-3.5" />
                              Mark Unanswered
                            </button>
                            <button
                              type="button"
                              disabled={actionBusyId === h.call_id}
                              onClick={() => handleResolve(h.call_id)}
                              className="inline-flex items-center gap-1 rounded-lg border border-[#EAE5DD] bg-white px-2.5 py-1.5 text-xs font-medium text-[#57534E] hover:text-[#111111] disabled:opacity-40"
                            >
                              Resolve
                            </button>
                          </>
                        )}

                        <button
                          type="button"
                          onClick={() => openCall?.(h.call_id)}
                          className="ml-auto text-[11px] font-semibold text-[#C2410C] hover:underline"
                        >
                          Open Call →
                        </button>
                      </div>
                    </div>
                  );
                })}
              </div>
            </div>

            {/* Callback Requests */}
            <div className="vo-card p-4 sm:p-5 lg:col-span-5">
              <div className="mb-3 flex items-center justify-between">
                <div className="flex items-center gap-2">
                  <Clock className="h-4 w-4 text-[#EA580C]" />
                  <h3 className="text-sm font-semibold text-[#111111]">Callback Requests</h3>
                </div>
                <span className="text-xs font-medium text-[#57534E]">
                  {data.callbacks.filter((c) => c.status === "pending").length} pending
                </span>
              </div>

              {data.callbacks.length === 0 ? (
                <p className="py-8 text-center text-xs text-[#57534E]">
                  No callback requests yet.
                </p>
              ) : (
                <div className="space-y-2 max-h-[420px] overflow-y-auto pr-1">
                  {data.callbacks.map((cb) => (
                    <div
                      key={cb.id}
                      className="vo-subcard flex items-center justify-between gap-2 px-3 py-2.5 text-xs"
                    >
                      <div className="min-w-0">
                        <div className="flex items-center gap-2">
                          <span className="font-semibold text-[#111111] truncate">
                            {cb.shop_name}
                          </span>
                          <span
                            className={`rounded-full border px-2 py-0.2 text-[10px] font-semibold uppercase ${statusBadgeClass(
                              cb.status
                            )}`}
                          >
                            {formatCallbackStatus(cb.status)}
                          </span>
                        </div>
                        <div className="mt-0.5 text-[#57534E] truncate">
                          {cb.preferred_time} · {cb.reason}
                        </div>
                      </div>

                      {cb.status === "pending" && (
                        <button
                          type="button"
                          disabled={actionBusyId === `cb-${cb.id}`}
                          onClick={() => handleMarkCallbackDone(cb.id)}
                          className="shrink-0 rounded-lg border border-[#EAE5DD] bg-white px-2.5 py-1 text-[11px] font-semibold text-[#111111] transition hover:border-[#EA580C] hover:text-[#C2410C] disabled:opacity-40"
                        >
                          Mark Done
                        </button>
                      )}
                    </div>
                  ))}
                </div>
              )}
            </div>
          </div>

          {/* Confirmed Orders Table */}
          <div className="vo-card p-4 sm:p-5">
            <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
              <div>
                <h3 className="text-sm font-semibold text-[#111111]">
                  Confirmed Chemist Orders
                </h3>
                <p className="text-[11px] text-[#57534E]">
                  Verified PTR totals with atomic PostgreSQL stock locks and server idempotency
                </p>
              </div>

              {hiddenTestCount > 0 && (
                <label className="inline-flex cursor-pointer items-center gap-2 rounded-xl border border-[#EAE5DD] bg-[#FAF8F5] px-3 py-1.5 text-xs font-medium text-[#111111]">
                  <input
                    type="checkbox"
                    checked={hideTestOrders}
                    onChange={(e) => setHideTestOrders(e.target.checked)}
                    className="h-3.5 w-3.5 rounded accent-[#EA580C]"
                  />
                  Archive / Hide Legacy Kirana Data ({hiddenTestCount})
                </label>
              )}
            </div>

            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs">
                <thead className="border-b border-[#EAE5DD] text-[11px] uppercase tracking-wider text-[#57534E]">
                  <tr>
                    <th className="py-2 pr-3">Order</th>
                    <th className="py-2 pr-3">Chemist</th>
                    <th className="py-2 pr-3">Items</th>
                    <th className="py-2 pr-3">PTR Total (₹)</th>
                    <th className="py-2 pr-3">Confirmed (IST)</th>
                    <th className="py-2 pr-3">WhatsApp Slip</th>
                    <th className="py-2 text-right">Details</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-[#EAE5DD]">
                  {visibleOrders.map((ord) => {
                    const isExpanded = Boolean(expandedOrders[ord.id]);
                    return (
                      <>
                        <tr key={ord.id} className="text-[#111111]">
                          <td className="py-2.5 pr-3 font-mono font-bold text-[#EA580C]">
                            #{ord.id}
                          </td>
                          <td className="py-2.5 pr-3">
                            <div className="font-semibold">{ord.shop_name}</div>
                            <div className="text-[11px] tabular-nums text-[#57534E]">
                              {maskPhones ? maskPhoneNumber(ord.retailer_phone) : ord.retailer_phone}
                            </div>
                          </td>
                          <td className="py-2.5 pr-3 text-[#57534E]">
                            {ord.items
                              .map(
                                (it) =>
                                  `${it.product_label} ×${it.quantity} (${it.line_total_inr})`
                              )
                              .join(" · ")}
                          </td>
                          <td className="py-2.5 pr-3 font-bold tabular-nums text-[#111111]">{ord.total_inr}</td>
                          <td className="py-2.5 pr-3 text-[#57534E]">
                            {formatIstDateTime(ord.confirmed_at)}
                          </td>
                          <td className="py-2.5 pr-3">
                            <button
                              type="button"
                              onClick={() => setSlipOrder(ord)}
                              className="inline-flex items-center gap-1 rounded-lg border border-emerald-200 bg-emerald-50 px-2.5 py-1 text-[11px] font-semibold text-emerald-700 hover:bg-emerald-100"
                            >
                              <FileText className="h-3 w-3" />
                              WhatsApp Slip
                            </button>
                          </td>
                          <td className="py-2.5 text-right">
                            <button
                              type="button"
                              onClick={() =>
                                setExpandedOrders((prev) => ({
                                  ...prev,
                                  [ord.id]: !prev[ord.id],
                                }))
                              }
                              className="rounded-lg border border-[#EAE5DD] bg-[#FAF8F5] px-2 py-1 text-[11px] font-medium text-[#57534E] hover:text-[#111111]"
                            >
                              {isExpanded ? "Hide" : "Meta"}
                            </button>
                          </td>
                        </tr>
                        {isExpanded && (
                          <tr key={`${ord.id}-meta`} className="bg-[#FAF8F5]">
                            <td colSpan={7} className="px-3 py-2 font-mono text-[11px] text-[#57534E]">
                              <span className="mr-4">Call: {ord.call_id}</span>
                              {ord.drug_license_no && (
                                <span className="mr-4">DL: {ord.drug_license_no}</span>
                              )}
                              <span className="mr-4">
                                Idempotency: {ord.idempotency_key || "—"}
                              </span>
                              <span>PTR incl. 5% GST</span>
                              {ord.delivery_note && <span className="ml-4">Note: {ord.delivery_note}</span>}
                            </td>
                          </tr>
                        )}
                      </>
                    );
                  })}
                  {visibleOrders.length === 0 && (
                    <tr>
                      <td colSpan={7} className="py-8 text-center text-[#57534E]">
                        No confirmed chemist orders matching this filter.
                      </td>
                    </tr>
                  )}
                </tbody>
              </table>
            </div>
          </div>

          {/* Missed Demand Today + Recent Calls Grid */}
          <div className="grid gap-4 lg:grid-cols-12">
            {/* Missed Demand Today */}
            <div className="vo-card p-4 sm:p-5 lg:col-span-4">
              <div className="mb-3 flex items-center justify-between">
                <div className="flex items-center gap-2">
                  <TrendingUp className="h-4 w-4 text-[#EA580C]" />
                  <h3 className="text-sm font-semibold text-[#111111]">
                    Missed Demand Today
                  </h3>
                </div>
                <span className="rounded-full border border-[#FED7AA] bg-[#FFF4EC] px-2 py-0.5 text-[10px] font-semibold text-[#C2410C]">
                  {data.kpis.missed_demand_today ?? (data.missed_demand?.length || 0)} requests
                </span>
              </div>
              {(!data.missed_demand || data.missed_demand.length === 0) ? (
                <p className="py-8 text-center text-xs text-[#57534E]">
                  No unstocked molecule requests logged yet today.
                </p>
              ) : (
                <div className="space-y-2 max-h-64 overflow-y-auto pr-1">
                  {data.missed_demand.map((md, idx) => (
                    <div
                      key={`${md.query_text}-${idx}`}
                      className="vo-subcard flex items-center justify-between gap-2 px-3 py-2 text-xs"
                    >
                      <div className="min-w-0">
                        <div className="truncate font-semibold text-[#111111]">
                          &ldquo;{md.query_text}&rdquo;
                        </div>
                        <div className="text-[11px] text-[#57534E] truncate">
                          Last asked by {md.shop_name} · {formatIstDateTime(md.last_asked_at)}
                        </div>
                      </div>
                      <span className="shrink-0 rounded-full border border-amber-200 bg-amber-50 px-2 py-0.5 font-mono text-[10px] font-bold text-amber-800">
                        {md.ask_count}×
                      </span>
                    </div>
                  ))}
                </div>
              )}
            </div>

            {/* Compact Recent Calls Table */}
            <div className="vo-card p-4 sm:p-5 lg:col-span-8">
              <div className="mb-3 flex items-center justify-between">
                <h3 className="text-sm font-semibold text-[#111111]">Recent Calls</h3>
                <span className="text-xs text-[#57534E]">
                  Latest {Math.min(6, data.live_calls.length)} chemist calls
                </span>
              </div>

              <div className="overflow-x-auto">
                <table className="w-full text-left text-xs">
                  <thead className="border-b border-[#EAE5DD] text-[11px] uppercase tracking-wider text-[#57534E]">
                    <tr>
                      <th className="py-2 pr-3">Time (IST)</th>
                      <th className="py-2 pr-3">Chemist / Caller</th>
                      <th className="py-2 pr-3">Channel</th>
                      <th className="py-2 pr-3">Lang</th>
                      <th className="py-2 pr-3">Status</th>
                      <th className="py-2 pr-3">Turns</th>
                      <th className="py-2 text-right">Actions</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-[#EAE5DD]">
                    {data.live_calls.slice(0, 6).map((lc) => (
                      <tr key={lc.call_id} className="text-[#111111]">
                        <td className="py-2.5 pr-3 text-[#57534E]">
                          {formatIstDateTime(lc.started_at)}
                        </td>
                        <td className="py-2.5 pr-3 font-semibold">{lc.shop_name}</td>
                        <td className="py-2.5 pr-3 text-[#57534E]">
                          {lc.direction.toUpperCase()}
                        </td>
                        <td className="py-2.5 pr-3 font-mono text-[11px] text-[#57534E]">
                          {lc.language}
                        </td>
                        <td className="py-2.5 pr-3">
                          <span
                            className={`rounded-full border px-2 py-0.5 text-[10px] font-semibold uppercase ${statusBadgeClass(
                              lc.status
                            )}`}
                          >
                            {formatSessionStatus(lc.status)}
                          </span>
                        </td>
                        <td className="py-2.5 pr-3 tabular-nums text-[#57534E]">
                          {lc.transcript.length}
                        </td>
                        <td className="py-2.5 text-right space-x-2">
                          <button
                            type="button"
                            onClick={() => handleInspectCall(lc.call_id, lc.shop_name)}
                            className="rounded-lg border border-[#EAE5DD] bg-[#FAF8F5] px-2.5 py-1 text-[11px] font-medium text-[#111111] hover:border-[#EA580C]"
                          >
                            Trace
                          </button>
                          <button
                            type="button"
                            onClick={() => openCall?.(lc.call_id)}
                            className="text-[11px] font-semibold text-[#C2410C] hover:underline"
                          >
                            Open →
                          </button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          </div>
        </div>
      )}

      {/* TAB 2: LANGUAGE & VOICE CENTER */}
      {subTab === "voice" && <AgentVoiceSettingsCard />}

      {/* TAB 3: SYSTEM & SETUP */}
      {subTab === "system" && (
        <div className="space-y-5">
          {/* Exotel Telephony & Webhook Endpoints */}
          {telephony && (
            <div className="vo-card p-4 sm:p-5 space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <Phone className="h-4 w-4 text-[#EA580C]" />
                  <h3 className="text-sm font-semibold text-[#111111]">
                    Exotel PSTN Telephony & Webhook Endpoints
                  </h3>
                </div>
                <span
                  className={`rounded-full border px-2.5 py-0.5 text-[11px] font-semibold ${
                    telephony.ready
                      ? "border-emerald-200 bg-emerald-50 text-emerald-700"
                      : "border-[#FED7AA] bg-[#FFF4EC] text-[#C2410C]"
                  }`}
                >
                  {telephony.ready
                    ? `Ready · ExoPhone ${telephony.exophone_masked} (${telephony.sample_rate} Hz)`
                    : `Missing: ${telephony.missing.join(", ")}`}
                </span>
              </div>

              <div className="grid gap-2 md:grid-cols-3">
                {[
                  {
                    key: "wss",
                    label: "App Bazaar Voicebot WSS URL",
                    val: telephony.stream_wss_url,
                  },
                  {
                    key: "passthru",
                    label: "App Bazaar Passthru URL",
                    val: telephony.passthru_url,
                  },
                  {
                    key: "status",
                    label: "Exotel StatusCallback URL",
                    val: telephony.status_callback_url,
                  },
                ].map((item) => (
                  <div
                    key={item.key}
                    className="vo-subcard flex items-center justify-between gap-2 px-3 py-2 text-xs"
                  >
                    <div className="min-w-0">
                      <div className="text-[10px] font-semibold uppercase text-[#57534E]">
                        {item.label}
                      </div>
                      <div className="truncate font-mono text-[11px] text-[#111111]">
                        {item.val || "Run ./scripts/start_tunnel.sh & set PUBLIC_BASE_URL"}
                      </div>
                    </div>
                    {item.val && (
                      <button
                        type="button"
                        onClick={() => copyValue(item.key, item.val)}
                        className="shrink-0 rounded border border-[#EAE5DD] bg-white p-1 text-[#57534E] hover:border-[#EA580C]"
                        title="Copy URL"
                      >
                        {copiedKey === item.key ? (
                          <Check className="h-3 w-3 text-emerald-600" />
                        ) : (
                          <Copy className="h-3 w-3" />
                        )}
                      </button>
                    )}
                  </div>
                ))}
              </div>
            </div>
          )}

          {/* LLM Provider Health & Latency Breakdown */}
          <div className="vo-card p-4 sm:p-5 space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <Activity className="h-4 w-4 text-[#EA580C]" />
                <h3 className="text-sm font-semibold text-[#111111]">
                  LLM Provider Health & Latency Averages
                </h3>
              </div>
              <div className="flex flex-wrap items-center gap-3 text-xs text-[#57534E]">
                <span>
                  STT: <strong className="text-[#111111]">{data.latency_averages.avg_stt_ms} ms</strong>
                </span>
                <span>
                  Agent: <strong className="text-[#111111]">{data.latency_averages.avg_agent_ms} ms</strong>
                </span>
                <span>
                  TTS: <strong className="text-[#111111]">{data.latency_averages.avg_tts_ms} ms</strong>
                </span>
                <span>
                  Total: <strong className="text-[#EA580C]">{data.latency_averages.avg_total_ms} ms</strong>
                </span>
                <button
                  type="button"
                  onClick={handleResetCooldowns}
                  className="inline-flex items-center gap-1 rounded-lg border border-[#EAE5DD] bg-[#FAF8F5] px-2.5 py-1 text-[11px] font-semibold text-[#111111] hover:border-[#EA580C]"
                >
                  <RotateCcw className="h-3 w-3" />
                  Reset Cooldowns
                </button>
              </div>
            </div>

            <div className="grid gap-3 md:grid-cols-3">
              {data.provider_health.map((ph) => (
                <div key={ph.provider} className="vo-subcard p-3.5 text-xs">
                  <div className="flex items-center justify-between">
                    <span className="font-bold uppercase text-[#111111]">{ph.provider}</span>
                    <span
                      className={`rounded-full border px-2 py-0.5 text-[10px] font-semibold uppercase ${
                        ph.state === "healthy"
                          ? "border-emerald-200 bg-emerald-50 text-emerald-700"
                          : ph.state === "cooldown"
                          ? "border-[#FED7AA] bg-[#FFF4EC] text-[#C2410C]"
                          : "border-[#EAE5DD] bg-white text-[#57534E]"
                      }`}
                    >
                      {formatProviderState(ph.state, ph.cooldown_remaining_s)}
                    </span>
                  </div>
                  <div className="mt-1 font-mono text-[11px] text-[#57534E]">{ph.model}</div>
                  <div className="mt-2 flex items-center justify-between text-[11px] text-[#57534E]">
                    <span>Calls: {ph.total_calls}</span>
                    <span>Failures: {ph.total_failures}</span>
                    {ph.last_error_code && (
                      <span className="font-semibold text-rose-600">
                        Last: {ph.last_error_code}
                      </span>
                    )}
                  </div>
                </div>
              ))}
            </div>
          </div>

          {/* Filtered Errors, Fallbacks & Escalations Feed */}
          <div className="vo-card p-4 sm:p-5">
            <div className="mb-3 flex items-center justify-between">
              <div className="flex items-center gap-2">
                <AlertCircle className="h-4 w-4 text-rose-600" />
                <h3 className="text-sm font-semibold text-[#111111]">
                  Errors, Fallbacks & Escalations Feed
                </h3>
              </div>
              <button
                type="button"
                onClick={() => {
                  setInspectedCallEvents(null);
                  setInspectedCallTitle(undefined);
                  setDrawerOpen(true);
                }}
                className="text-xs font-semibold text-[#C2410C] hover:underline"
              >
                Inspect all events →
              </button>
            </div>

            {filteredErrors.length === 0 ? (
              <p className="py-6 text-center text-xs text-[#57534E]">
                Zero fallback or error events recorded recently.
              </p>
            ) : (
              <div className="max-h-64 space-y-1.5 overflow-y-auto pr-1">
                {filteredErrors.slice(0, 20).map((ev) => (
                  <div
                    key={ev.id}
                    className="vo-subcard flex items-center justify-between gap-2 px-3 py-2 text-xs"
                  >
                    <div className="min-w-0 flex-1 truncate">
                      <span
                        className={`mr-2 inline-block h-2 w-2 rounded-full ${
                          ev.severity === "error"
                            ? "bg-rose-500"
                            : ev.severity === "warning"
                            ? "bg-[#EA580C]"
                            : "bg-emerald-600"
                        }`}
                      />
                      <span className="font-semibold text-[#111111]">
                        {formatEventType(ev.event_type)}
                      </span>
                      {ev.shop_name && (
                        <span className="ml-2 text-[#57534E]">{ev.shop_name}</span>
                      )}
                      <span className="ml-2 text-[11px] text-[#57534E]">
                        {formatIstDateTime(ev.created_at)}
                      </span>
                    </div>
                    {ev.trace_id && (
                      <button
                        type="button"
                        onClick={() => copyValue(`ev-${ev.id}`, ev.trace_id!)}
                        className="inline-flex shrink-0 items-center gap-1 rounded border border-[#EAE5DD] bg-white px-2 py-0.5 font-mono text-[10px] text-[#57534E] hover:border-[#EA580C]"
                        title="Copy OpenTelemetry trace_id"
                      >
                        {copiedKey === `ev-${ev.id}` ? (
                          <Check className="h-2.5 w-2.5 text-emerald-600" />
                        ) : (
                          <Copy className="h-2.5 w-2.5" />
                        )}
                        {ev.trace_id.slice(0, 8)}
                      </button>
                    )}
                  </div>
                ))}
              </div>
            )}
          </div>

          {/* Collapsed Diagnostics & Database Maintenance */}
          <div className="vo-card overflow-hidden">
            <button
              type="button"
              onClick={() => setDiagnosticsOpen((v) => !v)}
              className="flex w-full items-center justify-between px-4 py-3 text-left hover:bg-[#FAF8F5]"
            >
              <div className="flex items-center gap-2 text-xs font-semibold text-[#111111]">
                <Wrench className="h-3.5 w-3.5 text-[#EA580C]" />
                Testing & Maintenance (Fault-Injection + Draft Cleanup)
              </div>
              {diagnosticsOpen ? (
                <ChevronDown className="h-4 w-4 text-[#57534E]" />
              ) : (
                <ChevronRight className="h-4 w-4 text-[#57534E]" />
              )}
            </button>

            {diagnosticsOpen && (
              <div className="border-t border-[#EAE5DD] p-4 space-y-3">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <p className="text-[11px] text-[#57534E]">
                    {diagnosticCallId
                      ? `Target call session: ${diagnosticCallId}`
                      : "Start a call first to inject runtime faults on that session."}
                  </p>
                  <div className="flex items-center gap-2">
                    {archiveResult && (
                      <span className="text-[11px] font-semibold text-emerald-700">
                        {archiveResult}
                      </span>
                    )}
                    <button
                      type="button"
                      onClick={handleArchiveOpenDrafts}
                      className="inline-flex items-center gap-1.5 rounded-lg border border-[#EAE5DD] bg-[#FAF8F5] px-3 py-1.5 text-xs font-semibold text-[#111111] hover:border-[#EA580C]"
                    >
                      <Archive className="h-3.5 w-3.5 text-[#EA580C]" />
                      Archive Old Open Drafts
                    </button>
                  </div>
                </div>
                <SimulationBar
                  flags={activeSimFlags}
                  disabled={!diagnosticCallId}
                  onToggle={handleToggleDiagnosticFlag}
                />
              </div>
            )}
          </div>
        </div>
      )}

      <TraceDrawer
        events={inspectedCallEvents ?? data.recent_events}
        isOpen={drawerOpen}
        title={inspectedCallTitle}
        onClose={() => setDrawerOpen(false)}
      />

      {slipOrder && (
        <WhatsAppSlipModal
          open={Boolean(slipOrder)}
          onClose={() => setSlipOrder(null)}
          orderId={slipOrder.id}
          shopName={slipOrder.shop_name}
          drugLicenseNo={slipOrder.drug_license_no}
          phone={slipOrder.retailer_phone}
          items={slipOrder.items}
          totalInr={slipOrder.total_inr}
          confirmedAt={slipOrder.confirmed_at}
        />
      )}
    </div>
  );
}
