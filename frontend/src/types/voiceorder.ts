export interface Retailer {
  id: number;
  shop_name: string;
  phone: string;
  preferred_lang: string;
  typical_items_note: string;
}

export interface Product {
  id: number;
  name: string;
  brand: string;
  variant: string;
  unit: string;
  category: string;
  price_paise: number;
  stock: number;
  is_active: boolean;
}

export interface DraftItem {
  product_id: number;
  product_label: string;
  quantity: number;
  unit_price_paise: number;
  unit_price_inr: string;
  line_total_paise?: number;
  line_total_inr: string;
  current_stock?: number;
}

export interface OrderDraft {
  order_id: number | null;
  status: string;
  delivery_note: string;
  subtotal_paise: number;
  total_paise: number;
  total_inr: string;
  items: DraftItem[];
  confirmed_at?: string | null;
}

export interface SimFlags {
  force_groq_429?: boolean;
  simulate_outage?: boolean;
  simulate_unanswered?: boolean;
}

export interface TranscriptEntry {
  id?: string;
  role: "user" | "assistant" | "system";
  text: string;
  provider?: string;
  model?: string;
  language?: string;
  tool_traces?: ToolTrace[];
  fallback_events?: FallbackEvent[];
  latencies?: { stt_ms: number; agent_ms: number; tts_ms: number; total_ms: number };
  trace_id?: string | null;
  created_at?: string;
}

export interface CallSession {
  id: string;
  retailer_id: number | null;
  shop_name: string | null;
  caller_phone: string | null;
  direction?: "web" | "inbound" | "outbound";
  exotel_call_sid?: string | null;
  exotel_stream_sid?: string | null;
  language: string;
  status: string;
  handoff_reason: string | null;
  handoff_summary: Record<string, unknown> | null;
  active_llm_provider: string | null;
  stt_failure_count: number;
  sim_flags: SimFlags;
  transcript?: TranscriptEntry[];
  started_at: string | null;
  ended_at: string | null;
}

export interface CallbackItem {
  id: number;
  call_id?: string;
  order_id?: number | null;
  shop_name?: string;
  retailer_phone?: string;
  preferred_time: string;
  reason: string;
  status: string;
  created_at: string;
}

export interface CallEventItem {
  id: number;
  call_id?: string | null;
  shop_name?: string | null;
  trace_id: string | null;
  event_type: string;
  severity: string;
  payload: Record<string, unknown>;
  created_at: string;
}

export interface CallBundle {
  session: CallSession;
  draft: OrderDraft | null;
  callbacks: CallbackItem[];
  events: CallEventItem[];
  greeting_text?: string;
  greeting_audio_base64?: string | null;
  greeting_tts_provider?: string;
  exotel_call_sid?: string;
  stream_url?: string;
}

export interface TelephonyStatus {
  ready: boolean;
  exotel_configured: boolean;
  missing: string[];
  subdomain: string;
  exophone_masked: string;
  exophone_configured: boolean;
  sample_rate: number;
  handoff_mode: string;
  flow_configured: boolean;
  shopkeeper_configured: boolean;
  shopkeeper_masked: string;
  public_base_url: string;
  stream_wss_url: string;
  passthru_url: string;
  status_callback_url: string;
}

export type TtsProviderMode = "auto" | "cartesia" | "sarvam";

export interface CartesiaVoiceOption {
  id: string;
  name: string;
  description: string;
  language: string;
  gender: string;
  is_featured: boolean;
}

export interface CartesiaCatalog {
  configured: boolean;
  voices: CartesiaVoiceOption[];
  voices_by_lang: Record<string, CartesiaVoiceOption[]>;
  recommended_defaults: Record<string, string>;
  error?: string | null;
}

export interface AgentSettings {
  default_language: string;
  language_mode: "auto_mirror" | "fixed";
  enabled_languages: string[];
  tts_provider?: TtsProviderMode;
  tts_speaker: string;
  tts_pace: number;
  voice_notes: string;
  custom_greeting: string;
  language_voices?: Record<string, string>;
  cartesia_voices?: Record<string, string>;
  custom_greetings?: Record<string, string>;
}

export interface LanguageOption {
  code: string;
  label: string;
}

export interface VoiceOption {
  id: string;
  label: string;
  lang: string;
}

export interface AgentSettingsResponse {
  settings: AgentSettings;
  languages: LanguageOption[];
  voices: VoiceOption[];
  cartesia?: CartesiaCatalog;
}

export interface ToolTrace {
  tool: string;
  args: Record<string, unknown>;
  result: Record<string, unknown>;
  duration_ms?: number;
}

export interface FallbackEvent {
  provider: string;
  model: string;
  attempt: number;
  error_code: number | string;
  retry_after_s?: number | null;
  latency_ms: number;
  error: string;
  simulated?: boolean;
}

export interface TurnResponse {
  call_id: string;
  user_text: string;
  reply_text: string;
  language_code: string;
  active_provider: string;
  active_model: string;
  audio_base64: string | null;
  tts_provider: string;
  stt_ms: number;
  agent_ms: number;
  tts_ms: number;
  total_ms: number;
  trace_id: string | null;
  tool_traces: ToolTrace[];
  fallback_events: FallbackEvent[];
  session_status: string;
  handoff_summary: Record<string, unknown> | null;
  draft: OrderDraft | null;
  stt_escalated?: boolean;
}

export interface ProviderHealthItem {
  provider: string;
  model: string;
  state: "healthy" | "cooldown" | "unconfigured";
  configured: boolean;
  cooldown_remaining_s: number;
  consecutive_failures: number;
  total_calls: number;
  total_failures: number;
  last_error_code: number | string | null;
  last_error_message: string | null;
}

export interface LiveCallSummary {
  call_id: string;
  status: string;
  direction: "web" | "inbound" | "outbound";
  caller_phone: string;
  exotel_call_sid: string | null;
  shop_name: string;
  language: string;
  active_llm_provider: string | null;
  transcript: TranscriptEntry[];
  started_at: string | null;
  ended_at: string | null;
}

export interface DashboardOverview {
  kpis: {
    todays_calls: number;
    confirmed_orders: number;
    needs_attention: number;
    pending_callbacks: number;
    fallback_events: number;
  };
  confirmed_orders: Array<{
    id: number;
    call_id: string;
    shop_name: string;
    retailer_phone: string;
    status: string;
    delivery_note: string;
    total_paise: number;
    total_inr: string;
    idempotency_key: string | null;
    confirmed_at: string | null;
    items: DraftItem[];
  }>;
  handoff_queue: Array<{
    call_id: string;
    status: string;
    direction?: string;
    exotel_call_sid?: string | null;
    shop_name: string;
    retailer_phone: string;
    language: string;
    handoff_reason: string | null;
    handoff_summary: Record<string, unknown>;
    active_llm_provider: string | null;
    sim_flags: SimFlags;
    started_at: string | null;
  }>;
  live_calls: LiveCallSummary[];
  callbacks: CallbackItem[];
  provider_health: ProviderHealthItem[];
  latency_averages: {
    avg_stt_ms: number;
    avg_agent_ms: number;
    avg_tts_ms: number;
    avg_total_ms: number;
  };
  phoenix_url: string;
  recent_events: CallEventItem[];
  error_events?: CallEventItem[];
}
