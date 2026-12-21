# VoiceOrder Pharma — Multilingual Agentic AI B2B Chemist Order Desk

**VoiceOrder Pharma** is a Dockerized, multilingual AI voice ordering desk built for **B2B pharmaceutical distribution and retail chemist restocking** across **Telugu (Tenglish), Hindi / Hinglish, and Indian English**.

Instead of a rigid IVR tree or hardcoded state script, an autonomous **standalone LangGraph `StateGraph`** orchestrates tool calls, clarifies medicine strengths and pack units (`strip` vs. `box` / `sachet`), enforces Indian pharmaceutical compliance gates directly inside **PostgreSQL 17**, and escalates restricted prescription requests to a live **Pharmacist Review Queue**.

---

## Core Capabilities & Engineering Highlights

### 1. Indian Pharma Compliance Guardrails (Enforced in PostgreSQL Tools)
All pricing, stock locks, and regulatory blocks execute deterministically inside `backend/app/agent/tools.py` and PostgreSQL transactions—never trusting LLM memory:
- **Seeded Catalog (29 SKUs) & Licensed Chemists (3 Buyers):** 24 orderable OTC / Schedule K / Wellness / Device SKUs (`Dolo 650`, `Crocin Advance`, `Paracip 500`, `Saridon New`, `Disprin`, `Electral ORS`, `Glucon-D`, `Dettol`, `Savlon`, `Betadine`, `Volini`, `Moov`, `Vicks`, `Dr. Morepen MT-110 Thermometer`), 1 `LICENCED_SYRUP` demo SKU (`Paracetamol Oral Suspension 100ml`), and 4 restricted `SCHEDULE_H` / `SCHEDULE_H1` SKUs (`Amoxicillin 500mg`, `Pantoprazole 40mg`, `Azithromycin 500mg`, `Ciprofloxacin 500mg` with `Alprazolam` alias trigger).
- **Prescription-Only Hard Stop (`PRESCRIPTION_ONLY_HANDOFF_REQUIRED`):** `SCHEDULE_H` and `SCHEDULE_H1` items (`orderable_by_ai = FALSE`) cannot be added to drafts, never show PTR prices in search output, never claim to be inside the cart, and route immediately to the **Pharmacist Review Queue**.
- **Rule 65(11-A) No-Substitution Guard (`SUBSTITUTION_PROHIBITED_RULE_65_11A`):** `find_alternatives` blocks substitutes on any SKU with `allow_substitution = FALSE` or Rx category—even for the same molecule—while leaving OTC/Schedule K substitutes active (`Dettol 125ml` → `Savlon 100ml`).
- **Oral Syrup Form 20B/21B Gate (`G.S.R. 477(E)`, effective 15 June 2026):** `Paracetamol Oral Suspension 100ml` (`LICENCED_SYRUP`) succeeds only when the caller's `retailers.drug_license_status == 'VERIFIED'` (`Sri Lakshmi Medicals`, `Gupta Pharma & Chemists`) and blocks with `DRUG_LICENSE_REQUIRED` for expired licenses (`Metro Health Pharmacy`).
- **Call & Cart Isolation:** Composite `UNIQUE (id, call_id)` foreign keys, partial unique index `uniq_open_order_per_call`, non-superuser `FORCE ROW LEVEL SECURITY` (`voiceorder_rls` via `SET LOCAL`), optimistic `draft_version` / `readback_version` confirmation locking, `BIGINT` `paise` integer math, server-owned `idempotency_key` (`{call_id}:{order_id}:v{draft_version}`), and atomic `SELECT ... FOR UPDATE` stock decrements.

### 2. Hands-Free Browser Live Voice + Exotel PSTN Bridge
- **Browser Continuous Live Mode (`frontend/src/components/CallerView.tsx`):**
  - Default **Hands-Free** Web Audio VAD loop (`getUserMedia` with `echoCancellation`, `noiseSuppression`, `autoGainControl` + single warm `AudioContext` reused across turns), plus **Push-to-Talk** fallback.
  - Adaptive silence hang-time (`750 ms` for normal utterances, `1,000 ms` past 3 seconds), `< 400 ms` click/cough filtering, `300 ms` sustained higher-threshold anti-echo barge-in, `AbortController` + epoch cancellation to drop stale in-flight replies, and strict `MediaStreamTrack` cleanup on `End Call`.
  - **`600 ms` Pre-Cached Localized Filler Cue:** Plays cached Cartesia filler phrases (`"సరే అండి..."`, `"एक मिनट..."`, `"One sec..."`) when a turn takes over `600 ms`, canceling immediately when real audio arrives.
  - **Shared Phone-Line Web Audio Bus & Multi-Speaker Ambience:** Same-origin `/audio/call-center-ambience.mp3` (34s seamless loop of 6 mixed Indian desk speakers generated offline via `scripts/generate_call_center_ambience.py`) + TTS reply audio share one telephone warmth bus (`180 Hz` highpass → `3,600 Hz` lowpass → `DynamicsCompressorNode`) with dynamic speech ducking (`200 ms` ramp) and a persisted `0–15%` `Ambience` slider, strictly isolated from `MediaRecorder`.
- **Exotel PSTN AgentStream (`backend/app/telephony/exotel_adapter.py`):** Bidirectional 8 kHz / 16 kHz PCM WebSocket (`/ws/exotel/stream`), `EnergyVAD` (`backend/app/telephony/audio.py`), hold ringback tone, DTMF `0` pharmacist escape hatch, outbound Dial API, and webhook handoff status sync.

### 3. Speech, Multi-Provider LLM Router & Observability
- **STT (`backend/app/voice/stt.py`):** Sarvam `saaras:v4` in `codemix` mode with `language_code="unknown"` when auto-mirroring all 3 languages (`te-IN`, `hi-IN`, `en-IN`), MIME normalization for browser uploads, and `60s` cached round-robin pharma `keyterms`.
- **TTS (`backend/app/voice/tts.py`, `backend/app/voice/cartesia.py`):** Cartesia Sonic 3.6 (`sonic-3.6`) with dynamic Indian voice discovery (`GET /api/agent/cartesia-voices`, supporting `te-IN`, `hi-IN`, and curated `en-IN` Indian English voices) and browser `speechSynthesis` fallback.
- **LLM Fallback Router (`backend/app/agent/llm_router.py`):** Calls OpenAI-compatible SDK clients across **Groq (`openai/gpt-oss-20b`) → Gemini (`gemini-3.5-flash-lite`) → Sarvam (`sarvam-105b-conversations`)** with circuit-breaker cooldowns, Harmony `<|channel|>` 400 retry, `prompt_tokens_details.cached_tokens` parsing, byte-stable leading `SYSTEM_PROMPT` (`prompts.py`) with live DB state in the trailing turn message, and concurrent read-only tool execution via `asyncio.gather()`.
- **Observability:** Arize Phoenix (`arizephoenix/phoenix:latest`) via OTLP HTTP (`/v1/traces`) + OpenInference spans (high-frequency polling endpoints excluded) + structured `structlog` JSON logs.

### 4. Product UI (`Live Desk` + `Pharmacist & Ops`)
- **Inspector Mode Toggle:** Clean clinical UI by default; flipping **`Inspector Mode`** ON reveals LLM failover tags, tool trace pills, STT/Agent/TTS/Total millisecond breakdowns, and the Phoenix OTel link.
- **Co-Pilot Draft & Smart Catalogue:** Chemist `Form 20B/21B` license badge, masked phones with reveal toggle, sticky Active Call Strip with waveform/timer/`End Call`, inline `− / +` draft steppers (`POST /api/calls/{call_id}/draft-item`), searchable catalogue (`All`, `OTC`, `Low Stock`, `Rx Restricted`) with `+ Add`, and review locking during `human_review`.
- **Pharmacist & Ops Console (`DashboardView.tsx`, `AgentVoiceSettingsCard.tsx`, `WhatsAppSlipModal.tsx`):** IST KPIs (`Today's Order Value`, `Confirmed Orders`, `Pharmacist Queue`, `Pending Callbacks`), tagged **Pharmacist Review Queue**, **Missed Demand Today** (0-match searches), **WhatsApp Order Slip Preview Modal** (`PTR incl. 5% GST` + `wa.me`), `After-Hours Mode` toggle, and Chemist Language & License directory.

---

## Architecture

```mermaid
flowchart LR
    UI["React + Vite + Web Audio UI (:3000)"] -->|"/api & /ws via Nginx"| API["FastAPI Backend (:8000)"]
    Exotel["Exotel AgentStream (exotel_adapter.py)"] -.->|"8k/16kHz PCM WS"| API
    API -->|"saaras:v4 (codemix + keyterms)"| STT["Sarvam STT"]
    API -->|"sonic-3.6 (en-IN/hi-IN/te-IN)"| TTS["Cartesia TTS"]
    API -->|"thread_id = call_id"| LG["Standalone LangGraph StateGraph"]
    LG -->|"OpenAI SDK + Circuit Breaker"| Router["Groq -> Gemini -> Sarvam"]
    LG -->|"RLS + SELECT FOR UPDATE Tools"| DB[("PostgreSQL 17 (:5432)")]
    LG -->|"AsyncPostgresSaver"| DB
    API -->|"OTLP HTTP /v1/traces"| Phoenix["Arize Phoenix (:6006)"]
    Phoenix -->|"Storage"| DB
```

---

## Quick Start (Docker Compose — 4 Containers)

1. **Create `.env` from `.env.example`** (set `GROQ_API_KEY`, `GEMINI_API_KEY`, `SARVAM_API_KEY`, `CARTESIA_API_KEY`, and optionally Exotel credentials; leave any LLM provider blank to skip it in the fallback chain):
   ```bash
   cp .env.example .env
   ```

2. **Build and start all 4 containers (`postgres`, `phoenix`, `backend`, `frontend`):**
   ```bash
   docker compose up -d --build --wait
   ```

3. **Open the web apps:**
   - **VoiceOrder Pharma (`Live Desk` + `Pharmacist & Ops`):** [http://localhost:3000](http://localhost:3000)
   - **FastAPI OpenAPI Docs:** [http://localhost:8000/docs](http://localhost:8000/docs)
   - **Arize Phoenix Traces UI:** [http://localhost:6006](http://localhost:6006)

*(Optional: run `./scripts/start_tunnel.sh` to expose `localhost:8000` over HTTPS/WSS for Exotel PSTN testing, or run `scripts/generate_call_center_ambience.py` if regenerating `frontend/public/audio/call-center-ambience.mp3`.)*

---

## Repository Structure

```text
voiceorder/
├── backend/
│   ├── app/
│   │   ├── agent/          # Standalone LangGraph graph, multi-provider LLM router, pharma prompts & DB tools
│   │   ├── api/            # FastAPI routers (calls, co-pilot cart, dashboard, agent settings, WS, rate limit)
│   │   ├── db/             # Async psycopg pool + RLS scopes, schema migrations, 29-SKU pharma & chemist seed
│   │   ├── telephony/      # Exotel AgentStream PCM WS bridge & EnergyVAD
│   │   ├── voice/          # Sarvam saaras:v4 STT & Cartesia sonic-3.6 TTS
│   │   └── main.py         # App lifespan, Phoenix OTel wiring, static routers
│   └── tests/              # Integration & unit test suite (29 pytest cases)
├── frontend/
│   ├── public/audio/       # Seamless multi-speaker call-center ambience MP3 loop
│   └── src/components/     # CallerView (Live Desk), DashboardView (Pharmacist & Ops), AgentVoiceSettingsCard, WhatsAppSlipModal
├── infra/postgres/         # Postgres container initialization script
├── scripts/                # Tunnel launcher & offline ambience mixer
├── docker-compose.yml
└── .env.example
```

---

## Running Tests & Frontend Build

With PostgreSQL running (`docker compose up -d postgres`):

```bash
# Backend integration & unit tests (pytest)
cd backend
.venv/bin/pytest -v

# Frontend production typecheck & Vite bundle
cd ../frontend
npm run build
```
