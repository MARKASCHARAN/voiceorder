import { useCallback, useEffect, useState } from "react";
import { Activity, Bug, ExternalLink, LayoutDashboard, PhoneCall } from "lucide-react";
import { CallerView } from "./components/CallerView";
import { DashboardView } from "./components/DashboardView";
import { LandingPage } from "./components/LandingPage";
import { fetchDashboardOverview } from "./api/client";
import { getHeaderLineState } from "./utils/formatters";

type RoutePath = "/" | "/desk" | "/ops";

function parseRoutePath(pathname: string): RoutePath {
  const cleaned = pathname.replace(/\/+$/, "") || "/";
  if (cleaned === "/desk") return "/desk";
  if (cleaned === "/ops") return "/ops";
  return "/";
}

export default function App() {
  const [route, setRoute] = useState<RoutePath>(() =>
    typeof window !== "undefined" ? parseRoutePath(window.location.pathname) : "/"
  );
  const [selectedCallId, setSelectedCallId] = useState<string | null>(null);
  const [activeCallStatus, setActiveCallStatus] = useState<string | null>(null);
  const [attentionCount, setAttentionCount] = useState<number>(0);
  const [inspectorMode, setInspectorMode] = useState<boolean>(false);
  const [phoenixUrl, setPhoenixUrl] = useState<string>("http://localhost:6006/");

  const navigate = useCallback((nextPath: RoutePath) => {
    if (typeof window !== "undefined" && window.location.pathname !== nextPath) {
      window.history.pushState({}, "", nextPath);
    }
    setRoute(nextPath);
    if (typeof window !== "undefined") {
      window.scrollTo({ top: 0, behavior: "auto" });
    }
  }, []);

  useEffect(() => {
    const onPopState = () => {
      setRoute(parseRoutePath(window.location.pathname));
    };
    window.addEventListener("popstate", onPopState);
    return () => window.removeEventListener("popstate", onPopState);
  }, []);

  useEffect(() => {
    if (route === "/") return;
    let mounted = true;
    async function pollAttention() {
      try {
        const data = await fetchDashboardOverview();
        if (mounted) {
          setAttentionCount(data.kpis.needs_attention + data.kpis.pending_callbacks);
          if (data.phoenix_url) setPhoenixUrl(data.phoenix_url);
        }
      } catch {
        // Ignore transient poll errors
      }
    }
    pollAttention();
    const id = window.setInterval(pollAttention, 4000);
    return () => {
      mounted = false;
      window.clearInterval(id);
    };
  }, [route]);

  if (route === "/") {
    return <LandingPage onNavigate={navigate} />;
  }

  const lineState = getHeaderLineState(activeCallStatus);

  return (
    <div className="min-h-screen bg-[#FAF8F5] text-[#111111]">
      <header className="sticky top-0 z-30 border-b border-[#EAE5DD] bg-white/95 backdrop-blur">
        <div className="mx-auto flex max-w-7xl flex-wrap items-center justify-between gap-3 px-4 py-3 sm:px-6">
          <div className="flex items-center gap-3">
            <button
              type="button"
              onClick={() => navigate("/")}
              className="group flex items-center gap-3 text-left focus:outline-none"
              title="Back to VoiceOrder Pharma overview"
            >
              <div className="flex h-10 w-10 items-center justify-center rounded-xl bg-[#EA580C] shadow-sm transition group-hover:bg-[#C2410C]">
                <Activity className="h-5 w-5 text-white" />
              </div>
              <div>
                <div className="flex flex-wrap items-center gap-2">
                  <span className="text-base font-bold tracking-tight text-[#111111] group-hover:text-[#EA580C] transition">
                    VoiceOrder Pharma
                  </span>
                  <span
                    className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-[10px] font-semibold ${lineState.pillCls}`}
                  >
                    <span className={`h-1.5 w-1.5 rounded-full ${lineState.dotCls}`} />
                    {lineState.label}
                  </span>
                </div>
                <p className="text-xs text-[#57534E]">
                  B2B Chemist & OTC Order Desk · Telugu, Hinglish & English
                </p>
              </div>
            </button>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <nav className="flex rounded-xl border border-[#EAE5DD] bg-[#FAF8F5] p-1">
              <button
                type="button"
                onClick={() => navigate("/desk")}
                className={`flex items-center gap-2 rounded-lg px-3.5 py-1.5 text-sm font-medium transition ${
                  route === "/desk"
                    ? "bg-[#111111] text-white shadow-sm"
                    : "text-[#57534E] hover:text-[#111111]"
                }`}
              >
                <PhoneCall className="h-4 w-4" />
                Live Desk
              </button>
              <button
                type="button"
                onClick={() => navigate("/ops")}
                className={`flex items-center gap-2 rounded-lg px-3.5 py-1.5 text-sm font-medium transition ${
                  route === "/ops"
                    ? "bg-[#111111] text-white shadow-sm"
                    : "text-[#57534E] hover:text-[#111111]"
                }`}
              >
                <LayoutDashboard className="h-4 w-4" />
                Pharmacist & Ops
                {attentionCount > 0 && (
                  <span className="rounded-full bg-[#EA580C] px-1.5 py-0.5 text-[11px] font-bold leading-none text-white tabular-nums">
                    {attentionCount}
                  </span>
                )}
              </button>
            </nav>

            <button
              type="button"
              onClick={() => setInspectorMode((v) => !v)}
              title="Toggle AI telemetry, failover tags, tool trace pills, and Phoenix OTel link"
              className={`inline-flex items-center gap-1.5 rounded-xl border px-3 py-2 text-xs font-semibold transition ${
                inspectorMode
                  ? "border-[#FED7AA] bg-[#FFF4EC] text-[#C2410C]"
                  : "border-[#EAE5DD] bg-white text-[#57534E] hover:border-[#D6CFC4] hover:text-[#111111]"
              }`}
            >
              <Bug className="h-3.5 w-3.5" />
              Inspector Mode
            </button>

            {inspectorMode && (
              <a
                href={phoenixUrl}
                target="_blank"
                rel="noopener noreferrer"
                className="inline-flex items-center gap-1.5 rounded-xl border border-[#EAE5DD] bg-white px-3 py-2 text-xs font-medium text-[#57534E] transition hover:border-[#EA580C] hover:text-[#111111]"
              >
                Phoenix OTel
                <ExternalLink className="h-3.5 w-3.5" />
              </a>
            )}
          </div>
        </div>
      </header>

      <main className="mx-auto max-w-7xl px-4 py-5 sm:px-6">
        {route === "/desk" ? (
          <CallerView
            externalCallId={selectedCallId}
            onActiveCallIdChange={setSelectedCallId}
            onActiveCallStatusChange={setActiveCallStatus}
            inspectorMode={inspectorMode}
          />
        ) : (
          <DashboardView
            inspectorMode={inspectorMode}
            activeCallId={selectedCallId}
            onOpenCall={(callId) => {
              setSelectedCallId(callId);
              navigate("/desk");
            }}
          />
        )}
      </main>
    </div>
  );
}
