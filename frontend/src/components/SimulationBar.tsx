import { AlertTriangle, PhoneOff, Zap } from "lucide-react";
import type { SimFlags } from "../types/voiceorder";

interface Props {
  flags: SimFlags;
  disabled: boolean;
  onToggle: (key: keyof SimFlags, nextValue: boolean) => void;
}

export function SimulationBar({ flags, disabled, onToggle }: Props) {
  const switches: Array<{
    key: keyof SimFlags;
    label: string;
    hint: string;
    icon: typeof Zap;
    activeClass: string;
  }> = [
    {
      key: "force_groq_429",
      label: "Force Groq 429 Fallback",
      hint: "Tests Groq -> Gemini -> Sarvam failover",
      icon: Zap,
      activeClass: "border-[#FED7AA] bg-[#FFF4EC] text-[#C2410C]",
    },
    {
      key: "simulate_outage",
      label: "Simulate Inventory Outage",
      hint: "Forces DB outage + bounded retry",
      icon: AlertTriangle,
      activeClass: "border-rose-300 bg-rose-50 text-rose-800",
    },
    {
      key: "simulate_unanswered",
      label: "Simulate Shopkeeper Unanswered",
      hint: "Auto-triggers callback after handoff",
      icon: PhoneOff,
      activeClass: "border-amber-300 bg-amber-50 text-amber-800",
    },
  ];

  return (
    <div className="vo-subcard p-3.5">
      <div className="mb-2 flex items-center justify-between">
        <span className="text-xs font-semibold uppercase tracking-wider text-[#57534E]">
          Fault-Injection Controls
        </span>
        <span className="text-[11px] text-[#57534E]">Live runtime toggles</span>
      </div>
      <div className="grid gap-2 sm:grid-cols-3">
        {switches.map(({ key, label, hint, icon: Icon, activeClass }) => {
          const active = Boolean(flags[key]);
          return (
            <button
              key={key}
              type="button"
              disabled={disabled}
              onClick={() => onToggle(key, !active)}
              className={`flex items-start gap-2.5 rounded-lg border px-3 py-2 text-left transition ${
                active
                  ? activeClass
                  : "border-[#EAE5DD] bg-white text-[#111111] hover:border-[#D6CFC4]"
              } disabled:cursor-not-allowed disabled:opacity-50`}
            >
              <Icon className="mt-0.5 h-4 w-4 shrink-0" />
              <div className="min-w-0">
                <div className="flex items-center gap-1.5 text-xs font-semibold">
                  <span className="truncate">{label}</span>
                  <span
                    className={`inline-block h-2 w-2 rounded-full ${
                      active ? "bg-current animate-pulse" : "bg-stone-300"
                    }`}
                  />
                </div>
                <p className="mt-0.5 text-[11px] text-[#57534E]">{hint}</p>
              </div>
            </button>
          );
        })}
      </div>
    </div>
  );
}
