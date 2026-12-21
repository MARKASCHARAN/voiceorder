import type {
  AgentSettings,
  AgentSettingsResponse,
  CallBundle,
  CartesiaCatalog,
  DashboardOverview,
  Product,
  Retailer,
  SimFlags,
  TelephonyStatus,
  TurnResponse,
} from "../types/voiceorder";

async function apiFetch<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, init);
  if (!res.ok) {
    const text = await res.text();
    throw new Error(text || `Request failed with HTTP ${res.status}`);
  }
  return (await res.json()) as T;
}

export async function fetchRetailers(): Promise<Retailer[]> {
  const data = await apiFetch<{ retailers: Retailer[] }>("/api/retailers");
  return data.retailers;
}

export async function updateRetailerLanguage(
  retailerId: number,
  preferredLang: string
): Promise<Retailer> {
  const data = await apiFetch<{ retailer: Retailer }>(
    `/api/retailers/${retailerId}/language`,
    {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ preferred_lang: preferredLang }),
    }
  );
  return data.retailer;
}

export async function fetchProducts(): Promise<Product[]> {
  const data = await apiFetch<{ products: Product[] }>("/api/products");
  return data.products;
}

export async function fetchTelephonyStatus(): Promise<TelephonyStatus> {
  return apiFetch<TelephonyStatus>("/api/telephony/status");
}

export async function createCall(retailerId: number | null): Promise<CallBundle> {
  return apiFetch<CallBundle>("/api/calls", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ retailer_id: retailerId }),
  });
}

export async function placeOutboundCall(
  phoneNumber: string,
  retailerId: number | null
): Promise<CallBundle> {
  return apiFetch<CallBundle>("/api/telephony/call-out", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ phone_number: phoneNumber, retailer_id: retailerId }),
  });
}

export async function fetchCall(callId: string): Promise<CallBundle> {
  return apiFetch<CallBundle>(`/api/calls/${callId}`);
}

export async function updateSimFlags(callId: string, flags: SimFlags): Promise<CallBundle> {
  return apiFetch<CallBundle>(`/api/calls/${callId}/simulation`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(flags),
  });
}

export async function sendTextTurn(callId: string, text: string): Promise<TurnResponse> {
  return apiFetch<TurnResponse>(`/api/calls/${callId}/turns/text`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ text }),
  });
}

export async function sendAudioTurn(
  callId: string,
  blob: Blob,
  filename: string,
  signal?: AbortSignal
): Promise<TurnResponse> {
  const form = new FormData();
  form.append("file", blob, filename);
  return apiFetch<TurnResponse>(`/api/calls/${callId}/turns/audio`, {
    method: "POST",
    body: form,
    signal,
  });
}

export async function submitCallback(
  callId: string,
  preferredTime: string,
  reason: string
): Promise<CallBundle> {
  return apiFetch<CallBundle>(`/api/calls/${callId}/callback`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ preferred_time: preferredTime, reason }),
  });
}

export async function setCallDraftItem(
  callId: string,
  productId: number,
  quantity: number,
  confirmClearAll = false
): Promise<{ ok: boolean; bundle: CallBundle; action?: string; error?: string; message?: string }> {
  const res = await fetch(`/api/calls/${callId}/draft-item`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ product_id: productId, quantity, confirm_clear_all: confirmClearAll }),
  });
  const body = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(body?.message || body?.detail || `HTTP ${res.status}`);
  }
  return body;
}

export async function endCall(callId: string): Promise<CallBundle> {
  return apiFetch<CallBundle>(`/api/calls/${callId}/end`, { method: "POST" });
}

export async function fetchDashboardOverview(): Promise<DashboardOverview> {
  return apiFetch<DashboardOverview>("/api/dashboard/overview");
}

export async function acceptHandoff(callId: string): Promise<CallBundle> {
  return apiFetch<CallBundle>(`/api/dashboard/handoffs/${callId}/accept`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ note: "Accepted via Wholesaler Dashboard" }),
  });
}

export async function markHandoffUnanswered(callId: string): Promise<CallBundle> {
  return apiFetch<CallBundle>(`/api/dashboard/handoffs/${callId}/unanswered`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ note: "Marked unanswered via Wholesaler Dashboard" }),
  });
}

export async function resolveHandoff(callId: string): Promise<CallBundle> {
  return apiFetch<CallBundle>(`/api/dashboard/handoffs/${callId}/resolve`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ note: "Marked resolved via Wholesaler Dashboard" }),
  });
}

export async function markCallbackDone(callbackId: number): Promise<{ ok: boolean }> {
  return apiFetch<{ ok: boolean }>(`/api/dashboard/callbacks/${callbackId}/done`, {
    method: "POST",
  });
}

export async function archiveOpenDrafts(): Promise<{ ok: boolean; archived_count: number }> {
  return apiFetch<{ ok: boolean; archived_count: number }>(
    "/api/dashboard/archive-open-drafts",
    { method: "POST" }
  );
}

export async function resetProviderCooldowns(): Promise<void> {
  await apiFetch("/api/dashboard/providers/reset", { method: "POST" });
}

export async function fetchAgentSettings(): Promise<AgentSettingsResponse> {
  return apiFetch<AgentSettingsResponse>("/api/agent/settings");
}

export async function updateAgentSettings(
  patch: Partial<AgentSettings>
): Promise<AgentSettingsResponse> {
  return apiFetch<AgentSettingsResponse>("/api/agent/settings", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(patch),
  });
}

export async function syncCartesiaVoices(refresh = true): Promise<CartesiaCatalog> {
  return apiFetch<CartesiaCatalog>(
    `/api/agent/cartesia-voices?refresh=${refresh ? "true" : "false"}`
  );
}

export async function previewAgentVoice(payload: {
  language_code: string;
  tts_pace: number;
  tts_provider?: string;
  cartesia_voice_id?: string;
  tts_speaker?: string;
  text?: string;
}): Promise<{
  ok: boolean;
  audio_base64: string | null;
  text: string;
  tts_provider?: string;
  voice_id?: string | null;
  voice_name?: string | null;
  error?: string | null;
}> {
  return apiFetch("/api/agent/voice-preview", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}
