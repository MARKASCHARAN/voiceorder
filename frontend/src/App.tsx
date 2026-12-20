import { useState } from "react";
import { Activity, ExternalLink, LayoutDashboard, Phone } from "lucide-react";
import { CallerView } from "./components/CallerView";
import { DashboardView } from "./components/DashboardView";

export function App() {
  const [activeTab, setActiveTab] = useState<"caller" | "dashboard">("caller");
  const [attentionCount, setAttentionCount] = useState<number>(0);
  const [activeCallId, setActiveCallId] = useState<string | null>(null);
  const [selectedCallId, setSelectedCallId] = useState<string | null>(null);

  function handleSelectCallFromDashboard(callId: string) {
    setSelectedCallId(callId);
    setActiveTab("caller");
  }

  return (
    <div className="min-h-screen bg-[#FAF8F5] text-[#111111]">
      <header className="sticky top-0 z-30 border-b border-[#EAE5DD] bg-white/95 backdrop-blur-md">
        <div className="mx-auto flex max-w-7xl flex-wrap items-center justify-between gap-3 px-4 py-3 sm:px-6">
          <div className="flex items-center gap-3">
            <div className="flex h-10 w-10 items-center justify-center rounded-xl bg-[#EA580C] text-white shadow-sm">
              <Activity className="h-5 w-5 stroke-[2.4]" />
            </div>
            <div>
              <div className="flex items-center gap-2">
                <h1 className="text-base font-bold tracking-tight text-[#111111]">VoiceOrder</h1>
                <span className="rounded-full border border-[#FED7AA] bg-[#FFF4EC] px-2.5 py-0.5 text-[10px] font-semibold tracking-wide text-[#C2410C]">
                  TELUGU · HINDI · ENGLISH
                </span>
              </div>
              <p className="text-[11px] text-[#57534E]">
                Autonomous AI Wholesale Order Desk · Exotel PSTN · LangGraph · Groq / Gemini / Sarvam
              </p>
            </div>
          </div>

          <div className="flex items-center gap-2.5">
            <nav className="flex rounded-xl border border-[#EAE5DD] bg-[#FAF8F5] p-1">
              <button
                type="button"
                onClick={() => setActiveTab("caller")}
                className={`inline-flex items-center gap-1.5 rounded-lg px-3.5 py-1.5 text-xs font-semibold transition ${
                  activeTab === "caller"
                    ? "bg-[#111111] text-white shadow-sm"
                    : "text-[#57534E] hover:bg-white hover:text-[#111111]"
                }`}
              >
                <Phone className="h-3.5 w-3.5" />
                Live Call Console
              </button>
              <button
                type="button"
                onClick={() => setActiveTab("dashboard")}
                className={`inline-flex items-center gap-1.5 rounded-lg px-3.5 py-1.5 text-xs font-semibold transition ${
                  activeTab === "dashboard"
                    ? "bg-[#EA580C] text-white shadow-sm"
                    : "text-[#57534E] hover:bg-white hover:text-[#111111]"
                }`}
              >
                <LayoutDashboard className="h-3.5 w-3.5" />
                Wholesaler Dashboard
                {attentionCount > 0 && (
                  <span
                    className={`ml-1 rounded-full px-1.5 py-0.2 text-[10px] font-bold ${
                      activeTab === "dashboard"
                        ? "bg-white text-[#EA580C]"
                        : "bg-[#FFF4EC] text-[#C2410C] ring-1 ring-[#FED7AA]"
                    }`}
                  >
                    {attentionCount}
                  </span>
                )}
              </button>
            </nav>

            <a
              href="http://localhost:6006"
              target="_blank"
              rel="noreferrer"
              className="hidden items-center gap-1.5 rounded-xl border border-[#EAE5DD] bg-white px-3 py-2 text-xs font-medium text-[#57534E] transition hover:border-[#EA580C] hover:text-[#111111] sm:inline-flex"
            >
              Phoenix OTel
              <ExternalLink className="h-3 w-3 text-[#EA580C]" />
            </a>
          </div>
        </div>
      </header>

      <main className="mx-auto max-w-7xl px-4 py-6 sm:px-6">
        <div className={activeTab === "caller" ? "block" : "hidden"}>
          <CallerView
            externalCallId={selectedCallId}
            onActiveCallIdChange={setActiveCallId}
          />
        </div>
        <div className={activeTab === "dashboard" ? "block" : "hidden"}>
          <DashboardView
            activeCallId={activeCallId}
            onSelectCall={handleSelectCallFromDashboard}
            onAttentionCountChange={setAttentionCount}
          />
        </div>
      </main>
    </div>
  );
}

export default App;
