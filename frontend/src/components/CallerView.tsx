import { useEffect, useRef, useState } from "react";
import {
  Check,
  CheckCircle2,
  ChevronDown,
  Clock,
  Copy,
  Eye,
  EyeOff,
  MessageCircle,
  Mic,
  MicOff,
  Package,
  Phone,
  PhoneCall,
  PhoneForwarded,
  PhoneOutgoing,
  Send,
  ShoppingBag,
  Sparkles,
  Volume2,
  VolumeX,
} from "lucide-react";
import {
  buildWhatsAppReceiptUrl,
  formatOrderReceiptText,
  maskPhoneNumber,
} from "../utils/receipt";
import {
  createCall,
  endCall,
  fetchCall,
  fetchProducts,
  fetchRetailers,
  fetchTelephonyStatus,
  placeOutboundCall,
  sendAudioTurn,
  sendTextTurn,
  submitCallback,
} from "../api/client";
import type {
  CallBundle,
  Product,
  Retailer,
  TelephonyStatus,
  TranscriptEntry,
  TurnResponse,
} from "../types/voiceorder";

type AgentPhase =
  | "Idle"
  | "Dialing"
  | "Listening"
  | "Transcribing"
  | "Thinking"
  | "Speaking";

const MAX_RECORD_SECONDS = 28;

const SAMPLE_LINES = [
  "2 Surf Excel 1kg aur 3 Tata Salt bhej do",
  "10 Fortune Sunlite oil aur 2 Saffola Gold chahiye",
  "రెండు Amul Taaza 1L ప్యాకెట్లు పంపండి",
  "Haan confirm kar do",
  "Discount ke liye shopkeeper se baat karni hai",
  "Thank you, call end kar do",
];

function getSupportedMimeType(): string {
  const candidates = [
    "audio/webm;codecs=opus",
    "audio/webm",
    "audio/mp4",
    "audio/ogg;codecs=opus",
    "audio/ogg",
  ];
  for (const type of candidates) {
    if (typeof MediaRecorder !== "undefined" && MediaRecorder.isTypeSupported(type)) {
      return type;
    }
  }
  return "";
}

function statusPillClasses(status: string | undefined): string {
  switch (status) {
    case "confirmed":
      return "border-emerald-200 bg-emerald-50 text-emerald-700";
    case "awaiting_confirmation":
    case "human_review":
    case "handoff_requested":
      return "border-[#FED7AA] bg-[#FFF4EC] text-[#C2410C]";
    case "abandoned":
    case "failed":
    case "no_answer":
      return "border-rose-200 bg-rose-50 text-rose-700";
    default:
      return "border-[#EAE5DD] bg-[#FAF8F5] text-[#57534E]";
  }
}

export function CallerView({
  externalCallId,
  onActiveCallIdChange,
}: {
  externalCallId?: string | null;
  onActiveCallIdChange?: (callId: string | null) => void;
}) {
  const [retailers, setRetailers] = useState<Retailer[]>([]);
  const [selectedRetailerId, setSelectedRetailerId] = useState<number | "unknown">(1);
  const [dialPhone, setDialPhone] = useState<string>("+919848011111");
  const [telephony, setTelephony] = useState<TelephonyStatus | null>(null);
  const [products, setProducts] = useState<Product[]>([]);
  const [showCatalogue, setShowCatalogue] = useState(false);
  const [samplesOpen, setSamplesOpen] = useState(false);

  const [bundle, setBundle] = useState<CallBundle | null>(null);
  const [textInput, setTextInput] = useState("");
  const [phase, setPhase] = useState<AgentPhase>("Idle");
  const [activeProviderLabel, setActiveProviderLabel] = useState<string>("");
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const [isRecording, setIsRecording] = useState(false);
  const [recordSeconds, setRecordSeconds] = useState(0);
  const [autoSpeak, setAutoSpeak] = useState(true);
  const [maskPhone, setMaskPhone] = useState(false);
  const [copiedReceipt, setCopiedReceipt] = useState(false);

  const [callbackTime, setCallbackTime] = useState("Within 30 minutes");
  const [callbackReason, setCallbackReason] = useState("Shopkeeper missed handoff");
  const [callbackSavedMsg, setCallbackSavedMsg] = useState<string | null>(null);

  const mediaRecorderRef = useRef<MediaRecorder | null>(null);
  const chunksRef = useRef<BlobPart[]>([]);
  const recordTimerRef = useRef<number | null>(null);
  const audioRef = useRef<HTMLAudioElement | null>(null);
  const chatEndRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    fetchRetailers()
      .then((list) => {
        setRetailers(list);
        if (list.length > 0) setDialPhone(list[0].phone);
      })
      .catch(() => {});
    fetchProducts().then(setProducts).catch(() => {});
    fetchTelephonyStatus().then(setTelephony).catch(() => {});
  }, []);

  useEffect(() => {
    if (externalCallId && externalCallId !== bundle?.session.id) {
      fetchCall(externalCallId)
        .then((loaded) => {
          setBundle(loaded);
          onActiveCallIdChange?.(loaded.session.id);
        })
        .catch(() => {});
    }
  }, [externalCallId]);

  const transcript: TranscriptEntry[] = bundle?.session.transcript ?? [];

  useEffect(() => {
    chatEndRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [transcript.length]);

  const callId = bundle?.session.id ?? null;
  const sessionStatus = bundle?.session.status ?? "idle";

  useEffect(() => {
    onActiveCallIdChange?.(callId);
  }, [callId]);

  useEffect(() => {
    if (!callId) return;
    const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
    const ws = new WebSocket(`${protocol}//${window.location.host}/ws/calls/${callId}`);
    ws.onmessage = (event) => {
      try {
        const msg = JSON.parse(event.data);
        if (msg.type === "session_update" && msg.data) {
          setBundle(msg.data as CallBundle);
        }
      } catch {
        // ignore malformed frames
      }
    };
    return () => {
      ws.close();
    };
  }, [callId]);

  useEffect(() => {
    if (!callId || ["completed", "ended", "failed"].includes(sessionStatus)) return;
    const timer = window.setInterval(() => {
      fetchCall(callId).then(setBundle).catch(() => {});
    }, 2000);
    return () => window.clearInterval(timer);
  }, [callId, sessionStatus]);

  function handleRetailerChange(val: string) {
    if (val === "unknown") {
      setSelectedRetailerId("unknown");
      setDialPhone("");
      return;
    }
    const id = Number(val);
    setSelectedRetailerId(id);
    const match = retailers.find((r) => r.id === id);
    if (match) setDialPhone(match.phone);
  }

  function playReplyAudio(audioBase64: string | null, text: string, lang: string) {
    if (!autoSpeak || !text) {
      setPhase("Idle");
      return;
    }
    if (audioBase64) {
      try {
        setPhase("Speaking");
        if (audioRef.current) audioRef.current.pause();
        const audio = new Audio(`data:audio/wav;base64,${audioBase64}`);
        audioRef.current = audio;
        audio.onended = () => setPhase("Idle");
        audio.onerror = () => speakWithBrowserFallback(text, lang);
        audio.play().catch(() => speakWithBrowserFallback(text, lang));
        return;
      } catch {
        // fall through
      }
    }
    speakWithBrowserFallback(text, lang);
  }

  function speakWithBrowserFallback(text: string, lang: string) {
    if (typeof window === "undefined" || !("speechSynthesis" in window)) {
      setPhase("Idle");
      return;
    }
    try {
      window.speechSynthesis.cancel();
      const utter = new SpeechSynthesisUtterance(text);
      utter.lang = lang || "en-IN";
      utter.rate = 1.0;
      setPhase("Speaking");
      utter.onend = () => setPhase("Idle");
      utter.onerror = () => setPhase("Idle");
      window.speechSynthesis.speak(utter);
    } catch {
      setPhase("Idle");
    }
  }

  async function handleStartBrowserCall() {
    setErrorMsg(null);
    setCallbackSavedMsg(null);
    setActiveProviderLabel("");
    setSamplesOpen(false);
    try {
      const rid = selectedRetailerId === "unknown" ? null : selectedRetailerId;
      const created = await createCall(rid);
      setBundle(created);
      if (created.greeting_text) {
        playReplyAudio(
          created.greeting_audio_base64 ?? null,
          created.greeting_text,
          created.session.language
        );
      }
      fetchProducts().then(setProducts).catch(() => {});
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Failed to start browser voice session");
    }
  }

  async function handleOutboundPhoneCall() {
    if (!dialPhone.trim()) {
      setErrorMsg("Enter a phone number (e.g. +9198...) to dial via Exotel.");
      return;
    }
    setErrorMsg(null);
    setCallbackSavedMsg(null);
    setSamplesOpen(false);
    setPhase("Dialing");
    try {
      const rid = selectedRetailerId === "unknown" ? null : selectedRetailerId;
      const initiated = await placeOutboundCall(dialPhone.trim(), rid);
      setBundle(initiated);
      setPhase("Idle");
    } catch (err) {
      setPhase("Idle");
      setErrorMsg(err instanceof Error ? err.message : "Failed to place Exotel call");
    }
  }

  async function handleEndCall() {
    if (!callId) return;
    if (isRecording) stopRecording();
    try {
      const updated = await endCall(callId);
      setBundle(updated);
      setPhase("Idle");
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Failed to end call");
    }
  }

  function applyTurnResponse(res: TurnResponse) {
    setActiveProviderLabel(`${res.active_provider} · ${res.active_model}`);
    fetchCall(res.call_id).then(setBundle).catch(() => {});
    fetchProducts().then(setProducts).catch(() => {});
    playReplyAudio(res.audio_base64, res.reply_text, res.language_code);
  }

  async function handleSendText(overrideText?: string) {
    if (!callId) return;
    const msg = (overrideText ?? textInput).trim();
    if (!msg) return;
    setErrorMsg(null);
    setSamplesOpen(false);
    if (!overrideText) setTextInput("");
    setPhase("Thinking");
    try {
      const res = await sendTextTurn(callId, msg);
      applyTurnResponse(res);
    } catch (err) {
      setPhase("Idle");
      setErrorMsg(err instanceof Error ? err.message : "Turn failed");
    }
  }

  async function startRecording() {
    if (!callId || isRecording) return;
    setErrorMsg(null);
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      const mimeType = getSupportedMimeType();
      const recorder = mimeType
        ? new MediaRecorder(stream, { mimeType })
        : new MediaRecorder(stream);

      chunksRef.current = [];
      recorder.ondataavailable = (ev) => {
        if (ev.data && ev.data.size > 0) chunksRef.current.push(ev.data);
      };

      recorder.onstop = async () => {
        stream.getTracks().forEach((t) => t.stop());
        if (recordTimerRef.current) {
          window.clearInterval(recordTimerRef.current);
          recordTimerRef.current = null;
        }
        setIsRecording(false);
        setRecordSeconds(0);

        const actualType = recorder.mimeType || mimeType || "audio/webm";
        const baseMime = actualType.split(";")[0].trim().toLowerCase() || "audio/webm";
        const ext = baseMime.includes("mp4")
          ? "mp4"
          : baseMime.includes("ogg")
            ? "ogg"
            : "webm";
        const blob = new Blob(chunksRef.current, { type: baseMime });
        if (blob.size < 200) {
          setPhase("Idle");
          setErrorMsg("Recording was too short. Hold or speak for at least 1 second.");
          return;
        }

        setPhase("Transcribing");
        try {
          const res = await sendAudioTurn(callId, blob, `voice.${ext}`);
          applyTurnResponse(res);
        } catch (err) {
          setPhase("Idle");
          setErrorMsg(err instanceof Error ? err.message : "Audio upload failed");
        }
      };

      mediaRecorderRef.current = recorder;
      recorder.start(250);
      setIsRecording(true);
      setPhase("Listening");
      const startedAt = Date.now();

      recordTimerRef.current = window.setInterval(() => {
        const elapsed = Math.floor((Date.now() - startedAt) / 1000);
        setRecordSeconds(elapsed);
        if (elapsed >= MAX_RECORD_SECONDS) stopRecording();
      }, 200);
    } catch (err) {
      setPhase("Idle");
      setErrorMsg(
        err instanceof Error
          ? `Microphone error: ${err.message}. Use text input or outbound phone call.`
          : "Microphone access denied."
      );
    }
  }

  function stopRecording() {
    if (mediaRecorderRef.current && mediaRecorderRef.current.state !== "inactive") {
      mediaRecorderRef.current.stop();
    }
  }

  async function handleCallbackSubmit(e: React.FormEvent) {
    e.preventDefault();
    if (!callId) return;
    try {
      const updated = await submitCallback(callId, callbackTime, callbackReason);
      setBundle(updated);
      setCallbackSavedMsg("Callback request saved! The wholesaler will call you back.");
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Failed to save callback request");
    }
  }

  const draft = bundle?.draft;
  const session = bundle?.session;
  const isPstnSession = session?.direction === "outbound" || session?.direction === "inbound";
  const isCallOpen = Boolean(session && !["completed", "ended", "failed"].includes(session.status));
  const isUnanswered = session?.status === "no_answer" || session?.status === "unanswered";

  return (
    <div className="space-y-4">
      {/* Slim Live Call Control Bar */}
      <div className="vo-card p-4 space-y-3.5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2.5">
            <div className="flex h-8 w-8 items-center justify-center rounded-xl bg-[#FFF4EC] text-[#EA580C] ring-1 ring-[#FED7AA]">
              <Phone className="h-4 w-4" />
            </div>
            <div>
              <h2 className="text-sm font-semibold text-[#111111]">Live Call Console</h2>
              <p className="text-[11px] text-[#57534E]">
                Place Exotel PSTN calls or talk directly via browser mic & chat
              </p>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <span
              className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-[11px] font-semibold ${
                telephony?.ready
                  ? "border-emerald-200 bg-emerald-50 text-emerald-700"
                  : "border-[#FED7AA] bg-[#FFF4EC] text-[#C2410C]"
              }`}
            >
              {telephony?.ready && (
                <span className="h-1.5 w-1.5 rounded-full bg-emerald-500 animate-pulse" />
              )}
              {telephony?.ready
                ? `Exotel Live · ${telephony.exophone_masked}`
                : telephony?.exotel_configured
                ? "Exotel Configured · Set Tunnel URL"
                : "Browser Voice Ready"}
            </span>

            <button
              type="button"
              onClick={() => setAutoSpeak((v) => !v)}
              className="inline-flex items-center gap-1.5 rounded-xl border border-[#EAE5DD] bg-[#FAF8F5] px-2.5 py-1 text-xs font-medium text-[#111111] transition hover:border-[#D6CFC4]"
            >
              {autoSpeak ? (
                <Volume2 className="h-3.5 w-3.5 text-[#EA580C]" />
              ) : (
                <VolumeX className="h-3.5 w-3.5 text-[#57534E]" />
              )}
              Audio {autoSpeak ? "On" : "Muted"}
            </button>

            <div className="inline-flex items-center gap-1.5 rounded-full border border-[#EAE5DD] bg-[#FAF8F5] px-2.5 py-1 text-xs">
              <span
                className={`h-2 w-2 rounded-full ${
                  phase === "Idle"
                    ? "bg-stone-400"
                    : phase === "Listening"
                    ? "bg-rose-500 animate-ping"
                    : "bg-[#EA580C] animate-pulse"
                }`}
              />
              <span className="font-medium text-[#111111]">{phase}</span>
            </div>

            {(activeProviderLabel || session?.active_llm_provider) && (
              <span className="rounded-full border border-[#EAE5DD] bg-[#FAF8F5] px-2.5 py-1 font-mono text-[11px] font-medium text-[#57534E]">
                {activeProviderLabel || session?.active_llm_provider}
              </span>
            )}
          </div>
        </div>

        {/* Dialer & Call Action Row */}
        <div className="grid gap-3 border-t border-[#EAE5DD] pt-3.5 md:grid-cols-12">
          <div className="md:col-span-4">
            <label className="block text-[11px] font-medium text-[#57534E]">
              Retailer Profile
            </label>
            <select
              value={selectedRetailerId}
              onChange={(e) => handleRetailerChange(e.target.value)}
              className="mt-1 w-full rounded-xl border border-[#EAE5DD] bg-[#FAF8F5] px-3 py-2 text-xs font-medium text-[#111111] focus:border-[#EA580C] focus:bg-white focus:outline-none"
            >
              {retailers.map((r) => (
                <option key={r.id} value={r.id}>
                  {r.shop_name} ({r.preferred_lang}) · {maskPhone ? maskPhoneNumber(r.phone) : r.phone}
                </option>
              ))}
              <option value="unknown">Walk-In / Custom Phone Number</option>
            </select>
          </div>

          <div className="md:col-span-4">
            <div className="flex items-center justify-between">
              <label className="block text-[11px] font-medium text-[#57534E]">
                Phone Number (Exotel PSTN)
              </label>
              <button
                type="button"
                onClick={() => setMaskPhone((v) => !v)}
                className="inline-flex items-center gap-1 text-[10px] font-medium text-[#57534E] hover:text-[#111111]"
                title="Mask private digits while sharing screen"
              >
                {maskPhone ? <Eye className="h-3 w-3" /> : <EyeOff className="h-3 w-3" />}
                {maskPhone ? "Show" : "Hide"}
              </button>
            </div>
            <div className="mt-1 flex gap-2">
              <input
                type="tel"
                value={maskPhone ? maskPhoneNumber(dialPhone) : dialPhone}
                readOnly={maskPhone}
                onChange={(e) => {
                  if (!maskPhone) setDialPhone(e.target.value);
                }}
                placeholder="+919876543210"
                className="w-full rounded-xl border border-[#EAE5DD] bg-[#FAF8F5] px-3 py-2 text-xs text-[#111111] placeholder:text-stone-400 focus:border-[#EA580C] focus:bg-white focus:outline-none"
              />
              <button
                type="button"
                disabled={phase === "Dialing"}
                onClick={handleOutboundPhoneCall}
                className="inline-flex shrink-0 items-center gap-1.5 rounded-xl bg-[#EA580C] px-3.5 py-2 text-xs font-semibold text-white shadow-sm transition hover:bg-[#C2410C] disabled:opacity-50"
              >
                <PhoneOutgoing className="h-3.5 w-3.5" />
                Call Phone
              </button>
            </div>
          </div>

          <div className="flex items-end gap-2 md:col-span-4">
            <button
              type="button"
              onClick={handleStartBrowserCall}
              className="inline-flex flex-1 items-center justify-center gap-1.5 rounded-xl border border-[#111111] bg-white px-3 py-2 text-xs font-semibold text-[#111111] transition hover:bg-[#FAF8F5]"
            >
              <PhoneCall className="h-3.5 w-3.5" />
              {bundle ? "New Browser Call" : "Start Browser Call"}
            </button>
            {isCallOpen && (
              <button
                type="button"
                onClick={handleEndCall}
                className="rounded-xl border border-rose-200 bg-rose-50 px-3 py-2 text-xs font-semibold text-rose-700 transition hover:bg-rose-100"
              >
                Hang Up
              </button>
            )}
          </div>
        </div>
      </div>

      {errorMsg && (
        <div className="rounded-xl border border-rose-200 bg-rose-50 px-4 py-2.5 text-xs font-medium text-rose-800">
          {errorMsg}
        </div>
      )}

      {/* Handoff Banners */}
      {session?.status === "handoff_requested" && (
        <div className="rounded-xl border border-[#FED7AA] bg-[#FFF4EC] p-4">
          <div className="flex items-center gap-2 text-sm font-semibold text-[#C2410C]">
            <PhoneForwarded className="h-4 w-4 animate-pulse" />
            Ringing Shopkeeper — Waiting to Accept
          </div>
          <p className="mt-1 text-xs text-[#57534E]">
            Reason: <span className="font-semibold text-[#111111]">{session.handoff_reason || "Escalated"}</span> — Structured brief sent to Wholesaler Dashboard{telephony?.handoff_mode === "bridge" && telephony?.shopkeeper_configured ? ` (${telephony.shopkeeper_masked})` : ""}.
          </p>
        </div>
      )}

      {session?.status === "human_connected" && (
        <div className="rounded-xl border border-emerald-200 bg-emerald-50 p-4">
          <div className="flex items-center gap-2 text-sm font-semibold text-emerald-800">
            <CheckCircle2 className="h-4 w-4" />
            Connected to Shopkeeper
          </div>
          <p className="mt-1 text-xs text-emerald-700">
            The shopkeeper is connected with full order draft context.
          </p>
        </div>
      )}

      {isUnanswered && (
        <div className="rounded-xl border border-rose-200 bg-rose-50 p-4 space-y-3">
          <div className="flex items-center gap-2 text-sm font-semibold text-rose-800">
            <Clock className="h-4 w-4" />
            Shopkeeper Unanswered — Schedule a Callback
          </div>
          {callbackSavedMsg ? (
            <p className="text-xs font-medium text-emerald-700">{callbackSavedMsg}</p>
          ) : (
            <form onSubmit={handleCallbackSubmit} className="grid gap-2 sm:grid-cols-3">
              <input
                value={callbackTime}
                onChange={(e) => setCallbackTime(e.target.value)}
                placeholder="Preferred callback time"
                className="rounded-lg border border-rose-200 bg-white px-3 py-1.5 text-xs text-[#111111]"
              />
              <input
                value={callbackReason}
                onChange={(e) => setCallbackReason(e.target.value)}
                placeholder="Reason / item needed"
                className="rounded-lg border border-rose-200 bg-white px-3 py-1.5 text-xs text-[#111111]"
              />
              <button
                type="submit"
                className="rounded-lg bg-[#EA580C] px-3 py-1.5 text-xs font-semibold text-white hover:bg-[#C2410C]"
              >
                Request Callback
              </button>
            </form>
          )}
        </div>
      )}

      {/* Main Two-Column Grid (~65% Transcript / ~35% Fresh Cart) */}
      <div className="grid gap-4 lg:grid-cols-12">
        <div className="vo-card flex flex-col overflow-hidden lg:col-span-8">
          <div className="flex items-center justify-between border-b border-[#EAE5DD] bg-[#FAF8F5] px-4 py-3">
            <div>
              <h2 className="text-sm font-semibold text-[#111111]">Live Call Transcript</h2>
              <p className="text-[11px] text-[#57534E]">
                {session
                  ? `Session ${session.id.slice(0, 8)} · ${session.direction?.toUpperCase() || "WEB"} · ${
                      session.shop_name ||
                      (maskPhone ? maskPhoneNumber(session.caller_phone) : session.caller_phone) ||
                      "Caller"
                    } · Status: ${session.status}`
                  : "Dial a phone number or start a browser call to begin"}
              </p>
            </div>
            {isRecording && (
              <span className="rounded-full border border-rose-200 bg-rose-50 px-2.5 py-1 font-mono text-xs font-semibold text-rose-700">
                REC 00:{String(recordSeconds).padStart(2, "0")} / 00:{MAX_RECORD_SECONDS}
              </span>
            )}
          </div>

          <div className="min-h-0 flex-1 h-[440px] max-h-[440px] space-y-3 overflow-y-auto bg-[#FAF8F5]/60 p-4 pb-6">
            {transcript.length === 0 && (
              <div className="flex h-full flex-col items-center justify-center text-center">
                <div className="mb-3 flex h-12 w-12 items-center justify-center rounded-2xl border border-[#FED7AA] bg-[#FFF4EC]">
                  <Sparkles className="h-6 w-6 text-[#EA580C]" />
                </div>
                <p className="text-sm font-semibold text-[#111111]">
                  {session?.status === "ringing"
                    ? `Ringing ${maskPhone ? maskPhoneNumber(session.caller_phone) : session.caller_phone}... speech appears here once answered.`
                    : "Click Call Phone for Exotel PSTN, or Start Browser Call."}
                </p>
                <p className="mt-1 max-w-md text-xs text-[#57534E]">
                  Speaks naturally in Telugu, Hindi / Hinglish, and English with live database stock locks. Language & Voice settings live in Wholesaler Dashboard.
                </p>
              </div>
            )}

            {transcript.map((item, idx) => (
              <div
                key={item.id ?? `turn-${idx}`}
                className={`flex flex-col ${item.role === "user" ? "items-end" : "items-start"}`}
              >
                <div
                  className={`max-w-[85%] rounded-2xl px-4 py-2.5 text-sm shadow-[0_1px_2px_rgba(17,17,17,0.04)] ${
                    item.role === "user"
                      ? "border border-[#FED7AA] bg-[#FFF4EC] text-[#111111]"
                      : item.role === "system"
                      ? "border border-[#EAE5DD] bg-[#FAF8F5] text-xs text-[#57534E]"
                      : "border border-[#EAE5DD] bg-white text-[#111111]"
                  }`}
                >
                  <p className="whitespace-pre-wrap leading-relaxed">{item.text}</p>

                  {item.fallback_events && item.fallback_events.length > 0 && (
                    <div className="mt-2 rounded-lg border border-[#FED7AA] bg-[#FFF4EC] px-2.5 py-1 text-[11px] font-medium text-[#C2410C]">
                      Failover: {item.fallback_events.map((f) => `${f.provider} (${f.error_code})`).join(" -> ")} → {item.provider}
                    </div>
                  )}

                  {item.tool_traces && item.tool_traces.length > 0 && (
                    <div className="mt-2 flex flex-wrap gap-1.5">
                      {item.tool_traces.map((tt, tIdx) => (
                        <span
                          key={tIdx}
                          className="rounded-md border border-[#EAE5DD] bg-[#FAF8F5] px-2 py-0.5 font-mono text-[10px] text-[#57534E]"
                        >
                          {tt.tool}(
                          {Object.entries(tt.args)
                            .map(([k, v]) => `${k}=${v}`)
                            .join(", ")}
                          )
                        </span>
                      ))}
                    </div>
                  )}
                </div>

                {item.latencies && (
                  <span className="mt-1 px-1 text-[10px] text-[#57534E]">
                    {item.provider} · STT {item.latencies.stt_ms}ms · Agent {item.latencies.agent_ms}ms · TTS {item.latencies.tts_ms}ms · Total {item.latencies.total_ms}ms
                  </span>
                )}
              </div>
            ))}
            <div ref={chatEndRef} className="h-2" />
          </div>

          {/* Browser Voice Mic + Text Fallback Bar + Collapsed Samples Popover */}
          <div className="relative border-t border-[#EAE5DD] bg-white p-3.5">
            {samplesOpen && !isPstnSession && (
              <div className="mb-2.5 rounded-xl border border-[#EAE5DD] bg-[#FAF8F5] p-2.5 space-y-1.5">
                <div className="text-[10px] font-semibold uppercase tracking-wider text-[#57534E]">
                  Quick Test Lines
                </div>
                <div className="flex flex-wrap gap-1.5">
                  {SAMPLE_LINES.map((qp) => (
                    <button
                      key={qp}
                      type="button"
                      disabled={!isCallOpen || phase !== "Idle"}
                      onClick={() => handleSendText(qp)}
                      className="rounded-full border border-[#EAE5DD] bg-white px-2.5 py-1 text-[11px] font-medium text-[#111111] transition hover:border-[#EA580C] hover:text-[#C2410C] disabled:opacity-40"
                    >
                      {qp}
                    </button>
                  ))}
                </div>
              </div>
            )}

            <div className="flex items-center gap-2">
              <button
                type="button"
                disabled={!isCallOpen || (phase !== "Idle" && !isRecording)}
                onClick={isRecording ? stopRecording : startRecording}
                className={`inline-flex shrink-0 items-center gap-2 rounded-xl px-4 py-2.5 text-sm font-semibold transition ${
                  isRecording
                    ? "bg-rose-600 text-white shadow-sm hover:bg-rose-700"
                    : "bg-[#111111] text-white shadow-sm hover:bg-stone-800"
                } disabled:cursor-not-allowed disabled:opacity-40`}
              >
                {isRecording ? <MicOff className="h-4 w-4" /> : <Mic className="h-4 w-4" />}
                {isRecording ? "Stop" : "Speak"}
              </button>

              {!isPstnSession && (
                <button
                  type="button"
                  onClick={() => setSamplesOpen((v) => !v)}
                  className={`inline-flex shrink-0 items-center gap-1 rounded-xl border px-2.5 py-2.5 text-xs font-medium transition ${
                    samplesOpen
                      ? "border-[#FED7AA] bg-[#FFF4EC] text-[#C2410C]"
                      : "border-[#EAE5DD] bg-[#FAF8F5] text-[#57534E] hover:text-[#111111]"
                  }`}
                  title="Toggle quick sample messages"
                >
                  Samples
                  <ChevronDown className={`h-3.5 w-3.5 transition ${samplesOpen ? "rotate-180" : ""}`} />
                </button>
              )}

              <form
                className="flex flex-1 items-center gap-2"
                onSubmit={(e) => {
                  e.preventDefault();
                  handleSendText();
                }}
              >
                <input
                  type="text"
                  value={textInput}
                  onChange={(e) => setTextInput(e.target.value)}
                  disabled={!isCallOpen || phase !== "Idle"}
                  placeholder={
                    isCallOpen
                      ? "Type message in Telugu, Hindi / Hinglish, or English..."
                      : "Dial a phone number or start a browser call first..."
                  }
                  className="w-full rounded-xl border border-[#EAE5DD] bg-[#FAF8F5] px-3.5 py-2.5 text-sm text-[#111111] placeholder:text-stone-400 focus:border-[#EA580C] focus:bg-white focus:outline-none disabled:opacity-50"
                />
                <button
                  type="submit"
                  disabled={!isCallOpen || !textInput.trim() || phase !== "Idle"}
                  className="inline-flex items-center justify-center rounded-xl bg-[#EA580C] p-2.5 text-white transition hover:bg-[#C2410C] disabled:opacity-40"
                >
                  <Send className="h-4 w-4" />
                </button>
              </form>
            </div>
          </div>
        </div>

        {/* Right (~35%): Fresh Current Call Cart & Catalogue */}
        <div className="space-y-4 lg:col-span-4">
          <div className="vo-card p-5">
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[#EAE5DD] pb-3.5">
              <div className="flex items-center gap-2">
                <div className="flex h-7 w-7 items-center justify-center rounded-lg bg-[#FFF4EC] text-[#EA580C]">
                  <ShoppingBag className="h-3.5 w-3.5" />
                </div>
                <div>
                  <h2 className="text-sm font-semibold text-[#111111]">
                    Current Call Cart {draft?.order_id ? `#${draft.order_id}` : ""}
                  </h2>
                  {session && (
                    <span className="inline-block text-[10px] font-medium text-[#57534E]">
                      Session #{session.id.slice(0, 8)} · Fresh Cart
                    </span>
                  )}
                </div>
              </div>
              <span
                className={`rounded-full border px-2.5 py-0.5 text-[10px] font-semibold uppercase tracking-wide ${statusPillClasses(
                  draft?.status
                )}`}
              >
                {draft?.status || "draft"}
              </span>
            </div>

            {!draft || draft.items.length === 0 ? (
              <p className="py-10 text-center text-xs text-[#57534E]">
                Empty fresh cart for this call. Authoritative DB prices & quantities appear live as items are added.
              </p>
            ) : (
              <div className="mt-3.5 space-y-2.5">
                {draft.items.map((item) => (
                  <div
                    key={item.product_id}
                    className="vo-subcard flex items-center justify-between px-3.5 py-2.5 text-xs"
                  >
                    <div>
                      <div className="font-semibold text-[#111111]">{item.product_label}</div>
                      <div className="mt-0.5 text-[#57534E]">
                        {item.quantity} × {item.unit_price_inr}
                      </div>
                    </div>
                    <div className="font-bold text-[#111111]">{item.line_total_inr}</div>
                  </div>
                ))}

                <div className="flex items-center justify-between border-t border-[#EAE5DD] pt-3.5 text-sm font-bold">
                  <span className="text-[#57534E]">Total (Authoritative INR)</span>
                  <span className="text-base text-[#111111]">{draft.total_inr}</span>
                </div>

                {draft.status === "confirmed" && draft.order_id && (
                  <div className="flex flex-wrap items-center gap-2 border-t border-[#EAE5DD] pt-3.5">
                    <a
                      href={buildWhatsAppReceiptUrl({
                        phone: session?.caller_phone || dialPhone,
                        orderId: draft.order_id,
                        shopName: session?.shop_name,
                        items: draft.items,
                        totalInr: draft.total_inr,
                        confirmedAt: draft.confirmed_at,
                      })}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="inline-flex flex-1 items-center justify-center gap-1.5 rounded-xl bg-[#EA580C] px-3 py-2 text-xs font-semibold text-white shadow-sm hover:bg-[#C2410C]"
                    >
                      <MessageCircle className="h-3.5 w-3.5" />
                      Send WhatsApp Receipt
                    </a>
                    <button
                      type="button"
                      onClick={() => {
                        if (!draft.order_id) return;
                        navigator.clipboard.writeText(
                          formatOrderReceiptText({
                            orderId: draft.order_id,
                            shopName: session?.shop_name,
                            items: draft.items,
                            totalInr: draft.total_inr,
                            confirmedAt: draft.confirmed_at,
                          })
                        );
                        setCopiedReceipt(true);
                        window.setTimeout(() => setCopiedReceipt(false), 1800);
                      }}
                      className="inline-flex items-center gap-1.5 rounded-xl border border-[#EAE5DD] bg-[#FAF8F5] px-3 py-2 text-xs font-medium text-[#111111] hover:border-[#D6CFC4]"
                    >
                      {copiedReceipt ? (
                        <Check className="h-3.5 w-3.5 text-emerald-600" />
                      ) : (
                        <Copy className="h-3.5 w-3.5" />
                      )}
                      {copiedReceipt ? "Copied" : "Copy Slip"}
                    </button>
                  </div>
                )}
              </div>
            )}
          </div>

          <div className="vo-card p-4">
            <button
              type="button"
              onClick={() => setShowCatalogue((v) => !v)}
              className="flex w-full items-center justify-between text-left"
            >
              <div className="flex items-center gap-2 text-xs font-semibold text-[#111111]">
                <Package className="h-4 w-4 text-[#EA580C]" />
                Catalogue ({products.length} SKUs)
              </div>
              <span className="rounded-lg border border-[#EAE5DD] bg-[#FAF8F5] px-2.5 py-0.5 text-[11px] font-medium text-[#57534E]">
                {showCatalogue ? "Hide" : "Browse"}
              </span>
            </button>

            {showCatalogue && (
              <div className="mt-3 max-h-64 space-y-1.5 overflow-y-auto pr-1">
                {products.map((p) => (
                  <div
                    key={p.id}
                    className="vo-subcard flex items-center justify-between px-3 py-2 text-xs"
                  >
                    <div className="min-w-0 pr-2">
                      <span className="font-medium text-[#111111]">
                        {p.name} ({p.variant}, {p.unit})
                      </span>
                      <span className="ml-1.5 text-[#57534E]">
                        ₹{(p.price_paise / 100).toFixed(0)}
                      </span>
                    </div>
                    <span
                      className={`shrink-0 font-mono text-[11px] font-semibold ${
                        p.stock === 0
                          ? "text-rose-600"
                          : p.stock <= 2
                          ? "text-[#C2410C]"
                          : "text-emerald-700"
                      }`}
                    >
                      {p.stock}
                    </span>
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
