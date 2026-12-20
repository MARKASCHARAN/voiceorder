"""End-to-end LangGraph, human handoff, outage simulation, and STT escalation tests."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

from app.agent.graph import VoiceOrderGraphRunner
from app.agent.llm_router import MultiProviderLLMRouter
from app.agent.tools import ToolContext, confirm_order, request_human_handoff, update_draft_item, search_catalogue
from app.api.rate_limit import InMemoryRateLimiter
from app.api.routes_calls import router as calls_router
from app.api.routes_dashboard import router as dashboard_router
from app.api.ws_calls import CallWebSocketManager


class _ScriptedClient:
    def __init__(self, handler):
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=handler))


@pytest.mark.asyncio
async def test_human_handoff_leaves_order_in_human_review_and_dashboard_controls_state(
    db_pool, active_call_id, test_settings
):
    ctx = ToolContext(pool=db_pool, call_id=active_call_id)
    surf = await search_catalogue(ctx, "surf excel 1kg")
    await update_draft_item(ctx, surf["matches"][0]["product_id"], 2)

    handoff = await request_human_handoff(
        ctx,
        reason="price_dispute",
        summary="Retailer asking for bulk discount on Surf Excel 1kg",
    )
    assert handoff["ok"] is True
    assert handoff["handoff_status"] == "handoff_requested"
    assert handoff["connected"] is False
    assert handoff["order_status"] == "human_review"

    # Confirming an order while in human_review must be blocked
    blocked = await confirm_order(ctx, explicit_customer_confirmed=True, idempotency_key="handoff-blocked-1")
    assert blocked["ok"] is False
    assert blocked["error"] == "order_in_human_review"

    # Build lightweight test FastAPI app wired to the same pool to verify Accept / Mark Unanswered
    app = FastAPI()
    app.include_router(calls_router)
    app.include_router(dashboard_router)
    app.state.db_pool = db_pool
    app.state.settings = test_settings
    app.state.llm_router = MultiProviderLLMRouter(test_settings, clients={})
    app.state.ws_manager = CallWebSocketManager()
    app.state.rate_limiter = InMemoryRateLimiter()

    with TestClient(app) as client:
        ov = client.get("/api/dashboard/overview").json()
        assert any(h["call_id"] == str(active_call_id) for h in ov["handoff_queue"])

        acc = client.post(f"/api/dashboard/handoffs/{active_call_id}/accept")
        assert acc.status_code == 200
        assert acc.json()["session"]["status"] == "human_connected"

        unans = client.post(f"/api/dashboard/handoffs/{active_call_id}/unanswered")
        assert unans.status_code == 200
        assert unans.json()["session"]["status"] == "no_answer"


@pytest.mark.asyncio
async def test_outage_simulation_fails_gracefully_in_langgraph_without_crashing(
    db_pool, active_call_id, test_settings
):
    call_step = 0

    async def scripted_llm(**kwargs):
        nonlocal call_step
        call_step += 1
        if call_step == 1:
            tc = SimpleNamespace(
                id="tc_outage_1",
                function=SimpleNamespace(
                    name="search_catalogue",
                    arguments=json.dumps({"query": "surf excel"}),
                ),
            )
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content=None, tool_calls=[tc]))],
                usage=SimpleNamespace(prompt_tokens=30, completion_tokens=15, total_tokens=45),
            )
        # Model reads inventory_outage error and apologizes honestly without guessing prices/stock
        last_tool_msg = kwargs["messages"][-1]
        tool_payload = json.loads(last_tool_msg["content"])
        assert tool_payload["error"] == "inventory_outage"
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(
                        content="माफ़ कीजिए, अभी स्टॉक सिस्टम उपलब्ध नहीं है। क्या मैं आपको दुकानदार से जोड़ दूँ?",
                        tool_calls=None,
                    )
                )
            ],
            usage=SimpleNamespace(prompt_tokens=40, completion_tokens=20, total_tokens=60),
        )

    router = MultiProviderLLMRouter(
        test_settings,
        clients={"groq": _ScriptedClient(scripted_llm)},
    )
    runner = VoiceOrderGraphRunner(
        pool=db_pool,
        router=router,
        settings=test_settings,
        checkpointer=None,
    )

    turn = await runner.run_turn(
        call_id=str(active_call_id),
        user_text="2 Surf Excel bhej do",
        simulate_outage=True,
    )
    assert "स्टॉक" in turn["reply_text"]
    assert turn["tool_traces"][0]["result"]["error"] == "inventory_outage"

    async with db_pool.connection() as conn:
        events = await (
            await conn.execute(
                "SELECT event_type FROM call_events WHERE call_id = %s",
                (active_call_id,),
            )
        ).fetchall()
        event_types = {e["event_type"] for e in events}
        assert "inventory_retry" in event_types
        assert "inventory_outage_error" in event_types


@pytest.mark.asyncio
async def test_stt_repeated_failure_autonomously_escalates_to_handoff(
    db_pool, active_call_id, test_settings
):
    app = FastAPI()
    app.include_router(calls_router)
    app.state.db_pool = db_pool
    # Force empty Sarvam API key so STT fails deterministically 3 times
    app.state.settings = test_settings.model_copy(update={"sarvam_api_key": ""})
    app.state.llm_router = MultiProviderLLMRouter(app.state.settings, clients={})
    app.state.ws_manager = CallWebSocketManager()
    app.state.rate_limiter = InMemoryRateLimiter()

    with TestClient(app) as client:
        for idx in range(1, 3):
            r = client.post(
                f"/api/calls/{active_call_id}/turns/audio",
                files={"file": ("clip.webm", b"\x00" * 400, "audio/webm")},
            )
            assert r.status_code == 200
            data = r.json()
            assert data["stt_escalated"] is False
            assert data["session_status"] == "active"

        # 3rd consecutive STT failure escalates autonomously to human handoff
        r3 = client.post(
            f"/api/calls/{active_call_id}/turns/audio",
            files={"file": ("clip.webm", b"\x00" * 400, "audio/webm")},
        )
        assert r3.status_code == 200
        d3 = r3.json()
        assert d3["stt_escalated"] is True
        assert d3["session_status"] == "handoff_requested"


@pytest.mark.asyncio
async def test_langgraph_postgres_checkpointer_and_force_groq_429_toggle(
    db_pool, active_call_id, test_settings
):
    checkpointer = AsyncPostgresSaver(db_pool)
    await checkpointer.setup()

    async def gemini_reply(**kwargs):
        user_msgs = [m["content"] for m in kwargs["messages"] if m["role"] == "user"]
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(
                        content=f"Gemini handled {len(user_msgs)} turn(s).",
                        tool_calls=None,
                    )
                )
            ],
            usage=SimpleNamespace(prompt_tokens=25, completion_tokens=10, total_tokens=35),
        )

    async def groq_should_not_run(**kwargs):
        raise AssertionError("Groq should be bypassed by force_groq_429 simulation")

    router = MultiProviderLLMRouter(
        test_settings,
        clients={
            "groq": _ScriptedClient(groq_should_not_run),
            "gemini": _ScriptedClient(gemini_reply),
        },
    )
    runner = VoiceOrderGraphRunner(
        pool=db_pool,
        router=router,
        settings=test_settings,
        checkpointer=checkpointer,
    )

    t1 = await runner.run_turn(
        call_id=str(active_call_id),
        user_text="Namaste",
        force_groq_429=True,
    )
    assert t1["active_provider"] == "gemini"
    assert t1["fallback_events"][0]["provider"] == "groq"
    assert t1["fallback_events"][0]["error_code"] == 429
    assert t1["fallback_events"][0]["simulated"] is True
    assert "1 turn" in t1["reply_text"]

    # Second turn resumes persisted Postgres checkpoint history for the same thread_id
    t2 = await runner.run_turn(
        call_id=str(active_call_id),
        user_text="Surf Excel chahiye",
        force_groq_429=True,
    )
    assert t2["active_provider"] == "gemini"
    assert "2 turn" in t2["reply_text"]


