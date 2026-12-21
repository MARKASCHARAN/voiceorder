"""FastAPI application entrypoint wiring PostgreSQL, LangGraph checkpointer, OTel, and routes."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

from app.agent.graph import VoiceOrderGraphRunner
from app.agent.llm_router import MultiProviderLLMRouter
from app.api.rate_limit import InMemoryRateLimiter
from app.api.routes_calls import router as calls_router
from app.api.routes_dashboard import agent_router, router as dashboard_router
from app.api.ws_calls import CallWebSocketManager, ws_router
from app.config import get_settings
from app.db.pool import create_db_pool
from app.db.schema import ensure_schema
from app.db.seed import seed_database
from app.logging_setup import configure_logging, get_logger
from app.telephony.exotel_adapter import telephony_router
from app.telemetry_otel import init_telemetry

logger = get_logger(__name__)


def build_voice_http_client(settings) -> httpx.AsyncClient:
    """Create a pooled keep-alive AsyncClient for STT, TTS, and Exotel HTTP calls."""
    timeout = httpx.Timeout(settings.voice_http_timeout_seconds, connect=5.0)
    limits = httpx.Limits(
        max_connections=40,
        max_keepalive_connections=20,
        keepalive_expiry=60.0,
    )
    return httpx.AsyncClient(timeout=timeout, limits=limits)


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    configure_logging()
    init_telemetry(
        collector_endpoint=settings.phoenix_collector_endpoint,
        project_name=settings.phoenix_project_name,
        enabled=True,
    )

    pool = create_db_pool(
        settings.database_url,
        min_size=settings.db_pool_min_size,
        max_size=settings.db_pool_max_size,
    )
    await pool.open()
    await ensure_schema(pool)
    await seed_database(pool)

    checkpointer = AsyncPostgresSaver(pool)
    await checkpointer.setup()

    llm_router = MultiProviderLLMRouter(settings)
    graph_runner = VoiceOrderGraphRunner(
        pool=pool,
        router=llm_router,
        settings=settings,
        checkpointer=checkpointer,
    )

    app.state.settings = settings
    app.state.db_pool = pool
    app.state.checkpointer = checkpointer
    app.state.llm_router = llm_router
    app.state.graph_runner = graph_runner
    app.state.ws_manager = CallWebSocketManager()
    app.state.call_locks = {}
    app.state.voice_http_client = build_voice_http_client(settings)
    app.state.rate_limiter = InMemoryRateLimiter(
        max_per_ip_per_min=settings.rate_limit_per_ip_per_min,
        max_turns_per_session=settings.rate_limit_per_session_turns,
    )

    logger.info(
        "voiceorder_started",
        provider_order=settings.provider_order_list,
        phoenix_endpoint=settings.phoenix_collector_endpoint,
    )
    try:
        yield
    finally:
        await llm_router.aclose()
        await app.state.voice_http_client.aclose()
        await pool.close()
        logger.info("voiceorder_stopped")


app = FastAPI(
    title="VoiceOrder API",
    version="0.1.0",
    description="Standalone LangGraph multilingual AI wholesale ordering API",
    lifespan=lifespan,
)

_startup_settings = get_settings()

app.add_middleware(
    CORSMiddleware,
    allow_origins=_startup_settings.allowed_origins_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(calls_router)
app.include_router(dashboard_router)
app.include_router(agent_router)
app.include_router(ws_router)
app.include_router(telephony_router)


@app.get("/api/health", tags=["health"])
async def health_check(request: Request):
    pool = request.app.state.db_pool
    settings = request.app.state.settings
    llm_router: MultiProviderLLMRouter = request.app.state.llm_router

    async with pool.connection() as conn:
        await conn.execute("SELECT 1")

    return {
        "status": "ok",
        "database": "connected",
        "phoenix_url": settings.phoenix_public_url,
        "providers": llm_router.get_health_snapshot(),
    }

