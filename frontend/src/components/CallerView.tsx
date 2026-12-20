import { useEffect, useMemo, useRef, useState } from "react";
import {
  CheckCircle2,
  ChevronDown,
  Clock,
  Eye,
  EyeOff,
  FileText,
  Mic,
  MicOff,
  Minus,
  Package,
  Phone,
  PhoneCall,
  PhoneForwarded,
  PhoneOutgoing,
  Plus,
  Search,
  Send,
  ShieldAlert,
  ShoppingBag,
  Sparkles,
  Volume2,
  VolumeX,
} from "lucide-react";
import { maskPhoneNumber } from "../utils/receipt";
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
  setCallDraftItem,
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
import { WhatsAppSlipModal } from "./WhatsAppSlipModal";

type AgentPhase =
  | "Idle"
  | "Dialing"
  | "Listening"
  | "Transcribing"
  | "Thinking"
  | "Speaking";

type CatalogueFilter = "All" | "OTC" | "Low Stock" | "Rx Restricted";

const MAX_RECORD_SECONDS = 28;

const SAMPLE_LINES = [
  "Mujhe paracetamol chahiye",
  "Dolo 650 ke 20 strip add kar do",
  "Aur 10 Electral ORS 21.8g sachet bhi daal do",
  "2 Dettol 125ml bhej do",
  "Paracetamol syrup 2 bottle bhej do",
  "5 strip Amoxicillin 500mg bhi daal do",
  "Haan confirm kar do",
  "రెండు Dolo 650 స్ట్రిప్స్ పంపండి",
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

function getInitials(name: string): string {
  return name
    .split(/\s+/)
    .filter(Boolean)
    .slice(0, 2)
    .map((w) => w[0]?.toUpperCase() || "")
    .join("");
}

function scheduleBadge(scheduleType?: string): { label: string; cls: string } {
  const st = (scheduleType || "OTC").toUpperCase();
  if (st === "SCHEDULE_H" || st === "SCHEDULE_H1") {
    return {
      label: st === "SCHEDULE_H1" ? "Sch H1 · Rx" : "Sch H · Rx",
      cls: "border-rose-200 bg-rose-50 text-rose-800",
    };
  }
  if (st === "LICENCED_SYRUP") {
    return {
      label: "Form 20B/21B",
      cls: "border-amber-200 bg-amber-50 text-amber-800",
    };
  }
  if (st === "SCHEDULE_K") {
    return {
      label: "Sch K",
      cls: "border-emerald-200 bg-emerald-50 text-emerald-800",
    };
  }
  if (st === "DEVICE" || st === "WELLNESS") {
    return {
      label: st === "DEVICE" ? "Device" : "Wellness",
      cls: "border-emerald-200 bg-emerald-50 text-emerald-800",
    };
  }
  return {
    label: "OTC",
    cls: "border-emerald-200 bg-emerald-50 text-emerald-800",
  };
}

function formatCartStatusLabel(draftStatus?: string, sessionStatus?: string): string {
  if (sessionStatus === "human_connected") return "PHARMACIST CONNECTED";
  if (sessionStatus === "handoff_requested" || draftStatus === "human_review") {
    return "PHARMACIST REVIEW";
  }
  if (draftStatus === "confirmed") return "CONFIRMED";
  if (draftStatus === "awaiting_confirmation") return "AWAITING CONFIRMATION";
  if (draftStatus === "abandoned") return "ABANDONED";
  return (draftStatus || "DRAFT").toUpperCase();
}

function statusPillClasses(draftStatus?: string, sessionStatus?: string): string {
  if (sessionStatus === "human_connected" || draftStatus === "confirmed") {
    return "border-emerald-200 bg-emerald-50 text-emerald-800";
  }
  if (
    sessionStatus === "handoff_requested" ||
    draftStatus === "human_review" ||
    draftStatus === "awaiting_confirmation"
  ) {
    return "border-amber-200 bg-amber-50 text-amber-800";
  }
  if (draftStatus === "abandoned" || sessionStatus === "failed" || sessionStatus === "no_answer") {
    return "border-rose-200 bg-rose-50 text-rose-800";
  }
  return "border-[#EAE5DD] bg-[#FAF8F5] text-[#57534E]";
}

export function CallerView({
  externalCallId,
  onActiveCallIdChange,
  inspectorMode = false,
}: {
  externalCallId?: string | null;
  onActiveCallIdChange?: (callId: string | null) => void;
  inspectorMode?: boolean;
}) {
  const [retailers, setRetailers] = useState<Retailer[]>([]);
  const [selectedRetailerId, setSelectedRetailerId] = useState<number | "unknown">(1);
  const [dialPhone, setDialPhone] = useState<string>("+919848011111");
  const [telephony, setTelephony] = useState<TelephonyStatus | null>(null);
  const [products, setProducts] = useState<Product[]>([]);
  const [showCatalogue, setShowCatalogue] = useState(true);
  const [catalogueQuery, setCatalogueQuery] = useState("");
  const [catalogueFilter, setCatalogueFilter] = useState<CatalogueFilter>("All");
  const [samplesOpen, setSamplesOpen] = useState(false);

  const [bundle, setBundle] = useState<CallBundle | null>(null);
  const [textInput, setTextInput] = useState("");
  const [phase, setPhase] = useState<AgentPhase>("Idle");
  const [activeProviderLabel, setActiveProviderLabel] = useState<string>("");
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [cartNotice, setCartNotice] = useState<string | null>(null);
  const [copilotBusyId, setCopilotBusyId] = useState<number | null>(null);
  const [flashCartKey, setFlashCartKey] = useState<number>(0);

  const [isRecording, setIsRecording] = useState(false);
  const [recordSeconds, setRecordSeconds] = useState(0);
  const [callElapsedSeconds, setCallElapsedSeconds] = useState(0);
  const [autoSpeak, setAutoSpeak] = useState(true);
  const [maskPhone, setMaskPhone] = useState(true);
  const [slipModalOpen, setSlipModalOpen] = useState(false);

  const [callbackTime, setCallbackTime] = useState("Within 30 minutes");
  const [callbackReason, setCallbackReason] = useState("Pharmacist follow-up");
  const [callbackSavedMsg, setCallbackSavedMsg] = useState<string | null>(null);

  const mediaRecorderRef = useRef<MediaRecorder | null>(null);
  const chunksRef = useRef<BlobPart[]>([]);
  const recordTimerRef = useRef<number | null>(null);
  const audioRef = useRef<HTMLAudioElement | null>(null);
  const chatEndRef = useRef<HTMLDivElement | null>(null);
  const prevTotalRef = useRef<number | null>(null);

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

  const callId = bundle?.session.id ?? null;
  const session = bundle?.session;
  const draft = bundle?.draft;
  const isPstnSession = session?.direction === "outbound" || session?.direction === "inbound";
  const isCallOpen = Boolean(session && !["completed", "ended", "failed"].includes(session.status));
  const isUnanswered = session?.status === "no_answer" || session?.status === "unanswered";

  useEffect(() => {
    if (!callId) return;
    onActiveCallIdChange?.(callId);

    const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
    const ws = new WebSocket(`${proto}//${window.location.host}/ws/calls/${callId}`);
    ws.onmessage = (evt) => {
      try {
        const msg = JSON.parse(evt.data);
        if (msg.type === "session_update" && msg.data) {
          setBundle(msg.data);
          fetchProducts().then(setProducts).catch(() => {});
        }
      } catch {
        // Ignore malformed WS events
      }
    };
    const pollId = window.setInterval(() => {
      fetchCall(callId)
        .then((fresh) => {
          setBundle(fresh);
          if (fresh.session.active_llm_provider) {
            setActiveProviderLabel(fresh.session.active_llm_provider);
          }
        })
        .catch(() => {});
    }, 2500);

    return () => {
      ws.close();
      window.clearInterval(pollId);
    };
  }, [callId]);

  useEffect(() => {
    chatEndRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [bundle?.session.transcript?.length, phase]);

  useEffect(() => {
    if (!isCallOpen || !session?.started_at) {
      setCallElapsedSeconds(0);
      return;
    }
    const updateTimer = () => {
      const startMs = new Date(session.started_at || Date.now()).getTime();
      setCallElapsedSeconds(Math.max(0, Math.floor((Date.now() - startMs) / 1000)));
    };
    updateTimer();
    const id = window.setInterval(updateTimer, 1000);
    return () => window.clearInterval(id);
  }, [isCallOpen, session?.id, session?.started_at]);

  useEffect(() => {
    const curTotal = draft?.total_paise ?? null;
    if (curTotal !== null && prevTotalRef.current !== null && curTotal !== prevTotalRef.current) {
      setFlashCartKey((k) => k + 1);
    }
    prevTotalRef.current = curTotal;
  }, [draft?.total_paise, draft?.items?.length]);

  const transcript: TranscriptEntry[] = bundle?.session.transcript || [];

  const activeChemist = useMemo(() => {
    if (selectedRetailerId === "unknown") return null;
    return retailers.find((r) => r.id === selectedRetailerId) || null;
  }, [retailers, selectedRetailerId]);

  const draftQtyByProduct = useMemo(() => {
    const map = new Map<number, number>();
    for (const item of draft?.items || []) {
      map.set(item.product_id, item.quantity);
    }
    return map;
  }, [draft?.items]);

  const filteredProducts = useMemo(() => {
    const q = catalogueQuery.trim().toLowerCase();
    return products.filter((p) => {
      const sched = (p.schedule_type || "OTC").toUpperCase();
      if (catalogueFilter === "OTC" && !["OTC", "SCHEDULE_K", "WELLNESS", "DEVICE"].includes(sched)) {
        return false;
      }
      if (catalogueFilter === "Low Stock" && p.stock > 8) {
        return false;
      }
      if (
        catalogueFilter === "Rx Restricted" &&
        !["LICENCED_SYRUP", "SCHEDULE_H", "SCHEDULE_H1"].includes(sched)
      ) {
        return false;
      }
      if (!q) return true;
      const hay = `${p.name} ${p.brand} ${p.variant} ${p.category} ${p.unit} ${(p.aliases || []).join(" ")}`.toLowerCase();
      return hay.includes(q);
    });
  }, [products, catalogueFilter, catalogueQuery]);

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
    setCartNotice(null);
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
    setCartNotice(null);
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

  async function handleSendText(customText?: string) {
    const text = (customText ?? textInput).trim();
    if (!text || !callId || phase !== "Idle") return;
    if (!customText) setTextInput("");
    setErrorMsg(null);
    setCartNotice(null);
    setSamplesOpen(false);
    setPhase("Thinking");
    try {
      const res = await sendTextTurn(callId, text);
      applyTurnResponse(res);
    } catch (err) {
      setPhase("Idle");
      setErrorMsg(err instanceof Error ? err.message : "Turn failed");
    }
  }

  async function handleCoPilotQty(productId: number, nextQty: number) {
    if (!callId || copilotBusyId !== null) return;
    setCartNotice(null);
    setCopilotBusyId(productId);
    try {
      const res = await setCallDraftItem(callId, productId, Math.max(0, nextQty), true);
      setBundle(res.bundle);
      fetchProducts().then(setProducts).catch(() => {});
    } catch (err) {
      setCartNotice(err instanceof Error ? err.message : "Could not update cart item");
      window.setTimeout(() => setCartNotice(null), 5000);
    } finally {
      setCopilotBusyId(null);
    }
  }

  async function startRecording() {
    if (!callId || isRecording) return;
    setErrorMsg(null);
    setCartNotice(null);
    try {
      if (audioRef.current) audioRef.current.pause();
      if ("speechSynthesis" in window) window.speechSynthesis.cancel();
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      const mimeType = getSupportedMimeType();
      const recorder = mimeType
        ? new MediaRecorder(stream, { mimeType })
        : new MediaRecorder(stream);
      chunksRef.current = [];
      recorder.ondataavailable = (ev) => {
        if (ev.data.size > 0) chunksRef.current.push(ev.data);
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
        const blob = new Blob(chunksRef.current, { type: actualType });
        if (blob.size < 400) {
          setErrorMsg("Recording too short — hold Speak for at least 1 second.");
          setPhase("Idle");
          return;
        }
        const ext = actualType.includes("mp4") ? "m4a" : actualType.includes("ogg") ? "ogg" : "webm";
        setPhase("Transcribing");
        try {
          const res = await sendAudioTurn(callId, blob, `voice-turn.${ext}`);
          applyTurnResponse(res);
        } catch (err) {
          setPhase("Idle");
          setErrorMsg(err instanceof Error ? err.message : "Voice upload failed");
        }
      };

      mediaRecorderRef.current = recorder;
      recorder.start(250);
      setIsRecording(true);
      setRecordSeconds(0);
      setPhase("Listening");
      recordTimerRef.current = window.setInterval(() => {
        setRecordSeconds((prev) => {
          if (prev + 1 >= MAX_RECORD_SECONDS) {
            recorder.stop();
            return MAX_RECORD_SECONDS;
          }
          return prev + 1;
        });
      }, 1000);
    } catch {
      setErrorMsg("Microphone access denied or unavailable. Use text input below to continue.");
      setPhase("Idle");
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
      setCallbackSavedMsg("Callback request saved! Our pharmacist desk will call back.");
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Failed to save callback request");
    }
  }

  const licStatus = session?.drug_license_status || activeChemist?.drug_license_status || "";
  const licNo = session?.drug_license_no || activeChemist?.drug_license_no || "";
  const timerMins = String(Math.floor(callElapsedSeconds / 60)).padStart(2, "0");
  const timerSecs = String(callElapsedSeconds % 60).padStart(2, "0");

  return (
    <div className="space-y-4">
      {/* Slim Live Chemist Dialer Card */}
      <div className="vo-card p-4 space-y-3.5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2.5">
            <div className="flex h-8 w-8 items-center justify-center rounded-xl bg-[#FFF4EC] text-[#EA580C] ring-1 ring-[#FED7AA]">
              <Phone className="h-4 w-4" />
            </div>
            <div>
              <h2 className="text-sm font-semibold text-[#111111]">Live Chemist Desk</h2>
              <p className="text-[11px] text-[#57534E]">
                Place Exotel PSTN calls or speak via browser mic for B2B stock replenishment
              </p>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            {inspectorMode && (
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
            )}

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

            {inspectorMode && (activeProviderLabel || session?.active_llm_provider) && (
              <span className="rounded-full border border-[#EAE5DD] bg-[#FAF8F5] px-2.5 py-1 font-mono text-[11px] font-medium text-[#57534E]">
                {activeProviderLabel || session?.active_llm_provider}
              </span>
            )}
          </div>
        </div>

        {/* Dialer & Chemist Action Row */}
        <div className="grid gap-3 border-t border-[#EAE5DD] pt-3.5 md:grid-cols-12">
          <div className="md:col-span-5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <label className="block text-[11px] font-medium text-[#57534E]">
                Chemist Profile (Form 20B / 21B)
              </label>
              {activeChemist && (
                <span
                  className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[10px] font-semibold ${
                    activeChemist.drug_license_status === "VERIFIED"
                      ? "border-emerald-200 bg-emerald-50 text-emerald-800"
                      : activeChemist.drug_license_status === "EXPIRED"
                      ? "border-rose-200 bg-rose-50 text-rose-800"
                      : "border-amber-200 bg-amber-50 text-amber-800"
                  }`}
                >
                  {activeChemist.drug_license_status === "VERIFIED"
                    ? "License Verified"
                    : activeChemist.drug_license_status === "EXPIRED"
                    ? "License Expired"
                    : "License Pending"}
                  {activeChemist.drug_license_no ? ` · ${activeChemist.drug_license_no}` : ""}
                </span>
              )}
            </div>
            <div className="mt-1 flex items-center gap-2">
              {activeChemist && (
                <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-xl border border-[#FED7AA] bg-[#FFF4EC] text-[11px] font-bold text-[#C2410C]">
                  {getInitials(activeChemist.shop_name)}
                </span>
              )}
              <select
                value={selectedRetailerId}
                onChange={(e) => handleRetailerChange(e.target.value)}
                className="w-full rounded-xl border border-[#EAE5DD] bg-[#FAF8F5] px-3 py-2 text-xs font-medium text-[#111111] focus:border-[#EA580C] focus:bg-white focus:outline-none"
              >
                {retailers.map((r) => (
                  <option key={r.id} value={r.id}>
                    {r.shop_name}
                    {r.contact_name ? ` — ${r.contact_name}` : ""} ({r.preferred_lang}) ·{" "}
                    {maskPhone ? maskPhoneNumber(r.phone) : r.phone}
                  </option>
                ))}
                <option value="unknown">Walk-In / Unregistered Pharmacy</option>
              </select>
            </div>
          </div>

          <div className="md:col-span-4">
            <div className="flex items-center justify-between">
              <label className="block text-[11px] font-medium text-[#57534E]">
                Chemist Phone Number
              </label>
              <button
                type="button"
                onClick={() => setMaskPhone((v) => !v)}
                className="inline-flex items-center gap-1 text-[10px] font-medium text-[#57534E] hover:text-[#111111]"
                title="Mask or reveal private digits"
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
                className="w-full rounded-xl border border-[#EAE5DD] bg-[#FAF8F5] px-3 py-2 text-xs tabular-nums text-[#111111] placeholder:text-stone-400 focus:border-[#EA580C] focus:bg-white focus:outline-none"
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

          <div className="flex items-end gap-2 md:col-span-3">
            <button
              type="button"
              onClick={handleStartBrowserCall}
              className="inline-flex flex-1 items-center justify-center gap-1.5 rounded-xl border border-[#111111] bg-white px-3 py-2 text-xs font-semibold text-[#111111] transition hover:bg-[#FAF8F5]"
            >
              <PhoneCall className="h-3.5 w-3.5" />
              {bundle ? "New Call" : "Start Browser Call"}
            </button>
            {isCallOpen && (
              <button
                type="button"
                onClick={handleEndCall}
                className="rounded-xl border border-rose-200 bg-rose-50 px-3 py-2 text-xs font-semibold text-rose-700 transition hover:bg-rose-100"
              >
                End Call
              </button>
            )}
          </div>
        </div>

        {/* Active Call Status Strip (Waveform + Timer) */}
        {isCallOpen && (
          <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-[#EAE5DD] bg-[#FAF8F5] px-3.5 py-2 text-xs">
            <div className="flex items-center gap-3">
              <div className="flex h-4 items-end gap-0.5" aria-hidden="true">
                {[0, 1, 2, 3, 4].map((bar) => (
                  <span
                    key={bar}
                    style={{ animationDelay: `${bar * 110}ms` }}
                    className={`w-1 rounded-full ${
                      phase === "Listening" || phase === "Speaking"
                        ? "vo-wave-bar h-4 bg-[#EA580C]"
                        : "h-1.5 bg-stone-400"
                    }`}
                  />
                ))}
              </div>
              <span className="font-semibold text-[#111111]">
                {session?.shop_name || "Active Pharmacy Call"}
              </span>
              {licStatus && (
                <span
                  className={`rounded-full border px-2 py-0.5 text-[10px] font-semibold ${
                    licStatus === "VERIFIED"
                      ? "border-emerald-200 bg-emerald-50 text-emerald-800"
                      : "border-rose-200 bg-rose-50 text-rose-800"
                  }`}
                >
                  DL {licStatus === "VERIFIED" ? "Verified" : licStatus}
                  {licNo ? ` · ${licNo}` : ""}
                </span>
              )}
            </div>
            <div className="flex items-center gap-3">
              <span className="font-mono text-xs font-semibold tabular-nums text-[#111111]">
                {timerMins}:{timerSecs}
              </span>
              <button
                type="button"
                disabled={phase !== "Idle"}
                onClick={() => handleSendText("Please transfer me to the pharmacist now.")}
                className="rounded-lg border border-[#FED7AA] bg-[#FFF4EC] px-2.5 py-1 text-[11px] font-semibold text-[#C2410C] hover:bg-amber-100 disabled:opacity-40"
              >
                Transfer to Pharmacist
              </button>
            </div>
          </div>
        )}
      </div>

      {errorMsg && (
        <div className="rounded-xl border border-rose-200 bg-rose-50 px-4 py-2.5 text-xs font-medium text-rose-800">
          {errorMsg}
        </div>
      )}

      {/* Handoff Banners */}
      {session?.status === "handoff_requested" && (
        <div className="rounded-xl border border-amber-200 bg-amber-50 p-4">
          <div className="flex items-center gap-2 text-sm font-semibold text-amber-900">
            <PhoneForwarded className="h-4 w-4 text-[#EA580C] animate-pulse" />
            Waiting for Pharmacist Verification
          </div>
          <p className="mt-1 text-xs text-amber-800">
            Reason: <span className="font-semibold text-[#111111]">{session.handoff_reason || "Escalated"}</span> — Structured compliance brief queued in Pharmacist & Ops
            {telephony?.handoff_mode === "bridge" && telephony?.shopkeeper_configured
              ? ` (${telephony.shopkeeper_masked})`
              : ""}.
          </p>
        </div>
      )}

      {session?.status === "human_connected" && (
        <div className="rounded-xl border border-emerald-200 bg-emerald-50 p-4">
          <div className="flex items-center gap-2 text-sm font-semibold text-emerald-800">
            <CheckCircle2 className="h-4 w-4" />
            Connected to Pharmacist
          </div>
          <p className="mt-1 text-xs text-emerald-700">
            The pharmacist is connected with the full draft & license verification brief.
          </p>
        </div>
      )}

      {isUnanswered && (
        <div className="rounded-xl border border-rose-200 bg-rose-50 p-4 space-y-3">
          <div className="flex items-center gap-2 text-sm font-semibold text-rose-800">
            <Clock className="h-4 w-4" />
            Pharmacist Unanswered — Schedule a Callback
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
                placeholder="Medicine / Rx verification note"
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

      {/* Main Two-Column Grid (~65% Transcript / ~35% Draft & Smart Catalogue) */}
      <div className="grid gap-4 lg:grid-cols-12">
        <div className="vo-card flex flex-col overflow-hidden lg:col-span-7">
          <div className="flex items-center justify-between border-b border-[#EAE5DD] bg-[#FAF8F5] px-4 py-3">
            <div>
              <h2 className="text-sm font-semibold text-[#111111]">Live Call Transcript</h2>
              <p className="text-[11px] text-[#57534E]">
                {session
                  ? `Session ${session.id.slice(0, 8)} · ${session.direction?.toUpperCase() || "WEB"} · ${
                      session.shop_name ||
                      (maskPhone ? maskPhoneNumber(session.caller_phone) : session.caller_phone) ||
                      "Chemist"
                    } · Status: ${session.status}`
                  : "Select a chemist & dial or start a browser call"}
              </p>
            </div>
            {isRecording && (
              <span className="rounded-full border border-rose-200 bg-rose-50 px-2.5 py-1 font-mono text-xs font-semibold tabular-nums text-rose-700">
                REC 00:{String(recordSeconds).padStart(2, "0")} / 00:{MAX_RECORD_SECONDS}
              </span>
            )}
          </div>

          <div className="min-h-0 flex-1 h-[470px] max-h-[470px] space-y-3 overflow-y-auto bg-[#FAF8F5]/60 p-4 pb-6">
            {transcript.length === 0 && (
              <div className="flex h-full flex-col items-center justify-center text-center">
                <div className="mb-3 flex h-12 w-12 items-center justify-center rounded-2xl border border-[#FED7AA] bg-[#FFF4EC]">
                  <Sparkles className="h-6 w-6 text-[#EA580C]" />
                </div>
                <p className="text-sm font-semibold text-[#111111]">
                  {session?.status === "ringing"
                    ? `Ringing ${maskPhone ? maskPhoneNumber(session.caller_phone) : session.caller_phone}... speech appears once answered.`
                    : "Click Call Phone for Exotel PSTN, or Start Browser Call."}
                </p>
                <p className="mt-1 max-w-md text-xs text-[#57534E]">
                  Takes OTC, Schedule K, and Form 20B/21B restock orders in Hinglish, Tenglish, and Indian English. Routes Schedule H/H1 Rx items directly to the Pharmacist Queue.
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

                  {inspectorMode && item.fallback_events && item.fallback_events.length > 0 && (
                    <div className="mt-2 rounded-lg border border-[#FED7AA] bg-[#FFF4EC] px-2.5 py-1 text-[11px] font-medium text-[#C2410C]">
                      Failover: {item.fallback_events.map((f) => `${f.provider} (${f.error_code})`).join(" -> ")} → {item.provider}
                    </div>
                  )}

                  {inspectorMode && item.tool_traces && item.tool_traces.length > 0 && (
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

                {inspectorMode && item.latencies && (
                  <span className="mt-1 px-1 text-[10px] tabular-nums text-[#57534E]">
                    {item.provider} · STT {item.latencies.stt_ms}ms · Agent {item.latencies.agent_ms}ms · TTS {item.latencies.tts_ms}ms · Total {item.latencies.total_ms}ms
                  </span>
                )}
              </div>
            ))}

            {(phase === "Thinking" || phase === "Transcribing") && (
              <div className="flex items-start">
                <div className="inline-flex items-center gap-2 rounded-2xl border border-[#EAE5DD] bg-white px-4 py-2.5 text-xs font-medium text-[#57534E] shadow-[0_1px_2px_rgba(17,17,17,0.04)]">
                  <span className="flex gap-1" aria-hidden="true">
                    <span className="h-1.5 w-1.5 rounded-full bg-[#EA580C] animate-pulse" />
                    <span className="h-1.5 w-1.5 rounded-full bg-[#EA580C] animate-pulse [animation-delay:150ms]" />
                    <span className="h-1.5 w-1.5 rounded-full bg-[#EA580C] animate-pulse [animation-delay:300ms]" />
                  </span>
                  {phase === "Transcribing" ? "Listening & transcribing..." : "Checking stock & license..."}
                </div>
              </div>
            )}

            <div ref={chatEndRef} className="h-2" />
          </div>

          {/* Browser Voice Mic + Text Fallback + Sample Lines Popover */}
          <div className="relative border-t border-[#EAE5DD] bg-white p-3.5">
            {samplesOpen && !isPstnSession && (
              <div className="mb-2.5 rounded-xl border border-[#EAE5DD] bg-[#FAF8F5] p-2.5 space-y-1.5">
                <div className="text-[10px] font-semibold uppercase tracking-wider text-[#57534E]">
                  Pharma Demo Sample Lines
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
                  title="Toggle quick pharma test lines"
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
                      ? "Ask in Hinglish, Tenglish, or English (e.g. Dolo 650 20 strips)..."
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

        {/* Right (~42%): Co-Pilot Draft Card & Smart Searchable Catalogue */}
        <div className="space-y-4 lg:col-span-5">
          <div className="vo-card p-5">
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[#EAE5DD] pb-3.5">
              <div className="flex items-center gap-2">
                <div className="flex h-7 w-7 items-center justify-center rounded-lg bg-[#FFF4EC] text-[#EA580C]">
                  <ShoppingBag className="h-3.5 w-3.5" />
                </div>
                <div>
                  <h2 className="text-sm font-semibold text-[#111111]">
                    Order Draft {draft?.order_id ? `#${draft.order_id}` : ""}
                  </h2>
                  {session && (
                    <span className="inline-block text-[10px] font-medium text-[#57534E]">
                      Session #{session.id.slice(0, 8)} · Isolated Call Cart
                    </span>
                  )}
                </div>
              </div>
              <span
                className={`rounded-full border px-2.5 py-0.5 text-[10px] font-semibold uppercase tracking-wide ${statusPillClasses(
                  draft?.status,
                  session?.status
                )}`}
              >
                {formatCartStatusLabel(draft?.status, session?.status)}
              </span>
            </div>

            {cartNotice && (
              <div className="mt-3 flex items-start gap-2 rounded-xl border border-amber-200 bg-amber-50 px-3 py-2 text-[11px] font-medium text-amber-900">
                <ShieldAlert className="mt-0.5 h-3.5 w-3.5 shrink-0 text-[#EA580C]" />
                <span>{cartNotice}</span>
              </div>
            )}

            {!draft || draft.items.length === 0 ? (
              <p className="py-8 text-center text-xs text-[#57534E]">
                Fresh order draft. Mention medicines by voice or click <strong className="text-[#111111]">+ Add</strong> from the catalogue below.
              </p>
            ) : (
              <div className="mt-3.5 space-y-2.5">
                {draft.items.map((item) => {
                  const badge = scheduleBadge(item.schedule_type);
                  const canEdit = isCallOpen && draft.status !== "confirmed";
                  return (
                    <div
                      key={`${item.product_id}-${flashCartKey}`}
                      className="vo-subcard vo-flash flex items-center justify-between gap-2 px-3 py-2.5 text-xs"
                    >
                      <div className="min-w-0 flex-1">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span className="truncate font-semibold text-[#111111]">
                            {item.product_label}
                          </span>
                          <span className={`rounded-full border px-1.5 py-0.2 text-[9px] font-semibold ${badge.cls}`}>
                            {badge.label}
                          </span>
                        </div>
                        <div className="mt-0.5 flex flex-wrap items-center gap-2 text-[11px] tabular-nums text-[#57534E]">
                          <span>
                            {item.quantity} {item.count_unit || "unit"} × {item.unit_price_inr}
                          </span>
                          {item.batch_no && (
                            <span className="font-mono text-[10px]">
                              B#{item.batch_no} · Exp {item.expiry_ym || "—"}
                            </span>
                          )}
                        </div>
                      </div>

                      <div className="flex items-center gap-2 shrink-0">
                        {canEdit && (
                          <div className="inline-flex items-center rounded-lg border border-[#EAE5DD] bg-white">
                            <button
                              type="button"
                              disabled={copilotBusyId === item.product_id}
                              onClick={() => handleCoPilotQty(item.product_id, item.quantity - 1)}
                              className="p-1 text-[#57534E] hover:text-[#111111] disabled:opacity-40"
                              aria-label="Decrease quantity"
                            >
                              <Minus className="h-3 w-3" />
                            </button>
                            <span className="px-1.5 font-mono text-[11px] font-semibold tabular-nums">
                              {item.quantity}
                            </span>
                            <button
                              type="button"
                              disabled={copilotBusyId === item.product_id}
                              onClick={() => handleCoPilotQty(item.product_id, item.quantity + 1)}
                              className="p-1 text-[#57534E] hover:text-[#111111] disabled:opacity-40"
                              aria-label="Increase quantity"
                            >
                              <Plus className="h-3 w-3" />
                            </button>
                          </div>
                        )}
                        <div className="w-14 text-right font-bold tabular-nums text-[#111111]">
                          {item.line_total_inr}
                        </div>
                      </div>
                    </div>
                  );
                })}

                <div
                  key={`total-${flashCartKey}`}
                  className="flex items-center justify-between border-t border-[#EAE5DD] pt-3.5 text-sm font-bold"
                >
                  <span className="text-xs font-semibold text-[#57534E]">
                    PTR Total (incl. 5% GST)
                  </span>
                  <span className="text-base tabular-nums text-[#111111]">
                    {draft.total_inr}
                  </span>
                </div>

                {draft.status === "confirmed" && draft.order_id && (
                  <div className="border-t border-[#EAE5DD] pt-3.5">
                    <button
                      type="button"
                      onClick={() => setSlipModalOpen(true)}
                      className="inline-flex w-full items-center justify-center gap-1.5 rounded-xl bg-[#EA580C] px-3 py-2 text-xs font-semibold text-white shadow-sm hover:bg-[#C2410C]"
                    >
                      <FileText className="h-3.5 w-3.5" />
                      Preview WhatsApp Order Slip
                    </button>
                  </div>
                )}
              </div>
            )}
          </div>

          {/* Searchable Smart Pharma Catalogue */}
          <div className="vo-card p-4 space-y-3">
            <button
              type="button"
              onClick={() => setShowCatalogue((v) => !v)}
              className="flex w-full items-center justify-between text-left"
            >
              <div className="flex items-center gap-2 text-xs font-semibold text-[#111111]">
                <Package className="h-4 w-4 text-[#EA580C]" />
                Pharma Catalogue ({products.length} SKUs)
              </div>
              <span className="rounded-lg border border-[#EAE5DD] bg-[#FAF8F5] px-2.5 py-0.5 text-[11px] font-medium text-[#57534E]">
                {showCatalogue ? "Hide" : "Browse"}
              </span>
            </button>

            {showCatalogue && (
              <div className="space-y-2.5">
                <div className="relative">
                  <Search className="pointer-events-none absolute left-2.5 top-2.5 h-3.5 w-3.5 text-[#57534E]" />
                  <input
                    type="text"
                    value={catalogueQuery}
                    onChange={(e) => setCatalogueQuery(e.target.value)}
                    placeholder="Search Dolo, Electral, Dettol, Schedule H..."
                    className="w-full rounded-xl border border-[#EAE5DD] bg-[#FAF8F5] py-1.5 pl-8 pr-3 text-xs text-[#111111] placeholder:text-stone-400 focus:border-[#EA580C] focus:bg-white focus:outline-none"
                  />
                </div>

                <div className="flex flex-wrap gap-1.5">
                  {(["All", "OTC", "Low Stock", "Rx Restricted"] as CatalogueFilter[]).map((f) => (
                    <button
                      key={f}
                      type="button"
                      onClick={() => setCatalogueFilter(f)}
                      className={`rounded-full border px-2.5 py-0.5 text-[10px] font-semibold transition ${
                        catalogueFilter === f
                          ? "border-[#EA580C] bg-[#FFF4EC] text-[#C2410C]"
                          : "border-[#EAE5DD] bg-white text-[#57534E] hover:text-[#111111]"
                      }`}
                    >
                      {f}
                    </button>
                  ))}
                </div>

                <div className="max-h-72 space-y-1.5 overflow-y-auto pr-1">
                  {filteredProducts.map((p) => {
                    const badge = scheduleBadge(p.schedule_type);
                    const restricted = p.orderable_by_ai === false || p.schedule_type === "SCHEDULE_H" || p.schedule_type === "SCHEDULE_H1";
                    const curQty = draftQtyByProduct.get(p.id) || 0;
                    const canQuickAdd = Boolean(
                      isCallOpen &&
                        draft?.status !== "confirmed" &&
                        !restricted &&
                        p.stock > 0 &&
                        copilotBusyId !== p.id
                    );

                    return (
                      <div
                        key={p.id}
                        className="vo-subcard flex items-center justify-between gap-2 px-3 py-2 text-xs"
                      >
                        <div className="min-w-0 flex-1">
                          <div className="flex flex-wrap items-center gap-1.5">
                            <span className="truncate font-semibold text-[#111111]">
                              {p.name}
                            </span>
                            <span className={`rounded-full border px-1.5 py-0.2 text-[9px] font-semibold ${badge.cls}`}>
                              {badge.label}
                            </span>
                          </div>
                          <div className="mt-0.5 flex flex-wrap items-center gap-2 text-[11px] tabular-nums text-[#57534E]">
                            <span>{p.unit}</span>
                            {restricted ? (
                              <span className="font-medium text-rose-700">Rx Pharmacist Only</span>
                            ) : (
                              <span className="font-semibold text-[#111111]">
                                PTR ₹{(p.price_paise / 100).toFixed(0)}
                              </span>
                            )}
                            {p.units_per_box && p.units_per_box > 1 && (
                              <span>{p.units_per_box}/box</span>
                            )}
                          </div>
                        </div>

                        <div className="flex items-center gap-2 shrink-0">
                          <span
                            className={`rounded-full border px-2 py-0.5 font-mono text-[10px] font-semibold tabular-nums ${
                              p.stock === 0
                                ? "border-rose-200 bg-rose-50 text-rose-700"
                                : p.stock <= 8
                                ? "border-amber-200 bg-amber-50 text-amber-800"
                                : "border-emerald-200 bg-emerald-50 text-emerald-700"
                            }`}
                          >
                            {p.stock === 0 ? "Out" : `${p.stock}`}
                          </span>
                          <button
                            type="button"
                            disabled={!canQuickAdd}
                            onClick={() => handleCoPilotQty(p.id, curQty + 1)}
                            title={
                              restricted
                                ? "Schedule H/H1 — Pharmacist queue only"
                                : p.stock <= 0
                                ? "Out of stock"
                                : !isCallOpen
                                ? "Start a call first"
                                : "Add 1 to draft"
                            }
                            className="inline-flex items-center gap-0.5 rounded-lg border border-[#EAE5DD] bg-white px-2 py-1 text-[10px] font-semibold text-[#111111] transition hover:border-[#EA580C] hover:text-[#C2410C] disabled:cursor-not-allowed disabled:opacity-40"
                          >
                            <Plus className="h-3 w-3" />
                            {curQty > 0 ? curQty : "Add"}
                          </button>
                        </div>
                      </div>
                    );
                  })}
                  {filteredProducts.length === 0 && (
                    <p className="py-6 text-center text-xs text-[#57534E]">
                      No medicines match that filter.
                    </p>
                  )}
                </div>
              </div>
            )}
          </div>
        </div>
      </div>

      {draft?.order_id && (
        <WhatsAppSlipModal
          open={slipModalOpen}
          onClose={() => setSlipModalOpen(false)}
          orderId={draft.order_id}
          shopName={session?.shop_name}
          drugLicenseNo={licNo}
          phone={session?.caller_phone || dialPhone}
          items={draft.items}
          totalInr={draft.total_inr}
          confirmedAt={draft.confirmed_at}
        />
      )}
    </div>
  );
}
