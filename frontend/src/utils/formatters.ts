const SESSION_STATUS_LABELS: Record<string, string> = {
  active: "On Call",
  in_progress: "On Call",
  ringing: "Ringing",
  initiating: "Dialing",
  handoff_requested: "Waiting for Pharmacist",
  human_connected: "Pharmacist Connected",
  completed: "Completed",
  ended: "Ended",
  failed: "Failed",
  no_answer: "Unanswered",
  unanswered: "Unanswered",
  resolved: "Resolved",
};

const HANDOFF_REASON_LABELS: Record<string, string> = {
  rx_schedule_h_handoff: "Schedule H Rx Review",
  rx_schedule_h1_handoff: "Schedule H1 Rx Review",
  schedule_h: "Schedule H Rx Review",
  schedule_h1: "Schedule H1 Rx Review",
  schedule_h_handoff: "Schedule H Rx Review",
  schedule_h1_handoff: "Schedule H1 Rx Review",
  price_dispute: "Price Dispute",
  discount_request: "Discount Request",
  credit_query: "Credit Terms Query",
  credit_limit: "Credit Limit Review",
  license_check: "Form 20B/21B Check",
  form_20b_21b: "Form 20B/21B Check",
  syrup_license_check: "Form 20B/21B Syrup Check",
  dl_expired: "Expired Drug License",
  dl_pending: "Pending Drug License",
  dosage_query: "Dosage Query",
  medical_advice: "Clinical Query",
  dtmf_0: "Keypad 0 Transfer",
  human_requested: "Caller Requested Pharmacist",
  caller_requested_human: "Caller Requested Pharmacist",
  stt_low_confidence: "Unclear Audio Escalation",
  stt_failure: "Audio Escalation",
  out_of_stock_escalation: "Out of Stock Review",
  no_substitution_rx: "Rx No-Substitution Escalation",
  pharmacist_review: "Pharmacist Review",
};

const CALLBACK_STATUS_LABELS: Record<string, string> = {
  pending: "Pending",
  done: "Done",
  completed: "Done",
  cancelled: "Cancelled",
};

const EVENT_TYPE_LABELS: Record<string, string> = {
  human_handoff_requested: "Pharmacist Review Requested",
  human_handoff_accepted: "Pharmacist Connected",
  human_handoff_unanswered: "Pharmacist Unanswered",
  human_handoff_resolved: "Escalation Resolved",
  llm_fallback: "LLM Provider Failover",
  provider_fallback: "Provider Failover",
  stt_error: "STT Error",
  tts_error: "TTS Error",
  order_confirmed: "Order Confirmed",
  call_started: "Call Started",
  call_ended: "Call Ended",
  callback_requested: "Callback Requested",
  missed_demand_logged: "Missed Demand Logged",
};

function humanizeToken(token: string): string {
  const cleaned = token.trim().replace(/^[-_]+|[-_]+$/g, "");
  if (!cleaned) return "";
  return cleaned
    .replace(/[_-]+/g, " ")
    .replace(/\b\w/g, (ch) => ch.toUpperCase())
    .replace(/\bRx\b/g, "Rx")
    .replace(/\bDl\b/g, "DL")
    .replace(/\bH1\b/g, "H1")
    .replace(/\bOtc\b/g, "OTC")
    .replace(/\bStt\b/g, "STT")
    .replace(/\bTts\b/g, "TTS")
    .replace(/\bLlm\b/g, "LLM")
    .replace(/\bDtmf\b/g, "DTMF")
    .replace(/\bPtr\b/g, "PTR")
    .replace(/\bGst\b/g, "GST")
    .replace(/\b20b\b/gi, "20B")
    .replace(/\b21b\b/gi, "21B");
}

export function formatSessionStatus(status: string | null | undefined): string {
  if (!status) return "Unknown";
  const key = status.trim().toLowerCase();
  if (SESSION_STATUS_LABELS[key]) return SESSION_STATUS_LABELS[key];
  return humanizeToken(key);
}

export function formatHandoffReason(reason: string | null | undefined): string {
  if (!reason) return "Pharmacist Review";
  const parts = reason
    .split(/[;|]/)
    .map((p) => p.trim())
    .filter(Boolean);
  if (parts.length === 0) return "Pharmacist Review";
  return parts
    .map((part) => {
      const key = part.toLowerCase();
      if (HANDOFF_REASON_LABELS[key]) return HANDOFF_REASON_LABELS[key];
      return humanizeToken(part);
    })
    .join(" · ");
}

export function formatCallbackStatus(status: string | null | undefined): string {
  if (!status) return "Pending";
  const key = status.trim().toLowerCase();
  return CALLBACK_STATUS_LABELS[key] || humanizeToken(key);
}

export function formatDrugLicenseStatus(status: string | null | undefined): string {
  if (!status) return "";
  const upper = status.trim().toUpperCase();
  if (upper === "VERIFIED") return "DL Verified";
  if (upper === "EXPIRED") return "DL Expired";
  if (upper === "PENDING") return "DL Pending";
  return `DL ${humanizeToken(status)}`;
}

export function formatEventType(eventType: string | null | undefined): string {
  if (!eventType) return "System Event";
  const key = eventType.trim().toLowerCase();
  return EVENT_TYPE_LABELS[key] || humanizeToken(key);
}

export function formatProviderState(state: string, cooldownRemainingS?: number): string {
  if (state === "cooldown") {
    return `Cooldown (${cooldownRemainingS ?? 0}s)`;
  }
  if (state === "healthy") return "Healthy";
  if (state === "unconfigured") return "Not Configured";
  return humanizeToken(state);
}

export type HeaderLineState = {
  label: string;
  pillCls: string;
  dotCls: string;
};

export function getHeaderLineState(
  sessionStatus: string | null | undefined
): HeaderLineState {
  if (sessionStatus === "handoff_requested") {
    return {
      label: "Waiting for Pharmacist",
      pillCls: "border-amber-200 bg-amber-50 text-amber-800",
      dotCls: "bg-amber-500 animate-pulse",
    };
  }
  if (
    sessionStatus &&
    !["completed", "ended", "failed", "no_answer", "unanswered"].includes(sessionStatus)
  ) {
    return {
      label: "On Call",
      pillCls: "border-[#FED7AA] bg-[#FFF4EC] text-[#C2410C]",
      dotCls: "bg-[#EA580C] animate-pulse",
    };
  }
  return {
    label: "Line Ready",
    pillCls: "border-emerald-200 bg-emerald-50 text-emerald-800",
    dotCls: "bg-emerald-500 animate-pulse",
  };
}
