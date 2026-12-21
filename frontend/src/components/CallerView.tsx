import { useEffect, useMemo, useRef, useState } from "react";
import {
  AudioLines,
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
  formatDrugLicenseStatus,
  formatHandoffReason,
  formatSessionStatus,
} from "../utils/formatters";
import {
  createCall,
  endCall,
  fetchCall,
  fetchProducts,
  fetchRetailers,
  fetchTelephonyStatus,
  placeOutboundCall,
  previewAgentVoice,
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
const SILENCE_HANG_MS = 750;
const LONG_SILENCE_HANG_MS = 1000;
const LONG_UTTERANCE_THRESHOLD_MS = 3000;
const MIN_SPEECH_MS = 400;
const BARGE_IN_HOLD_MS = 300;
const FILLER_DELAY_MS = 600;

const FILLER_PHRASES: Record<string, string> = {
  "te-IN": "సరే అండి...",
  "hi-IN": "एक मिनट...",
  "en-IN": "One sec...",
};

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
  onActiveCallStatusChange,
  inspectorMode = false,
}: {
  externalCallId?: string | null;
  onActiveCallIdChange?: (callId: string | null) => void;
  onActiveCallStatusChange?: (status: string | null) => void;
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
  const [ambienceEnabled, setAmbienceEnabled] = useState<boolean>(() => {
    if (typeof window === "undefined") return true;
    return window.localStorage.getItem("vo_ambience_enabled") !== "false";
  });
  const [ambienceVolumePct, setAmbienceVolumePct] = useState<number>(() => {
    if (typeof window === "undefined") return 9;
    const raw = Number(window.localStorage.getItem("vo_ambience_volume_pct"));
    return Number.isFinite(raw) ? Math.max(0, Math.min(15, Math.round(raw))) : 9;
  });
  const [handsFree, setHandsFree] = useState(true);
  const [liveMicActive, setLiveMicActive] = useState(false);
  const [maskPhone, setMaskPhone] = useState(true);
  const [slipModalOpen, setSlipModalOpen] = useState(false);

  const [callbackTime, setCallbackTime] = useState("Within 30 minutes");
  const [callbackReason, setCallbackReason] = useState("Pharmacist follow-up");
  const [callbackSavedMsg, setCallbackSavedMsg] = useState<string | null>(null);

  const mediaRecorderRef = useRef<MediaRecorder | null>(null);
  const manualStreamRef = useRef<MediaStream | null>(null);
  const liveStreamRef = useRef<MediaStream | null>(null);
  const audioCtxRef = useRef<AudioContext | null>(null);
  const micSourceRef = useRef<MediaStreamAudioSourceNode | null>(null);
  const analyserRef = useRef<AnalyserNode | null>(null);
  const vadIntervalRef = useRef<number | null>(null);
  const startingMicRef = useRef(false);

  // Shared phone-line warmth bus & speaker-only comfort ambience refs
  const phoneBusInputRef = useRef<AudioNode | null>(null);
  const ambienceBufferRef = useRef<AudioBuffer | null>(null);
  const ambienceFetchPromiseRef = useRef<Promise<AudioBuffer | null> | null>(null);
  const ambienceSourceRef = useRef<AudioBufferSourceNode | null>(null);
  const ambienceGainRef = useRef<GainNode | null>(null);
  const ambienceStartingRef = useRef<boolean>(false);
  const ttsSourceRef = useRef<AudioBufferSourceNode | null>(null);

  // Filler audio pre-cache & 600ms delay handle
  const fillerCacheRef = useRef<Record<string, string>>({});
  const fillerInFlightRef = useRef<Record<string, boolean>>({});
  const fillerTimerRef = useRef<number | null>(null);
  const fillerSourceRef = useRef<AudioBufferSourceNode | null>(null);
  const fillerAudioRef = useRef<HTMLAudioElement | null>(null);
  const fillerUsedSpeechRef = useRef<boolean>(false);
  const lastLangRef = useRef<string>("hi-IN");

  const chunksRef = useRef<BlobPart[]>([]);
  const recordTimerRef = useRef<number | null>(null);
  const recordingModeRef = useRef<"hands_free" | "manual">("manual");
  const recordingStartedAtRef = useRef<number>(0);
  const lastVoicedAtRef = useRef<number>(0);
  const voicedMsTotalRef = useRef<number>(0);
  const discardRecordingRef = useRef<boolean>(false);
  const noiseFloorRef = useRef<number>(0.012);
  const bargeInAccMsRef = useRef<number>(0);

  const turnEpochRef = useRef<number>(0);
  const inFlightAbortRef = useRef<AbortController | null>(null);

  const phaseRef = useRef<AgentPhase>("Idle");
  const callIdRef = useRef<string | null>(null);
  const isCallOpenRef = useRef<boolean>(false);
  const isPstnSessionRef = useRef<boolean>(false);
  const handsFreeRef = useRef<boolean>(true);
  const autoSpeakRef = useRef<boolean>(true);
  const ambienceEnabledRef = useRef<boolean>(true);
  const ambienceVolumePctRef = useRef<number>(9);

  const audioRef = useRef<HTMLAudioElement | null>(null);
  const chatEndRef = useRef<HTMLDivElement | null>(null);
  const prevTotalRef = useRef<number | null>(null);

  function setPhaseSync(next: AgentPhase) {
    phaseRef.current = next;
    setPhase(next);
    duckAmbience(next === "Speaking");
  }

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
  const isReviewLocked =
    session?.status === "handoff_requested" ||
    session?.status === "human_connected" ||
    draft?.status === "human_review";
  const isOrderLocked = isReviewLocked || draft?.status === "confirmed";
  const isUnanswered = session?.status === "no_answer" || session?.status === "unanswered";

  useEffect(() => {
    onActiveCallStatusChange?.(session?.status ?? null);
  }, [session?.status, onActiveCallStatusChange]);

  callIdRef.current = callId;
  isCallOpenRef.current = isCallOpen;
  isPstnSessionRef.current = isPstnSession;
  handsFreeRef.current = handsFree;
  autoSpeakRef.current = autoSpeak;
  ambienceEnabledRef.current = ambienceEnabled;
  ambienceVolumePctRef.current = ambienceVolumePct;
  if (session?.language && (session.language === "te-IN" || session.language === "hi-IN" || session.language === "en-IN")) {
    lastLangRef.current = session.language;
  }

  useEffect(() => {
    if (!isCallOpen && (liveMicActive || ambienceGainRef.current)) {
      teardownLiveMic();
    }
  }, [isCallOpen, liveMicActive]);

  useEffect(() => {
    return () => {
      teardownLiveMic();
      if (audioCtxRef.current) {
        audioCtxRef.current.close().catch(() => {});
        audioCtxRef.current = null;
      }
      phoneBusInputRef.current = null;
      ambienceBufferRef.current = null;
    };
  }, []);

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

  function ensureWarmAudioContext(): AudioContext | null {
    if (typeof window === "undefined") return null;
    const AudioCtx =
      window.AudioContext ||
      (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext;
    if (!AudioCtx) return null;
    if (!audioCtxRef.current || audioCtxRef.current.state === "closed") {
      audioCtxRef.current = new AudioCtx();
      phoneBusInputRef.current = null;
      ambienceBufferRef.current = null;
    }
    if (audioCtxRef.current.state === "suspended") {
      audioCtxRef.current.resume().catch(() => {});
    }
    return audioCtxRef.current;
  }

  function ensurePhoneLineBus(ctx: AudioContext): AudioNode | null {
    if (phoneBusInputRef.current) return phoneBusInputRef.current;
    try {
      const phoneHp = ctx.createBiquadFilter();
      phoneHp.type = "highpass";
      phoneHp.frequency.value = 180;
      phoneHp.Q.value = 0.707;

      const phoneLp = ctx.createBiquadFilter();
      phoneLp.type = "lowpass";
      phoneLp.frequency.value = 3600;
      phoneLp.Q.value = 0.707;

      const comp = ctx.createDynamicsCompressor();
      comp.threshold.value = -18;
      comp.knee.value = 12;
      comp.ratio.value = 3.2;
      comp.attack.value = 0.008;
      comp.release.value = 0.16;

      phoneHp.connect(phoneLp);
      phoneLp.connect(comp);
      comp.connect(ctx.destination);
      phoneBusInputRef.current = phoneHp;
      return phoneHp;
    } catch {
      return null;
    }
  }

  function buildProceduralFallbackBuffer(ctx: AudioContext): AudioBuffer {
    const length = ctx.sampleRate * 4;
    const buf = ctx.createBuffer(1, length, ctx.sampleRate);
    const data = buf.getChannelData(0);
    let brown = 0;
    let b0 = 0;
    let b1 = 0;
    for (let i = 0; i < length; i += 1) {
      const white = Math.random() * 2 - 1;
      brown = (brown + 0.02 * white) / 1.02;
      b0 = 0.997 * b0 + white * 0.029;
      b1 = 0.985 * b1 + white * 0.032;
      data[i] = Math.max(-0.4, Math.min(0.4, brown * 1.1 + (b0 + b1) * 0.06));
    }
    return buf;
  }

  async function loadAmbienceBuffer(ctx: AudioContext): Promise<AudioBuffer | null> {
    if (ambienceBufferRef.current) return ambienceBufferRef.current;
    if (!ambienceFetchPromiseRef.current) {
      ambienceFetchPromiseRef.current = fetch("/audio/call-center-ambience.mp3")
        .then(async (res) => {
          if (!res.ok) throw new Error(`HTTP ${res.status}`);
          const ab = await res.arrayBuffer();
          return await ctx.decodeAudioData(ab);
        })
        .catch(() => buildProceduralFallbackBuffer(ctx))
        .then((buf) => {
          ambienceBufferRef.current = buf;
          ambienceFetchPromiseRef.current = null;
          return buf;
        });
    }
    return ambienceFetchPromiseRef.current;
  }

  async function decodeBase64AudioBuffer(ctx: AudioContext, b64: string): Promise<AudioBuffer> {
    const bin = window.atob(b64);
    const bytes = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i += 1) {
      bytes[i] = bin.charCodeAt(i);
    }
    return await ctx.decodeAudioData(bytes.buffer.slice(0));
  }

  function stopFillerCue() {
    if (fillerTimerRef.current) {
      window.clearTimeout(fillerTimerRef.current);
      fillerTimerRef.current = null;
    }
    if (fillerSourceRef.current) {
      try {
        fillerSourceRef.current.onended = null;
        fillerSourceRef.current.stop();
        fillerSourceRef.current.disconnect();
      } catch {
        // Ignore
      }
      fillerSourceRef.current = null;
    }
    if (fillerAudioRef.current) {
      try {
        fillerAudioRef.current.pause();
        fillerAudioRef.current.currentTime = 0;
      } catch {
        // Ignore
      }
      fillerAudioRef.current = null;
    }
    if (fillerUsedSpeechRef.current && typeof window !== "undefined" && "speechSynthesis" in window) {
      window.speechSynthesis.cancel();
      fillerUsedSpeechRef.current = false;
    }
  }

  function warmupFillerClip(langCode: string) {
    const lang = langCode === "te-IN" || langCode === "en-IN" ? langCode : "hi-IN";
    if (fillerCacheRef.current[lang] || fillerInFlightRef.current[lang]) return;
    fillerInFlightRef.current[lang] = true;
    previewAgentVoice({
      language_code: lang,
      tts_pace: 1.05,
      tts_provider: "cartesia",
      text: FILLER_PHRASES[lang],
    })
      .then((res) => {
        if (res.ok && res.audio_base64) {
          fillerCacheRef.current[lang] = res.audio_base64;
        }
      })
      .catch(() => {})
      .finally(() => {
        fillerInFlightRef.current[lang] = false;
      });
  }

  function playFillerCue(langCode: string, expectedEpoch: number) {
    if (expectedEpoch !== turnEpochRef.current || !isCallOpenRef.current || !autoSpeakRef.current) {
      return;
    }
    const lang = langCode === "te-IN" || langCode === "en-IN" ? langCode : "hi-IN";
    const cachedB64 = fillerCacheRef.current[lang];
    if (cachedB64) {
      const ctx = ensureWarmAudioContext();
      const busIn = ctx ? ensurePhoneLineBus(ctx) : null;
      if (ctx && busIn) {
        decodeBase64AudioBuffer(ctx, cachedB64)
          .then((audioBuf) => {
            if (expectedEpoch !== turnEpochRef.current || !isCallOpenRef.current || !autoSpeakRef.current) {
              return;
            }
            const src = ctx.createBufferSource();
            src.buffer = audioBuf;
            const g = ctx.createGain();
            g.gain.value = 0.85;
            src.connect(g);
            g.connect(busIn);
            fillerSourceRef.current = src;
            src.onended = () => {
              if (fillerSourceRef.current === src) fillerSourceRef.current = null;
            };
            src.start();
          })
          .catch(() => {});
        return;
      }
      try {
        const audio = new Audio(`data:audio/wav;base64,${cachedB64}`);
        audio.volume = 0.85;
        fillerAudioRef.current = audio;
        audio.onended = () => {
          if (fillerAudioRef.current === audio) fillerAudioRef.current = null;
        };
        audio.play().catch(() => {});
        return;
      } catch {
        // Fall through
      }
    }
    if (typeof window !== "undefined" && "speechSynthesis" in window) {
      try {
        const utter = new SpeechSynthesisUtterance(FILLER_PHRASES[lang]);
        utter.lang = lang;
        utter.rate = 1.08;
        utter.volume = 0.65;
        fillerUsedSpeechRef.current = true;
        utter.onend = () => {
          fillerUsedSpeechRef.current = false;
        };
        window.speechSynthesis.speak(utter);
      } catch {
        // Ignore
      }
    }
  }

  function duckAmbience(isSpeaking: boolean) {
    const ctx = audioCtxRef.current;
    const gainNode = ambienceGainRef.current;
    if (!ctx || !gainNode) return;
    const baseGain = Math.max(0, Math.min(0.15, ambienceVolumePctRef.current / 100));
    const targetGain = baseGain <= 0.0001 ? 0.0001 : isSpeaking ? baseGain * 0.58 : baseGain;
    try {
      const now = ctx.currentTime;
      gainNode.gain.cancelScheduledValues(now);
      gainNode.gain.setValueAtTime(Math.max(0.0001, gainNode.gain.value), now);
      gainNode.gain.linearRampToValueAtTime(targetGain, now + 0.2);
    } catch {
      // Ignore ramp edge cases
    }
  }

  function stopAmbience() {
    ambienceStartingRef.current = false;
    const ctx = audioCtxRef.current;
    const gainNode = ambienceGainRef.current;
    const src = ambienceSourceRef.current;
    ambienceGainRef.current = null;
    ambienceSourceRef.current = null;

    if (!ctx || !gainNode) return;
    try {
      const now = ctx.currentTime;
      gainNode.gain.cancelScheduledValues(now);
      gainNode.gain.setValueAtTime(Math.max(0.0001, gainNode.gain.value), now);
      gainNode.gain.linearRampToValueAtTime(0.0001, now + 0.22);
      window.setTimeout(() => {
        try {
          src?.stop();
          src?.disconnect();
          gainNode.disconnect();
        } catch {
          // Ignore already stopped
        }
      }, 260);
    } catch {
      // Ignore cleanup failures
    }
  }

  async function startAmbience() {
    if (
      !ambienceEnabledRef.current ||
      !autoSpeakRef.current ||
      !isCallOpenRef.current ||
      isPstnSessionRef.current ||
      ambienceVolumePctRef.current <= 0
    ) {
      return;
    }
    if (ambienceGainRef.current || ambienceStartingRef.current) return;
    const ctx = ensureWarmAudioContext();
    if (!ctx) return;
    const busIn = ensurePhoneLineBus(ctx);
    if (!busIn) return;

    ambienceStartingRef.current = true;
    try {
      const buf = await loadAmbienceBuffer(ctx);
      if (
        !buf ||
        !ambienceEnabledRef.current ||
        !autoSpeakRef.current ||
        !isCallOpenRef.current ||
        isPstnSessionRef.current ||
        ambienceGainRef.current
      ) {
        return;
      }

      const src = ctx.createBufferSource();
      src.buffer = buf;
      src.loop = true;

      // Indistinct distant call-center walla filter (280 Hz - 2,500 Hz)
      const hp = ctx.createBiquadFilter();
      hp.type = "highpass";
      hp.frequency.value = 280;
      hp.Q.value = 0.7;

      const lp = ctx.createBiquadFilter();
      lp.type = "lowpass";
      lp.frequency.value = 2500;
      lp.Q.value = 0.7;

      const gainNode = ctx.createGain();
      const baseGain = Math.max(0.0001, Math.min(0.15, ambienceVolumePctRef.current / 100));
      const targetGain = phaseRef.current === "Speaking" ? baseGain * 0.58 : baseGain;
      const now = ctx.currentTime;
      gainNode.gain.setValueAtTime(0.0001, now);
      gainNode.gain.linearRampToValueAtTime(targetGain, now + 0.3);

      src.connect(hp);
      hp.connect(lp);
      lp.connect(gainNode);
      gainNode.connect(busIn);
      src.start();

      ambienceSourceRef.current = src;
      ambienceGainRef.current = gainNode;
    } catch {
      // Non-critical if Web Audio playback fails
    } finally {
      ambienceStartingRef.current = false;
    }
  }

  function playThinkingLookupCue() {
    if (!ambienceEnabledRef.current || !autoSpeakRef.current || !isCallOpenRef.current) return;
    const ctx = ensureWarmAudioContext();
    const busIn = ctx ? ensurePhoneLineBus(ctx) : null;
    if (!ctx || !busIn) return;
    try {
      const base = ctx.currentTime;
      [0, 0.095].forEach((offset, idx) => {
        const osc = ctx.createOscillator();
        const filter = ctx.createBiquadFilter();
        const g = ctx.createGain();
        osc.type = "sine";
        osc.frequency.value = idx === 0 ? 480 : 380;
        filter.type = "bandpass";
        filter.frequency.value = 600;
        filter.Q.value = 1.5;
        g.gain.setValueAtTime(0.0001, base + offset);
        g.gain.linearRampToValueAtTime(0.014, base + offset + 0.012);
        g.gain.exponentialRampToValueAtTime(0.0001, base + offset + 0.045);
        osc.connect(filter);
        filter.connect(g);
        g.connect(busIn);
        osc.start(base + offset);
        osc.stop(base + offset + 0.05);
      });
    } catch {
      // Ignore
    }
  }

  function abortPlaybackAndPendingTurn() {
    turnEpochRef.current += 1;
    stopFillerCue();
    if (inFlightAbortRef.current) {
      inFlightAbortRef.current.abort();
      inFlightAbortRef.current = null;
    }
    if (ttsSourceRef.current) {
      try {
        ttsSourceRef.current.onended = null;
        ttsSourceRef.current.stop();
        ttsSourceRef.current.disconnect();
      } catch {
        // Ignore
      }
      ttsSourceRef.current = null;
    }
    if (audioRef.current) {
      try {
        audioRef.current.onended = null;
        audioRef.current.onerror = null;
        audioRef.current.pause();
        audioRef.current.currentTime = 0;
      } catch {
        // Ignore cleanup errors
      }
      audioRef.current = null;
    }
    if (typeof window !== "undefined" && "speechSynthesis" in window) {
      window.speechSynthesis.cancel();
    }
  }

  function teardownLiveMic() {
    abortPlaybackAndPendingTurn();
    stopAmbience();
    bargeInAccMsRef.current = 0;
    if (vadIntervalRef.current) {
      window.clearInterval(vadIntervalRef.current);
      vadIntervalRef.current = null;
    }
    if (recordTimerRef.current) {
      window.clearInterval(recordTimerRef.current);
      recordTimerRef.current = null;
    }
    if (mediaRecorderRef.current && mediaRecorderRef.current.state !== "inactive") {
      discardRecordingRef.current = true;
      try {
        mediaRecorderRef.current.stop();
      } catch {
        // Ignore stop race
      }
    }
    mediaRecorderRef.current = null;
    if (micSourceRef.current) {
      try {
        micSourceRef.current.disconnect();
      } catch {
        // Ignore
      }
      micSourceRef.current = null;
    }
    if (liveStreamRef.current) {
      liveStreamRef.current.getTracks().forEach((t) => t.stop());
      liveStreamRef.current = null;
    }
    if (manualStreamRef.current) {
      manualStreamRef.current.getTracks().forEach((t) => t.stop());
      manualStreamRef.current = null;
    }
    analyserRef.current = null;
    setLiveMicActive(false);
    setIsRecording(false);
    setRecordSeconds(0);
    setPhaseSync("Idle");
  }

  function playReplyAudio(
    audioBase64: string | null,
    text: string,
    lang: string,
    expectedEpoch: number
  ) {
    stopFillerCue();
    if (expectedEpoch !== turnEpochRef.current || !isCallOpenRef.current) {
      return;
    }
    if (!autoSpeakRef.current || !text) {
      setPhaseSync("Idle");
      return;
    }
    if (audioBase64) {
      setPhaseSync("Speaking");
      bargeInAccMsRef.current = 0;
      const ctx = ensureWarmAudioContext();
      const busIn = ctx ? ensurePhoneLineBus(ctx) : null;
      if (ctx && busIn) {
        decodeBase64AudioBuffer(ctx, audioBase64)
          .then((audioBuf) => {
            if (expectedEpoch !== turnEpochRef.current || !isCallOpenRef.current || !autoSpeakRef.current) {
              return;
            }
            if (ttsSourceRef.current) {
              try {
                ttsSourceRef.current.onended = null;
                ttsSourceRef.current.stop();
                ttsSourceRef.current.disconnect();
              } catch {
                // Ignore
              }
            }
            const src = ctx.createBufferSource();
            src.buffer = audioBuf;
            src.connect(busIn);
            ttsSourceRef.current = src;
            src.onended = () => {
              if (ttsSourceRef.current === src) ttsSourceRef.current = null;
              if (expectedEpoch === turnEpochRef.current) {
                setPhaseSync("Idle");
              }
            };
            src.start();
          })
          .catch(() => {
            playHtmlAudioFallback(audioBase64, text, lang, expectedEpoch);
          });
        return;
      }
      playHtmlAudioFallback(audioBase64, text, lang, expectedEpoch);
      return;
    }
    speakWithBrowserFallback(text, lang, expectedEpoch);
  }

  function playHtmlAudioFallback(
    audioBase64: string,
    text: string,
    lang: string,
    expectedEpoch: number
  ) {
    try {
      if (audioRef.current) audioRef.current.pause();
      const audio = new Audio(`data:audio/wav;base64,${audioBase64}`);
      audioRef.current = audio;
      audio.onended = () => {
        if (expectedEpoch === turnEpochRef.current) {
          setPhaseSync("Idle");
        }
      };
      audio.onerror = () => speakWithBrowserFallback(text, lang, expectedEpoch);
      audio.play().catch(() => speakWithBrowserFallback(text, lang, expectedEpoch));
    } catch {
      speakWithBrowserFallback(text, lang, expectedEpoch);
    }
  }

  function speakWithBrowserFallback(text: string, lang: string, expectedEpoch: number) {
    stopFillerCue();
    if (expectedEpoch !== turnEpochRef.current || !isCallOpenRef.current) {
      return;
    }
    if (typeof window === "undefined" || !("speechSynthesis" in window)) {
      setPhaseSync("Idle");
      return;
    }
    try {
      window.speechSynthesis.cancel();
      const utter = new SpeechSynthesisUtterance(text);
      utter.lang = lang || "en-IN";
      utter.rate = 1.0;
      setPhaseSync("Speaking");
      bargeInAccMsRef.current = 0;
      utter.onend = () => {
        if (expectedEpoch === turnEpochRef.current) {
          setPhaseSync("Idle");
        }
      };
      utter.onerror = () => {
        if (expectedEpoch === turnEpochRef.current) {
          setPhaseSync("Idle");
        }
      };
      window.speechSynthesis.speak(utter);
    } catch {
      if (expectedEpoch === turnEpochRef.current) {
        setPhaseSync("Idle");
      }
    }
  }

  function beginRecorderOnStream(stream: MediaStream, mode: "hands_free" | "manual") {
    if (mediaRecorderRef.current && mediaRecorderRef.current.state === "recording") {
      return;
    }
    const activeCid = callIdRef.current;
    if (!activeCid) return;

    const mimeType = getSupportedMimeType();
    const recorder = mimeType
      ? new MediaRecorder(stream, { mimeType })
      : new MediaRecorder(stream);

    chunksRef.current = [];
    discardRecordingRef.current = false;
    recordingModeRef.current = mode;
    const now = performance.now();
    recordingStartedAtRef.current = now;
    lastVoicedAtRef.current = now;
    voicedMsTotalRef.current = mode === "hands_free" ? 50 : MIN_SPEECH_MS;

    recorder.ondataavailable = (ev) => {
      if (ev.data.size > 0) chunksRef.current.push(ev.data);
    };

    recorder.onstop = async () => {
      mediaRecorderRef.current = null;
      if (recordTimerRef.current) {
        window.clearInterval(recordTimerRef.current);
        recordTimerRef.current = null;
      }
      if (mode === "manual" && manualStreamRef.current) {
        manualStreamRef.current.getTracks().forEach((t) => t.stop());
        manualStreamRef.current = null;
      }
      setIsRecording(false);
      setRecordSeconds(0);

      const currentCid = callIdRef.current;
      if (discardRecordingRef.current || !isCallOpenRef.current || !currentCid) {
        discardRecordingRef.current = false;
        setPhaseSync("Idle");
        return;
      }

      const actualType = recorder.mimeType || mimeType || "audio/webm";
      const blob = new Blob(chunksRef.current, { type: actualType });

      if (mode === "hands_free") {
        // Ignore tiny <400 ms clicks, coughs, or empty blobs silently
        if (voicedMsTotalRef.current < MIN_SPEECH_MS || blob.size < 1000) {
          setPhaseSync("Idle");
          return;
        }
      } else if (blob.size < 400) {
        setErrorMsg("Recording too short — hold Speak for at least 1 second.");
        setPhaseSync("Idle");
        return;
      }

      const ext = actualType.includes("mp4") ? "m4a" : actualType.includes("ogg") ? "ogg" : "webm";
      const myEpoch = ++turnEpochRef.current;
      const controller = new AbortController();
      if (inFlightAbortRef.current) inFlightAbortRef.current.abort();
      inFlightAbortRef.current = controller;

      stopFillerCue();
      playThinkingLookupCue();
      setPhaseSync("Transcribing");
      fillerTimerRef.current = window.setTimeout(() => {
        if (
          myEpoch === turnEpochRef.current &&
          isCallOpenRef.current &&
          autoSpeakRef.current &&
          (phaseRef.current === "Transcribing" || phaseRef.current === "Thinking")
        ) {
          playFillerCue(lastLangRef.current, myEpoch);
        }
      }, FILLER_DELAY_MS);

      try {
        const res = await sendAudioTurn(currentCid, blob, `voice-turn.${ext}`, controller.signal);
        stopFillerCue();
        if (myEpoch !== turnEpochRef.current || !isCallOpenRef.current) {
          return;
        }
        inFlightAbortRef.current = null;
        applyTurnResponse(res, myEpoch);
      } catch (err) {
        stopFillerCue();
        if ((err as Error)?.name === "AbortError" || myEpoch !== turnEpochRef.current) {
          return;
        }
        inFlightAbortRef.current = null;
        setPhaseSync("Idle");
        setErrorMsg(err instanceof Error ? err.message : "Voice upload failed");
      }
    };

    mediaRecorderRef.current = recorder;
    recorder.start(200);
    setIsRecording(true);
    setRecordSeconds(0);
    setPhaseSync("Listening");

    if (mode === "manual") {
      recordTimerRef.current = window.setInterval(() => {
        setRecordSeconds((prev) => {
          if (prev + 1 >= MAX_RECORD_SECONDS) {
            if (recorder.state !== "inactive") recorder.stop();
            return MAX_RECORD_SECONDS;
          }
          return prev + 1;
        });
      }, 1000);
    }
  }

  async function ensureLiveMicSession(): Promise<boolean> {
    if (startingMicRef.current || liveStreamRef.current) {
      return Boolean(liveStreamRef.current);
    }
    if (typeof navigator === "undefined" || !navigator.mediaDevices?.getUserMedia) {
      return false;
    }
    startingMicRef.current = true;
    try {
      const stream = await navigator.mediaDevices.getUserMedia({
        audio: {
          echoCancellation: true,
          noiseSuppression: true,
          autoGainControl: true,
        },
      });
      if (!handsFreeRef.current || isPstnSessionRef.current) {
        stream.getTracks().forEach((t) => t.stop());
        return false;
      }

      const ctx = ensureWarmAudioContext();
      if (!ctx) {
        stream.getTracks().forEach((t) => t.stop());
        return false;
      }
      if (micSourceRef.current) {
        try {
          micSourceRef.current.disconnect();
        } catch {
          // Ignore
        }
      }
      const source = ctx.createMediaStreamSource(stream);
      const analyser = ctx.createAnalyser();
      analyser.fftSize = 1024;
      source.connect(analyser);

      liveStreamRef.current = stream;
      micSourceRef.current = source;
      analyserRef.current = analyser;
      setLiveMicActive(true);

      const timeDomain = new Uint8Array(analyser.fftSize);
      vadIntervalRef.current = window.setInterval(() => {
        if (!handsFreeRef.current || !isCallOpenRef.current || isPstnSessionRef.current) {
          return;
        }
        const activeAnalyser = analyserRef.current;
        if (!activeAnalyser) return;
        activeAnalyser.getByteTimeDomainData(timeDomain);

        let sumSq = 0;
        for (let i = 0; i < timeDomain.length; i += 1) {
          const norm = (timeDomain[i] - 128) / 128;
          sumSq += norm * norm;
        }
        const rms = Math.sqrt(sumSq / timeDomain.length);
        const now = performance.now();
        const curPhase = phaseRef.current;
        const rec = mediaRecorderRef.current;

        // Slowly track room noise floor when idle
        if (curPhase === "Idle" && (!rec || rec.state === "inactive") && rms < 0.045) {
          noiseFloorRef.current = noiseFloorRef.current * 0.96 + rms * 0.04;
        }

        const normalThresh = Math.max(0.022, Math.min(0.075, noiseFloorRef.current * 2.4));
        const bargeInThresh = Math.max(0.065, normalThresh * 2.4);

        // Sustained barge-in detection during TTS or in-flight request (prevents speaker echo loops)
        if (curPhase === "Speaking" || curPhase === "Transcribing" || curPhase === "Thinking") {
          if (rms >= bargeInThresh) {
            bargeInAccMsRef.current += 50;
            if (bargeInAccMsRef.current >= BARGE_IN_HOLD_MS) {
              bargeInAccMsRef.current = 0;
              abortPlaybackAndPendingTurn();
              if (liveStreamRef.current) {
                beginRecorderOnStream(liveStreamRef.current, "hands_free");
              }
            }
          } else {
            bargeInAccMsRef.current = Math.max(0, bargeInAccMsRef.current - 50);
          }
          return;
        }

        bargeInAccMsRef.current = 0;

        // Start hands-free utterance capture when caller starts talking
        if (curPhase === "Idle" && (!rec || rec.state === "inactive")) {
          if (rms >= normalThresh && liveStreamRef.current) {
            beginRecorderOnStream(liveStreamRef.current, "hands_free");
          }
          return;
        }

        // Track adaptive silence hang-time (750ms short/normal, 1000ms past 3s) & max cap during active hands-free recording
        if (
          rec &&
          rec.state === "recording" &&
          recordingModeRef.current === "hands_free"
        ) {
          if (rms >= normalThresh) {
            lastVoicedAtRef.current = now;
            voicedMsTotalRef.current += 50;
          }
          const utteranceMs = now - recordingStartedAtRef.current;
          const dynamicHangMs =
            utteranceMs >= LONG_UTTERANCE_THRESHOLD_MS ? LONG_SILENCE_HANG_MS : SILENCE_HANG_MS;
          const elapsedSec = Math.floor(utteranceMs / 1000);
          setRecordSeconds(elapsedSec);
          if (
            now - lastVoicedAtRef.current >= dynamicHangMs ||
            elapsedSec >= MAX_RECORD_SECONDS
          ) {
            rec.stop();
          }
        }
      }, 50);

      return true;
    } catch {
      setHandsFree(false);
      setErrorMsg("Microphone permission unavailable — use Push-to-Talk or text input below.");
      return false;
    } finally {
      startingMicRef.current = false;
    }
  }

  async function handleToggleHandsFree() {
    const next = !handsFree;
    setHandsFree(next);
    handsFreeRef.current = next;
    if (!next) {
      if (vadIntervalRef.current) {
        window.clearInterval(vadIntervalRef.current);
        vadIntervalRef.current = null;
      }
      if (mediaRecorderRef.current && mediaRecorderRef.current.state === "recording" && recordingModeRef.current === "hands_free") {
        discardRecordingRef.current = true;
        mediaRecorderRef.current.stop();
      }
      if (micSourceRef.current) {
        try {
          micSourceRef.current.disconnect();
        } catch {
          // Ignore
        }
        micSourceRef.current = null;
      }
      if (liveStreamRef.current) {
        liveStreamRef.current.getTracks().forEach((t) => t.stop());
        liveStreamRef.current = null;
      }
      analyserRef.current = null;
      setLiveMicActive(false);
    } else if (isCallOpen && !isPstnSession) {
      await ensureLiveMicSession();
    }
  }

  function handleToggleAmbience() {
    const next = !ambienceEnabled;
    setAmbienceEnabled(next);
    ambienceEnabledRef.current = next;
    if (typeof window !== "undefined") {
      window.localStorage.setItem("vo_ambience_enabled", String(next));
    }
    if (!next) {
      stopAmbience();
    } else if (isCallOpen && autoSpeak && !isPstnSession) {
      startAmbience();
    }
  }

  function handleAmbienceVolumeChange(rawVal: number) {
    const clamped = Math.max(0, Math.min(15, Math.round(rawVal)));
    setAmbienceVolumePct(clamped);
    ambienceVolumePctRef.current = clamped;
    if (typeof window !== "undefined") {
      window.localStorage.setItem("vo_ambience_volume_pct", String(clamped));
    }
    if (clamped === 0) {
      stopAmbience();
    } else if (ambienceGainRef.current) {
      duckAmbience(phaseRef.current === "Speaking");
    } else if (isCallOpen && autoSpeak && ambienceEnabledRef.current && !isPstnSession) {
      startAmbience();
    }
  }

  function handleToggleAutoSpeak() {
    const next = !autoSpeak;
    setAutoSpeak(next);
    autoSpeakRef.current = next;
    if (!next) {
      stopFillerCue();
      stopAmbience();
      if (audioRef.current) audioRef.current.pause();
      if (typeof window !== "undefined" && "speechSynthesis" in window) {
        window.speechSynthesis.cancel();
      }
    } else if (isCallOpen && ambienceEnabledRef.current && !isPstnSession) {
      startAmbience();
    }
  }

  async function handleStartBrowserCall() {
    teardownLiveMic();
    setErrorMsg(null);
    setCartNotice(null);
    setCallbackSavedMsg(null);
    setActiveProviderLabel("");
    setSamplesOpen(false);
    try {
      ensureWarmAudioContext();
      if (handsFreeRef.current) {
        await ensureLiveMicSession();
      }
      const rid = selectedRetailerId === "unknown" ? null : selectedRetailerId;
      const created = await createCall(rid);
      isCallOpenRef.current = true;
      isPstnSessionRef.current = false;
      callIdRef.current = created.session.id;
      lastLangRef.current = created.session.language || "hi-IN";
      setBundle(created);
      startAmbience();
      const greetEpoch = ++turnEpochRef.current;
      if (created.greeting_text) {
        playReplyAudio(
          created.greeting_audio_base64 ?? null,
          created.greeting_text,
          created.session.language,
          greetEpoch
        );
      }
      window.setTimeout(() => {
        warmupFillerClip(lastLangRef.current);
      }, 1500);
      fetchProducts().then(setProducts).catch(() => {});
    } catch (err) {
      teardownLiveMic();
      setErrorMsg(err instanceof Error ? err.message : "Failed to start browser voice session");
    }
  }

  async function handleOutboundPhoneCall() {
    if (!dialPhone.trim()) {
      setErrorMsg("Enter a phone number (e.g. +9198...) to dial via Exotel.");
      return;
    }
    teardownLiveMic();
    setErrorMsg(null);
    setCartNotice(null);
    setCallbackSavedMsg(null);
    setSamplesOpen(false);
    setPhaseSync("Dialing");
    try {
      const rid = selectedRetailerId === "unknown" ? null : selectedRetailerId;
      const initiated = await placeOutboundCall(dialPhone.trim(), rid);
      setBundle(initiated);
      setPhaseSync("Idle");
    } catch (err) {
      setPhaseSync("Idle");
      setErrorMsg(err instanceof Error ? err.message : "Failed to place Exotel call");
    }
  }

  async function handleEndCall() {
    const activeCid = callIdRef.current;
    teardownLiveMic();
    if (!activeCid) return;
    try {
      const updated = await endCall(activeCid);
      setBundle(updated);
      setPhaseSync("Idle");
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : "Failed to end call");
    }
  }

  function applyTurnResponse(res: TurnResponse, expectedEpoch: number) {
    if (expectedEpoch !== turnEpochRef.current || !isCallOpenRef.current) {
      return;
    }
    if (res.language_code === "te-IN" || res.language_code === "hi-IN" || res.language_code === "en-IN") {
      lastLangRef.current = res.language_code;
      warmupFillerClip(res.language_code);
    }
    setActiveProviderLabel(`${res.active_provider} · ${res.active_model}`);
    fetchCall(res.call_id).then(setBundle).catch(() => {});
    fetchProducts().then(setProducts).catch(() => {});
    playReplyAudio(res.audio_base64, res.reply_text, res.language_code, expectedEpoch);
  }

  async function handleSendText(customText?: string) {
    const text = (customText ?? textInput).trim();
    const allowInterruptForText = Boolean(customText) && (phase === "Idle" || phase === "Speaking");
    if (!text || !callId || (phase !== "Idle" && !allowInterruptForText)) return;
    if (!customText) setTextInput("");
    abortPlaybackAndPendingTurn();
    setErrorMsg(null);
    setCartNotice(null);
    setSamplesOpen(false);
    const myEpoch = ++turnEpochRef.current;
    setPhaseSync("Thinking");
    try {
      const res = await sendTextTurn(callId, text);
      applyTurnResponse(res, myEpoch);
    } catch (err) {
      if (myEpoch === turnEpochRef.current) {
        setPhaseSync("Idle");
        setErrorMsg(err instanceof Error ? err.message : "Turn failed");
      }
    }
  }

  async function handleCoPilotQty(productId: number, nextQty: number) {
    if (!callId || copilotBusyId !== null || isOrderLocked) return;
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
    abortPlaybackAndPendingTurn();
    if (handsFree && !isPstnSession && !liveStreamRef.current) {
      await ensureLiveMicSession();
    }
    try {
      const stream =
        liveStreamRef.current ||
        (await navigator.mediaDevices.getUserMedia({
          audio: {
            echoCancellation: true,
            noiseSuppression: true,
            autoGainControl: true,
          },
        }));
      if (!liveStreamRef.current) {
        manualStreamRef.current = stream;
      }
      beginRecorderOnStream(stream, "manual");
    } catch {
      setErrorMsg("Microphone access denied or unavailable. Use text input below to continue.");
      setPhaseSync("Idle");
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
              onClick={handleToggleHandsFree}
              title="Automatically detect speech & pauses continuously like a live phone call"
              className={`inline-flex items-center gap-1.5 rounded-xl border px-2.5 py-1 text-xs font-semibold transition ${
                handsFree
                  ? liveMicActive
                    ? "border-emerald-200 bg-emerald-50 text-emerald-800"
                    : "border-[#FED7AA] bg-[#FFF4EC] text-[#C2410C]"
                  : "border-[#EAE5DD] bg-[#FAF8F5] text-[#57534E] hover:text-[#111111]"
              }`}
            >
              {handsFree ? (
                <Mic className="h-3.5 w-3.5" />
              ) : (
                <MicOff className="h-3.5 w-3.5" />
              )}
              {handsFree ? (liveMicActive ? "Live Mic On" : "Hands-Free") : "Push-to-Talk"}
            </button>

            <button
              type="button"
              onClick={handleToggleAutoSpeak}
              className="inline-flex items-center gap-1.5 rounded-xl border border-[#EAE5DD] bg-[#FAF8F5] px-2.5 py-1 text-xs font-medium text-[#111111] transition hover:border-[#D6CFC4]"
            >
              {autoSpeak ? (
                <Volume2 className="h-3.5 w-3.5 text-[#EA580C]" />
              ) : (
                <VolumeX className="h-3.5 w-3.5 text-[#57534E]" />
              )}
              Audio {autoSpeak ? "On" : "Muted"}
            </button>

            <div className="inline-flex items-center gap-1.5 rounded-xl border border-[#EAE5DD] bg-[#FAF8F5] px-2.5 py-1 text-xs">
              <button
                type="button"
                onClick={handleToggleAmbience}
                title="Multi-speaker Indian call-center background murmur (persisted; toggle off on speaker echo)"
                className={`inline-flex items-center gap-1 font-medium transition ${
                  ambienceEnabled && autoSpeak && ambienceVolumePct > 0
                    ? "text-[#C2410C]"
                    : "text-[#57534E] hover:text-[#111111]"
                }`}
              >
                <AudioLines className="h-3.5 w-3.5" />
                Ambience
              </button>
              <input
                type="range"
                min={0}
                max={15}
                step={1}
                disabled={!ambienceEnabled || !autoSpeak}
                value={ambienceVolumePct}
                onChange={(e) => handleAmbienceVolumeChange(Number(e.target.value))}
                aria-label="Ambience volume percentage"
                className="h-1 w-14 cursor-pointer accent-[#EA580C] disabled:opacity-40"
              />
              <span className="w-7 text-right font-mono text-[10px] tabular-nums text-[#57534E]">
                {ambienceEnabled && autoSpeak ? `${ambienceVolumePct}%` : "Off"}
              </span>
            </div>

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
                  {formatDrugLicenseStatus(licStatus)}
                  {licNo ? ` · ${licNo}` : ""}
                </span>
              )}
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <span className="font-mono text-xs font-semibold tabular-nums text-[#111111]">
                {timerMins}:{timerSecs}
              </span>
              {!isPstnSession && handsFree && !liveMicActive && (
                <button
                  type="button"
                  onClick={() => ensureLiveMicSession()}
                  className="rounded-lg border border-emerald-200 bg-emerald-50 px-2.5 py-1 text-[11px] font-semibold text-emerald-800 hover:bg-emerald-100"
                >
                  Enable Live Mic
                </button>
              )}
              {!isReviewLocked && (
                <button
                  type="button"
                  disabled={phase !== "Idle" && phase !== "Speaking"}
                  onClick={() => handleSendText("Please transfer me to the pharmacist now.")}
                  className="rounded-lg border border-[#FED7AA] bg-[#FFF4EC] px-2.5 py-1 text-[11px] font-semibold text-[#C2410C] hover:bg-amber-100 disabled:opacity-40"
                >
                  Transfer to Pharmacist
                </button>
              )}
              <button
                type="button"
                onClick={handleEndCall}
                className="rounded-lg border border-rose-200 bg-rose-50 px-2.5 py-1 text-[11px] font-semibold text-rose-700 hover:bg-rose-100"
              >
                End Call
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
            Reason: <span className="font-semibold text-[#111111]">{formatHandoffReason(session.handoff_reason)}</span> — Structured compliance brief queued in Pharmacist & Ops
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
                    } · Status: ${formatSessionStatus(session.status)}`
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
                disabled={!isCallOpen || (phase !== "Idle" && phase !== "Speaking" && !isRecording)}
                onClick={isRecording ? stopRecording : startRecording}
                className={`inline-flex shrink-0 items-center gap-2 rounded-xl px-4 py-2.5 text-sm font-semibold transition ${
                  isRecording
                    ? "bg-rose-600 text-white shadow-sm hover:bg-rose-700"
                    : "bg-[#111111] text-white shadow-sm hover:bg-stone-800"
                } disabled:cursor-not-allowed disabled:opacity-40`}
              >
                {isRecording ? <MicOff className="h-4 w-4" /> : <Mic className="h-4 w-4" />}
                {isRecording ? "Send Now" : liveMicActive ? "Live" : "Speak"}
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
                      Session #{session.id.slice(0, 8)} ·{" "}
                      {draft?.status === "confirmed"
                        ? "Locked after confirmation"
                        : isReviewLocked
                        ? "Locked during pharmacist review"
                        : "Isolated Call Cart"}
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

            {isOrderLocked && (
              <div className="mt-3 flex items-start gap-2 rounded-xl border border-amber-200 bg-amber-50 px-3 py-2 text-[11px] font-medium text-amber-900">
                <ShieldAlert className="mt-0.5 h-3.5 w-3.5 shrink-0 text-[#EA580C]" />
                <span>
                  {draft?.status === "confirmed"
                    ? "Order confirmed and locked. Edits are disabled — start a new call for another order."
                    : "Order locked for Pharmacist Review. Manual edits and additions are disabled until resolved."}
                </span>
              </div>
            )}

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
                  const canEdit = isCallOpen && draft.status !== "confirmed" && !isReviewLocked;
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
                        <div
                          className={`inline-flex items-center rounded-lg border border-[#EAE5DD] bg-white ${
                            !canEdit ? "opacity-50" : ""
                          }`}
                        >
                          <button
                            type="button"
                            disabled={!canEdit || copilotBusyId === item.product_id}
                            onClick={() => handleCoPilotQty(item.product_id, item.quantity - 1)}
                            className="p-1 text-[#57534E] hover:text-[#111111] disabled:cursor-not-allowed disabled:opacity-40"
                            aria-label="Decrease quantity"
                            title={!canEdit ? "Draft is locked" : "Decrease quantity"}
                          >
                            <Minus className="h-3 w-3" />
                          </button>
                          <span className="px-1.5 font-mono text-[11px] font-semibold tabular-nums">
                            {item.quantity}
                          </span>
                          <button
                            type="button"
                            disabled={!canEdit || copilotBusyId === item.product_id}
                            onClick={() => handleCoPilotQty(item.product_id, item.quantity + 1)}
                            className="p-1 text-[#57534E] hover:text-[#111111] disabled:cursor-not-allowed disabled:opacity-40"
                            aria-label="Increase quantity"
                            title={!canEdit ? "Draft is locked" : "Increase quantity"}
                          >
                            <Plus className="h-3 w-3" />
                          </button>
                        </div>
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
                {isOrderLocked && (
                  <p className="rounded-lg border border-amber-200 bg-amber-50 px-2.5 py-1.5 text-[11px] font-medium text-amber-900">
                    {draft?.status === "confirmed"
                      ? "Catalogue adds disabled — order is confirmed."
                      : "Catalogue adds disabled — order is locked in Pharmacist Review."}
                  </p>
                )}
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
                        !isReviewLocked &&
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
                                : draft?.status === "confirmed"
                                ? "Order confirmed and locked"
                                : isReviewLocked
                                ? "Locked during pharmacist review"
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
