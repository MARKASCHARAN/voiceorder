import { useState } from "react";
import {
  Activity,
  ArrowRight,
  CheckCircle2,
  ClipboardCheck,
  Database,
  FileCheck2,
  Languages,
  MessageSquareText,
  PhoneCall,
  ShieldAlert,
  ShieldCheck,
  ShoppingBag,
} from "lucide-react";

type LangTab = "tenglish" | "hinglish" | "english";

interface ExchangeLine {
  speaker: "Chemist" | "VoiceOrder";
  text: string;
  note?: string;
}

const LANGUAGE_EXCHANGES: Record<
  LangTab,
  {
    label: string;
    scriptHint: string;
    chemistName: string;
    dlBadge: string;
    turns: ExchangeLine[];
  }
> = {
  tenglish: {
    label: "Tenglish",
    scriptHint: "Telugu + English code-mix",
    chemistName: "Sri Lakshmi Medicals, Vijayawada",
    dlBadge: "DL Verified",
    turns: [
      {
        speaker: "Chemist",
        text: "Dolo 650 oka 10 strips, Electral 21.8g sachets 20 pettandi.",
      },
      {
        speaker: "VoiceOrder",
        text: "Sure andi — Dolo 650 10 strips and Electral ORS 21.8g 20 sachets add chesanu. Inka emaina?",
        note: "PostgreSQL stock & unit verified",
      },
      {
        speaker: "Chemist",
        text: "Paracetamol syrup kuda 2 bottles pampandi.",
      },
      {
        speaker: "VoiceOrder",
        text: "Form 20B/21B license check done. Syrup 2 bottles added — total readback chesi lock cheymantara?",
        note: "G.S.R. 477(E) gate passed",
      },
    ],
  },
  hinglish: {
    label: "Hinglish",
    scriptHint: "Hindi + English spoken style",
    chemistName: "Ganesh Medicos, Secunderabad",
    dlBadge: "DL Verified",
    turns: [
      {
        speaker: "Chemist",
        text: "Bhaiya, Dolo 650 ke 20 strip aur 5 Dettol 125ml daal do.",
      },
      {
        speaker: "VoiceOrder",
        text: "Add kar diya ji — 20 strip Dolo 650 aur 5 bottle Dettol 125ml. Aur kuch chahiye?",
        note: "Exact strip vs bottle unit lock",
      },
      {
        speaker: "Chemist",
        text: "Amoxicillin 500mg ke 5 strip bhi bhej do.",
      },
      {
        speaker: "VoiceOrder",
        text: "Amoxicillin 500mg Schedule H Rx item hai — main order lock nahi kar sakta. Pharmacist Review queue mein daal raha hoon.",
        note: "Rule 65(11-A) hard stop",
      },
    ],
  },
  english: {
    label: "Indian English",
    scriptHint: "Fast counter restock phrasing",
    chemistName: "Balaji Pharma, Hyderabad",
    dlBadge: "DL Verified",
    turns: [
      {
        speaker: "Chemist",
        text: "Add 15 strips of Pan-D? Wait, skip that — give me 10 Electral sachets and 20 Dolo 650.",
      },
      {
        speaker: "VoiceOrder",
        text: "Got it — added 10 Electral ORS 21.8g sachets and 20 Dolo 650 strips. PTR total is read back before locking.",
        note: "Live cart synced",
      },
      {
        speaker: "Chemist",
        text: "Okay, lock it and send the slip on WhatsApp.",
      },
      {
        speaker: "VoiceOrder",
        text: "Order confirmed with batch details. Sending the WhatsApp order slip for afternoon dispatch.",
        note: "Atomic DB commit",
      },
    ],
  },
};

const WORKFLOW_STEPS = [
  {
    step: "01",
    title: "Call or Browser Mic",
    detail: "Chemist calls via Exotel PSTN or speaks directly in the live browser desk in Telugu, Hinglish, or English.",
    icon: PhoneCall,
  },
  {
    step: "02",
    title: "Strength & Stock Verification",
    detail: "Exact strength, pack unit (strip, box, sachet, bottle), and live PostgreSQL stock are checked on every turn.",
    icon: Database,
  },
  {
    step: "03",
    title: "Compliance & Readback Lock",
    detail: "Enforces Form 20B/21B checks and Schedule H/H1 hard stops before verbal PTR readback confirmation.",
    icon: ShieldCheck,
  },
  {
    step: "04",
    title: "Confirmed Slip or Pharmacist Queue",
    detail: "Commits OTC orders with a WhatsApp slip, or escalates restricted items into the Pharmacist Ops Queue.",
    icon: ClipboardCheck,
  },
];

export function LandingPage({
  onNavigate,
}: {
  onNavigate: (path: "/desk" | "/ops") => void;
}) {
  const [activeLang, setActiveLang] = useState<LangTab>("tenglish");
  const currentExchange = LANGUAGE_EXCHANGES[activeLang];

  function scrollToSection(id: string) {
    const el = document.getElementById(id);
    if (el) el.scrollIntoView({ behavior: "smooth" });
  }

  return (
    <div className="min-h-screen bg-[#FAF8F5] text-[#111111]">
      {/* Navbar */}
      <header className="sticky top-0 z-30 border-b border-[#EAE5DD] bg-white/95 backdrop-blur">
        <div className="mx-auto flex max-w-6xl flex-wrap items-center justify-between gap-3 px-4 py-3.5 sm:px-6">
          <div className="flex items-center gap-2.5">
            <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-[#EA580C] shadow-sm">
              <Activity className="h-4 w-4 text-white" />
            </div>
            <div>
              <span className="block text-sm font-bold tracking-tight text-[#111111]">
                VoiceOrder Pharma
              </span>
              <span className="block text-[11px] text-[#57534E]">
                B2B Chemist Voice Order Desk
              </span>
            </div>
          </div>

          <nav className="hidden items-center gap-6 text-xs font-medium text-[#57534E] md:flex">
            <button
              type="button"
              onClick={() => scrollToSection("workflow")}
              className="transition hover:text-[#111111]"
            >
              Workflow
            </button>
            <button
              type="button"
              onClick={() => scrollToSection("compliance")}
              className="transition hover:text-[#111111]"
            >
              Compliance
            </button>
            <button
              type="button"
              onClick={() => scrollToSection("languages")}
              className="transition hover:text-[#111111]"
            >
              Languages
            </button>
            <button
              type="button"
              onClick={() => onNavigate("/ops")}
              className="transition hover:text-[#111111]"
            >
              Ops Desk
            </button>
          </nav>

          <button
            type="button"
            onClick={() => onNavigate("/desk")}
            className="inline-flex items-center gap-1.5 rounded-xl bg-[#111111] px-4 py-2 text-xs font-semibold text-white transition hover:bg-stone-800"
          >
            Open Live Desk
            <ArrowRight className="h-3.5 w-3.5" />
          </button>
        </div>
      </header>

      <main className="mx-auto max-w-6xl px-4 sm:px-6">
        {/* Hero */}
        <section className="grid items-center gap-10 py-14 lg:grid-cols-12 lg:py-20">
          <div className="space-y-6 lg:col-span-6">
            <div className="inline-flex items-center gap-2 rounded-full border border-[#FED7AA] bg-[#FFF4EC] px-3 py-1 text-[11px] font-semibold text-[#C2410C]">
              Built for Indian Pharma Distribution
            </div>

            <h1 className="text-3xl font-bold leading-tight tracking-tight text-[#111111] sm:text-4xl lg:text-[42px]">
              B2B chemist restock orders over Telugu, Hinglish, and Indian English voice calls.
            </h1>

            <p className="text-sm leading-relaxed text-[#57534E] sm:text-base">
              AI speaks naturally while PostgreSQL owns prices, stock, units, and compliance.
            </p>

            <div className="flex flex-wrap items-center gap-3 pt-1">
              <button
                type="button"
                onClick={() => onNavigate("/desk")}
                className="inline-flex items-center gap-2 rounded-xl bg-[#EA580C] px-5 py-3 text-sm font-semibold text-white shadow-sm transition hover:bg-[#C2410C]"
              >
                <PhoneCall className="h-4 w-4" />
                Start Live Demo
              </button>
              <button
                type="button"
                onClick={() => onNavigate("/ops")}
                className="inline-flex items-center gap-2 rounded-xl border border-[#EAE5DD] bg-white px-5 py-3 text-sm font-semibold text-[#111111] transition hover:border-[#D6CFC4] hover:bg-[#FAF8F5]"
              >
                View Pharmacist Ops
              </button>
            </div>
          </div>

          {/* Framed Product Preview */}
          <div className="lg:col-span-6">
            <div className="vo-card overflow-hidden p-4 sm:p-5 space-y-4">
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[#EAE5DD] pb-3">
                <div className="flex items-center gap-2">
                  <span className="h-2 w-2 rounded-full bg-emerald-500" />
                  <span className="text-xs font-semibold text-[#111111]">
                    Sample Call Turn
                  </span>
                </div>
                <span className="rounded-full border border-[#065F46]/20 bg-[#ECFDF5] px-2.5 py-0.5 text-[10px] font-semibold text-[#065F46]">
                  DL Verified
                </span>
              </div>

              {/* Conversation preview */}
              <div className="space-y-2.5">
                <div className="flex justify-end">
                  <div className="max-w-[85%] rounded-2xl border border-[#FED7AA] bg-[#FFF4EC] px-3.5 py-2 text-xs text-[#111111]">
                    Dolo 650 ke 10 strip aur 6 Electral 21.8g sachet add kar do.
                  </div>
                </div>
                <div className="flex justify-start">
                  <div className="max-w-[88%] rounded-2xl border border-[#EAE5DD] bg-white px-3.5 py-2 text-xs text-[#111111]">
                    Added 10 strips Dolo 650 and 6 sachets Electral ORS 21.8g. Confirming readback before lock.
                  </div>
                </div>
              </div>

              {/* Draft Order Preview */}
              <div className="vo-subcard p-3.5 space-y-2.5">
                <div className="flex items-center justify-between">
                  <div className="flex items-center gap-2">
                    <ShoppingBag className="h-3.5 w-3.5 text-[#EA580C]" />
                    <span className="text-xs font-semibold text-[#111111]">
                      Draft Order Preview
                    </span>
                  </div>
                  <span className="rounded-full border border-[#92400E]/20 bg-[#FFFBEB] px-2 py-0.5 text-[10px] font-semibold text-[#92400E]">
                    Awaiting Readback
                  </span>
                </div>

                <div className="divide-y divide-[#EAE5DD] text-xs">
                  <div className="flex items-center justify-between py-2">
                    <div>
                      <span className="font-medium text-[#111111]">Dolo 650 Tablet</span>
                      <span className="ml-2 rounded-full border border-[#065F46]/20 bg-[#ECFDF5] px-1.5 py-0.5 text-[9px] font-semibold text-[#065F46]">
                        OTC
                      </span>
                      <div className="text-[11px] tabular-nums text-[#57534E]">
                        10 strip × ₹28.00
                      </div>
                    </div>
                    <span className="font-semibold tabular-nums text-[#111111]">₹280.00</span>
                  </div>

                  <div className="flex items-center justify-between py-2">
                    <div>
                      <span className="font-medium text-[#111111]">Electral ORS 21.8g</span>
                      <span className="ml-2 rounded-full border border-[#065F46]/20 bg-[#ECFDF5] px-1.5 py-0.5 text-[9px] font-semibold text-[#065F46]">
                        Sch K
                      </span>
                      <div className="text-[11px] tabular-nums text-[#57534E]">
                        6 sachet × ₹19.00
                      </div>
                    </div>
                    <span className="font-semibold tabular-nums text-[#111111]">₹114.00</span>
                  </div>
                </div>

                <div className="flex items-center justify-between border-t border-[#EAE5DD] pt-2.5 text-xs">
                  <span className="font-medium text-[#57534E]">PTR incl. 5% GST</span>
                  <span className="text-sm font-bold tabular-nums text-[#111111]">₹394.00</span>
                </div>
              </div>
            </div>
          </div>
        </section>

        {/* How It Works */}
        <section id="workflow" className="scroll-mt-20 border-t border-[#EAE5DD] py-14">
          <div className="mb-8 flex flex-wrap items-end justify-between gap-4">
            <div>
              <p className="text-[11px] font-semibold uppercase tracking-wider text-[#EA580C]">
                Workflow
              </p>
              <h2 className="mt-1 text-2xl font-bold tracking-tight text-[#111111]">
                From spoken counter request to locked order slip
              </h2>
            </div>
          </div>

          <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
            {WORKFLOW_STEPS.map(({ step, title, detail, icon: Icon }) => (
              <div key={step} className="vo-card flex flex-col gap-3 p-5">
                <div className="flex items-center justify-between">
                  <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-[#FFF4EC] text-[#EA580C]">
                    <Icon className="h-4 w-4" />
                  </div>
                  <span className="font-mono text-xs font-semibold text-[#57534E]">
                    {step}
                  </span>
                </div>
                <div>
                  <h3 className="text-sm font-semibold text-[#111111]">{title}</h3>
                  <p className="mt-1.5 text-xs leading-relaxed text-[#57534E]">{detail}</p>
                </div>
              </div>
            ))}
          </div>
        </section>

        {/* Domain & Compliance Grid */}
        <section id="compliance" className="scroll-mt-20 border-t border-[#EAE5DD] py-14">
          <div className="mb-8">
            <p className="text-[11px] font-semibold uppercase tracking-wider text-[#EA580C]">
              Domain & Compliance
            </p>
            <h2 className="mt-1 text-2xl font-bold tracking-tight text-[#111111]">
              Deterministic guardrails before any order commits
            </h2>
          </div>

          <div className="grid gap-4 md:grid-cols-2">
            <div className="vo-card p-5 space-y-3">
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-2.5">
                  <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-[#ECFDF5] text-[#065F46]">
                    <CheckCircle2 className="h-4 w-4" />
                  </div>
                  <h3 className="text-sm font-semibold text-[#111111]">
                    29 B2B Pharma SKUs
                  </h3>
                </div>
                <span className="rounded-full border border-[#065F46]/20 bg-[#ECFDF5] px-2.5 py-0.5 text-[10px] font-semibold text-[#065F46]">
                  OTC / Sch K
                </span>
              </div>
              <p className="text-xs leading-relaxed text-[#57534E]">
                Enforces exact unit types — strip vs box, sachet, and bottle — with live PostgreSQL batch numbers, expiry dates, and PTR pricing.
              </p>
            </div>

            <div className="vo-card p-5 space-y-3">
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-2.5">
                  <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-[#FFFBEB] text-[#92400E]">
                    <FileCheck2 className="h-4 w-4" />
                  </div>
                  <h3 className="text-sm font-semibold text-[#111111]">
                    Form 20B / 21B Syrup Gate
                  </h3>
                </div>
                <span className="rounded-full border border-[#92400E]/20 bg-[#FFFBEB] px-2.5 py-0.5 text-[10px] font-semibold text-[#92400E]">
                  Form 20B/21B Check
                </span>
              </div>
              <p className="text-xs leading-relaxed text-[#57534E]">
                Checks chemist drug license validity against G.S.R. 477(E) (effective 15 June 2026) before allowing licensed syrup lines into the draft.
              </p>
            </div>

            <div className="vo-card p-5 space-y-3">
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-2.5">
                  <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-[#FEF2F2] text-[#991B1B]">
                    <ShieldAlert className="h-4 w-4" />
                  </div>
                  <h3 className="text-sm font-semibold text-[#111111]">
                    Schedule H / H1 Hard Stop
                  </h3>
                </div>
                <span className="rounded-full border border-[#991B1B]/20 bg-[#FEF2F2] px-2.5 py-0.5 text-[10px] font-semibold text-[#991B1B]">
                  Schedule H / H1 — Rx
                </span>
              </div>
              <p className="text-xs leading-relaxed text-[#57534E]">
                Enforces no-substitution under Rule 65(11-A). Prescription-only items are blocked from AI checkout and escalated straight to the Pharmacist Review queue.
              </p>
            </div>

            <div className="vo-card p-5 space-y-3">
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-2.5">
                  <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-[#FFF4EC] text-[#EA580C]">
                    <Activity className="h-4 w-4" />
                  </div>
                  <h3 className="text-sm font-semibold text-[#111111]">
                    Multi-Provider Resilience
                  </h3>
                </div>
                <span className="rounded-full border border-[#EAE5DD] bg-[#FAF8F5] px-2.5 py-0.5 text-[10px] font-semibold text-[#57534E]">
                  Traced OTel
                </span>
              </div>
              <p className="text-xs leading-relaxed text-[#57534E]">
                Automatic Groq to Gemini to Sarvam failover keeps calls moving during rate limits or provider hiccups, with per-turn OpenTelemetry traces.
              </p>
            </div>
          </div>
        </section>

        {/* Multilingual Showcase */}
        <section id="languages" className="scroll-mt-20 border-t border-[#EAE5DD] py-14">
          <div className="mb-8 flex flex-wrap items-end justify-between gap-4">
            <div>
              <p className="text-[11px] font-semibold uppercase tracking-wider text-[#EA580C]">
                Languages
              </p>
              <h2 className="mt-1 text-2xl font-bold tracking-tight text-[#111111]">
                Built for natural counter code-mixing
              </h2>
            </div>

            <div className="inline-flex rounded-xl border border-[#EAE5DD] bg-white p-1">
              {(["tenglish", "hinglish", "english"] as LangTab[]).map((langKey) => (
                <button
                  key={langKey}
                  type="button"
                  onClick={() => setActiveLang(langKey)}
                  className={`rounded-lg px-3.5 py-1.5 text-xs font-semibold transition ${
                    activeLang === langKey
                      ? "bg-[#111111] text-white"
                      : "text-[#57534E] hover:text-[#111111]"
                  }`}
                >
                  {LANGUAGE_EXCHANGES[langKey].label}
                </button>
              ))}
            </div>
          </div>

          <div className="vo-card overflow-hidden">
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[#EAE5DD] bg-[#FAF8F5] px-5 py-3">
              <div className="flex items-center gap-2 text-xs">
                <Languages className="h-4 w-4 text-[#EA580C]" />
                <span className="font-semibold text-[#111111]">
                  {currentExchange.chemistName}
                </span>
                <span className="text-[#57534E]">· {currentExchange.scriptHint}</span>
              </div>
              <span className="rounded-full border border-[#065F46]/20 bg-[#ECFDF5] px-2.5 py-0.5 text-[10px] font-semibold text-[#065F46]">
                {currentExchange.dlBadge}
              </span>
            </div>

            <div className="space-y-3 p-5">
              {currentExchange.turns.map((turn, idx) => (
                <div
                  key={`${activeLang}-${idx}`}
                  className={`flex flex-col ${
                    turn.speaker === "Chemist" ? "items-end" : "items-start"
                  }`}
                >
                  <div
                    className={`max-w-[85%] rounded-2xl px-4 py-2.5 text-xs leading-relaxed sm:text-sm ${
                      turn.speaker === "Chemist"
                        ? "border border-[#FED7AA] bg-[#FFF4EC] text-[#111111]"
                        : "border border-[#EAE5DD] bg-white text-[#111111]"
                    }`}
                  >
                    <span className="mb-0.5 block text-[10px] font-semibold uppercase tracking-wider text-[#57534E]">
                      {turn.speaker}
                    </span>
                    {turn.text}
                  </div>
                  {turn.note && (
                    <span className="mt-1 inline-flex items-center gap-1 px-1 text-[10px] font-medium text-[#57534E]">
                      <MessageSquareText className="h-3 w-3 text-[#EA580C]" />
                      {turn.note}
                    </span>
                  )}
                </div>
              ))}
            </div>
          </div>
        </section>
      </main>

      {/* Footer / Bottom CTA */}
      <footer className="border-t border-[#EAE5DD] bg-white">
        <div className="mx-auto flex max-w-6xl flex-wrap items-center justify-between gap-4 px-4 py-8 sm:px-6">
          <div>
            <div className="text-sm font-bold text-[#111111]">VoiceOrder Pharma</div>
            <p className="mt-0.5 text-xs text-[#57534E]">
              Open the Live Chemist Desk or review queued escalations in Pharmacist & Ops.
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2.5">
            <button
              type="button"
              onClick={() => onNavigate("/ops")}
              className="rounded-xl border border-[#EAE5DD] bg-white px-4 py-2 text-xs font-semibold text-[#111111] transition hover:border-[#D6CFC4]"
            >
              Pharmacist & Ops
            </button>
            <button
              type="button"
              onClick={() => onNavigate("/desk")}
              className="inline-flex items-center gap-1.5 rounded-xl bg-[#EA580C] px-4 py-2 text-xs font-semibold text-white transition hover:bg-[#C2410C]"
            >
              Open Live Desk
              <ArrowRight className="h-3.5 w-3.5" />
            </button>
          </div>
        </div>
      </footer>
    </div>
  );
}
