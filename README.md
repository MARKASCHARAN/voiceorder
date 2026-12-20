# VoiceOrder — Multilingual Agentic AI Wholesale Ordering Hotline

VoiceOrder lets small retail / kirana store owners call in and speak naturally in **Hindi, Hinglish, Telugu, or English** to place wholesale FMCG orders without installing an app.

Instead of a brittle IVR tree or regex intent router, VoiceOrder uses a **standalone LangGraph `StateGraph`** backed by **PostgreSQL 17** (`AsyncPostgresSaver` + `SELECT ... FOR UPDATE` transactions), a **multi-provider LLM fallback router (`groq` → `gemini` → `sarvam`)**, **Sarvam `saaras:v4` / `bulbul:v4-flash`** voice synthesis, and **Arize Phoenix** OpenTelemetry/OpenInference observability.

---

## Why Standalone LangGraph + Authoritative Tools Beats Both IVRs & Unguarded Bots

- **Vs. Rigid IVRs / Hardcoded Dialog Scripts:** Retailers speak code-mixed, multi-item, self-correcting sentences (*"2 Surf Excel 1kg aur 3 Tata Salt bhej do... wait make Surf Excel 4"*). Standalone `langgraph` lets the agent decide autonomously when to run parallel `search_catalogue` queries, clarify ambiguous variants (`Surf Excel 500g` vs `1kg`), suggest substitutes when stock is low (`Fortune Sunlite` stock = 2, `Saffola Gold` = 0 -> `Freedom`), or escalate to a human.
- **Vs. Unguarded LLM Bots:** All business-safety invariants live inside the **PostgreSQL tool layer**, never in LLM memory:
  - Monetary math uses integer **`BIGINT` `paise`** only.
  - Draft edits upsert `(order_id, product_id)` (`UNIQUE` constraint) and reset `awaiting_confirmation` back to `draft`.
  - Confirmation requires explicit verbal approval, prior readback, an `idempotency_key` (`UNIQUE`), and **`SELECT ... FOR UPDATE`** row locks to prevent overselling under concurrency.
  - Human handoff moves the draft to `human_review` (never auto-confirmed) and stays pending until the dashboard confirms **Accept Call** or **Mark Unanswered**.

---

## Architecture

```mermaid
flowchart LR
    UI["React + Tailwind UI (:3000)"] -->|"/api & /ws via Nginx"| API["FastAPI Backend (:8000)"]
    Exotel["Exotel AgentStream (app/telephony/exotel_adapter.py)"] -.->|"8kHz 16-bit PCM WS"| API
    API -->|"saaras:v4 (codemix + keyterms)"| STT["Sarvam STT"]
    API -->|"bulbul:v4-flash / speechSynthesis"| TTS["Sarvam / Browser TTS"]
    API -->|"thread_id = call_id"| LG["Standalone LangGraph StateGraph"]
    LG -->|"OpenAI SDK"| Router["LLM Router: Groq -> Gemini -> Sarvam"]
    LG -->|"9 Authoritative Tools"| DB[("PostgreSQL 17 (:5432)")]
    LG -->|"AsyncPostgresSaver"| DB
    API -->|"OTLP HTTP /v1/traces"| Phoenix["Arize Phoenix (:6006)"]
    Phoenix -->|"Storage"| DB
```

---

## Quick Start (Docker Compose — 4 Containers)

1. **Create `.env` from `.env.example`** (add your `GROQ_API_KEY`, `GEMINI_API_KEY`, and `SARVAM_API_KEY`; leave any provider blank to test automatic skip/fallback):
   ```bash
   cp .env.example .env
   ```

2. **Start all 4 containers (`postgres`, `phoenix`, `backend`, `frontend`):**
   ```bash
   docker compose up --build -d
   ```

3. **Open the interfaces:**
   - **VoiceOrder App (Caller Simulator + Wholesaler Dashboard):** [http://localhost:3000](http://localhost:3000)
   - **FastAPI OpenAPI Docs:** [http://localhost:8000/docs](http://localhost:8000/docs)
   - **Arize Phoenix Traces & Waterfall UI:** [http://localhost:6006](http://localhost:6006)

---

## Why Arize Phoenix Over Langfuse / Opik for Local Docker Error Analysis

- **Lightweight Footprint on 8 GB RAM M2:** `arizephoenix/phoenix:latest` runs as a single `linux/arm64` container (~0.5–0.8 GiB RAM) sharing the existing `postgres` container, vs. Langfuse requiring ClickHouse, MinIO, Redis, and worker containers (~1.8–3.7 GiB).
- **OpenTelemetry & OpenInference Native:** Direct OTLP HTTP (`/v1/traces`) export with `AGENT`, `CHAIN`, `LLM`, and `TOOL` spans—without double-instrumenting LangChain/OpenAI wrappers so token counts and Groq→Gemini→Sarvam fallback spans remain accurate.
- **License Note:** Arize Phoenix is source-available under the **Elastic License 2.0 (ELv2)** and free to self-host.

---

## Trade-offs & Scaling to 1,000 Concurrent Callers

- **Browser-First vs. PSTN:** Browser `MediaRecorder` (auto-stopped at 28s under Sarvam's 30s REST limit) allows immediate live review without Indian ExoPhone KYC blockers. The isolated `backend/app/telephony/exotel_adapter.py` defines the exact Exotel AgentStream 8 kHz 16-bit PCM WebSocket + `Connect` applet webhook boundary for PSTN rollout.
- **Scaling to 1,000 Concurrent Callers:**
  1. Swap in-memory IP/session rate limiting (`app/api/rate_limit.py`) and provider cooldown state (`llm_router.py`) for **Redis** atomic counters/circuit state across multiple Uvicorn/Kubernetes replicas.
  2. Put **PgBouncer** (transaction pooling) in front of PostgreSQL 17 with `prepare_threshold=0` (already enabled on our `psycopg` pool).
  3. Upgrade Sarvam STT/TTS from synchronous REST clips to streaming WebSocket transport (`wss://api.sarvam.ai/...`) with barge-in support.

---

## Running Automated Tests (`pytest`)

Ensure PostgreSQL is running (e.g. `docker compose up -d postgres`), then run:

```bash
cd backend
uv venv .venv && source .venv/bin/activate
uv pip install -e ".[dev]"
pytest -v
```

