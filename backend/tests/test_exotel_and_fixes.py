"""Tests for Exotel PSTN bridge, audio resampling/VAD, per-turn tool badges, and transcript bug fixes."""

from __future__ import annotations

import base64
import json
import math
import struct
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

from app.agent.graph import VoiceOrderGraphRunner, _enforce_authoritative_confirmation_reply
from app.agent.llm_router import MultiProviderLLMRouter
from app.agent.tools import (
    TOOL_SCHEMAS,
    ToolContext,
    confirm_order,
    dispatch_tool,
    end_call_tool,
    find_alternatives,
    get_current_draft,
    get_last_confirmed_order,
    prepare_order_readback,
    request_human_handoff,
    save_callback_request,
    search_catalogue,
    update_draft_item,
)
from app.api.call_store import (
    get_last_confirmed_order_summary,
    greeting_for_retailer,
    infer_text_language,
    resolve_stt_language_hint,
)
from app.db.pool import call_scoped_transaction
from app.db.seed import get_stt_keyterms
from app.api.rate_limit import InMemoryRateLimiter
from app.api.routes_calls import router as calls_router
from app.api.routes_dashboard import agent_router, router as dashboard_router
from app.api.ws_calls import CallWebSocketManager
from app.telephony.audio import (
    EnergyVAD,
    chunk_pcm_for_exotel,
    pcm16_to_wav_bytes,
    resample_pcm16,
    wav_bytes_to_pcm16,
)
from app.telephony.exotel_adapter import _generate_hold_ringback_chunks, _read_exotel_handshake, telephony_router
from app.voice.tts import _clean_text_for_speech


def _make_sine_pcm16(freq_hz: float, duration_ms: int, sample_rate: int = 8000, amp: int = 6000) -> bytes:
    n = int(sample_rate * duration_ms / 1000)
    samples = [int(amp * math.sin(2 * math.pi * freq_hz * i / sample_rate)) for i in range(n)]
    return struct.pack(f"<{n}h", *samples)


def test_pcm_audio_roundtrip_resampling_and_vad():
    pcm_8k = _make_sine_pcm16(440.0, 500, sample_rate=8000, amp=5000)
    wav_8k = pcm16_to_wav_bytes(pcm_8k, sample_rate=8000)
    extracted, rate = wav_bytes_to_pcm16(wav_8k)
    assert rate == 8000
    assert extracted == pcm_8k

    pcm_16k = resample_pcm16(pcm_8k, 8000, 16000)
    assert abs(len(pcm_16k) - len(pcm_8k) * 2) <= 4
    back_8k = resample_pcm16(pcm_16k, 16000, 8000)
    assert abs(len(back_8k) - len(pcm_8k)) <= 4

    chunks = chunk_pcm_for_exotel(pcm_8k, sample_rate=8000)
    assert len(chunks) >= 1
    assert all(len(c) % 320 == 0 for c in chunks)

    vad = EnergyVAD(sample_rate=8000, speech_threshold_rms=400.0, min_speech_ms=200, silence_hang_ms=400)
    speech = _make_sine_pcm16(400.0, 400, sample_rate=8000, amp=5000)
    silence = b"\x00\x00" * 1600  # 200ms @ 8kHz

    # Feed speech in 100ms slices then 600ms silence -> triggers utterance emission
    out = None
    for i in range(0, len(speech), 1600):
        out = vad.process_chunk(speech[i : i + 1600])
        assert out is None
    for _ in range(3):
        res = vad.process_chunk(silence)
        if res:
            out = res
    assert out is not None and len(out) > len(speech)


@pytest.mark.asyncio
async def test_exact_sku_search_is_unambiguous_and_confirm_keeps_session_active(db_pool, active_call_id):
    ctx = ToolContext(pool=db_pool, call_id=active_call_id)

    # Exact SKU search must resolve unambiguously without stalling
    exact_dolo = await search_catalogue(ctx, "Dolo 650")
    assert exact_dolo["ok"] is True
    assert exact_dolo["count"] == 1
    assert exact_dolo["is_ambiguous"] is False
    assert exact_dolo["matches"][0]["count_unit"] == "strip"

    exact_electral = await search_catalogue(ctx, "Electral 21.8g")
    assert exact_electral["ok"] is True
    assert exact_electral["count"] == 1
    assert exact_electral["is_ambiguous"] is False

    # Omitting size/variant on Dettol stays ambiguous (125ml vs 500ml)
    ambig_dettol = await search_catalogue(ctx, "Dettol")
    assert ambig_dettol["is_ambiguous"] is True
    assert ambig_dettol["count"] == 2

    # Confirming order keeps call_sessions.status active until explicit hangup
    await update_draft_item(ctx, exact_dolo["matches"][0]["product_id"], 2)
    await prepare_order_readback(ctx)
    confirmed = await confirm_order(ctx, explicit_customer_confirmed=True, idempotency_key="keep-call-open-1")
    assert confirmed["ok"] is True
    assert confirmed["status"] == "confirmed"

    async with db_pool.connection() as conn:
        row = await (await conn.execute("SELECT status FROM call_sessions WHERE id = %s", (active_call_id,))).fetchone()
        assert row["status"] == "active"


@pytest.mark.asyncio
async def test_per_turn_tool_badges_do_not_repeat_across_turns(db_pool, active_call_id, test_settings):
    checkpointer = AsyncPostgresSaver(db_pool)
    await checkpointer.setup()

    turn_num = 0

    async def scripted_llm(**kwargs):
        nonlocal turn_num
        msgs = kwargs["messages"]
        has_tool_result_last = msgs[-1]["role"] == "tool"
        if not has_tool_result_last:
            turn_num += 1
            query = "Electral 21.8g" if turn_num == 1 else "Dolo 650"
            tc = SimpleNamespace(
                id=f"tc_turn_{turn_num}",
                function=SimpleNamespace(name="search_catalogue", arguments=json.dumps({"query": query})),
            )
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content=None, tool_calls=[tc]))],
                usage=SimpleNamespace(prompt_tokens=20, completion_tokens=10, total_tokens=30),
            )
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=f"Done turn {turn_num}", tool_calls=None))],
            usage=SimpleNamespace(prompt_tokens=25, completion_tokens=10, total_tokens=35),
        )

    router = MultiProviderLLMRouter(test_settings, clients={"groq": SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=scripted_llm)))})
    runner = VoiceOrderGraphRunner(pool=db_pool, router=router, settings=test_settings, checkpointer=checkpointer)

    r1 = await runner.run_turn(call_id=str(active_call_id), user_text="Electral 21.8g")
    assert [t["args"]["query"] for t in r1["tool_traces"]] == ["Electral 21.8g"]

    r2 = await runner.run_turn(call_id=str(active_call_id), user_text="Dolo 650")
    # Turn 2 MUST contain ONLY Turn 2's tool call, NOT Turn 1's!
    assert [t["args"]["query"] for t in r2["tool_traces"]] == ["Dolo 650"]


@pytest.mark.asyncio
async def test_exotel_outbound_passthru_status_and_ws_handshake(db_pool, test_settings):
    exo_settings = test_settings.model_copy(
        update={
            "exotel_account_sid": "sid_test_123",
            "exotel_api_key": "key_test_abc",
            "exotel_api_token": "tok_test_xyz",
            "exotel_subdomain": "api.exotel.com",
            "exotel_exophone": "08047123456",
            "shopkeeper_phone": "+919900011111",
            "public_base_url": "https://voiceorder-demo.trycloudflare.com",
            "exotel_sample_rate": 8000,
        }
    )

    app = FastAPI()
    app.include_router(calls_router)
    app.include_router(dashboard_router)
    app.include_router(telephony_router)
    app.state.db_pool = db_pool
    app.state.settings = exo_settings
    app.state.llm_router = MultiProviderLLMRouter(exo_settings, clients={})
    app.state.ws_manager = CallWebSocketManager()
    app.state.rate_limiter = InMemoryRateLimiter()

    captured_requests: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured_requests.append(
            {
                "url": str(request.url),
                "auth": request.headers.get("authorization"),
                "body": request.content.decode("utf-8"),
            }
        )
        return httpx.Response(200, json={"Call": {"Sid": "EXO_OUT_555"}})

    transport = httpx.MockTransport(handler)
    real_client = httpx.AsyncClient

    def mock_client_factory(*args, **kwargs):
        kwargs["transport"] = transport
        return real_client(*args, **kwargs)

    with TestClient(app) as client:
        st = client.get("/api/telephony/status").json()
        assert st["ready"] is True
        assert st["stream_wss_url"] == "wss://voiceorder-demo.trycloudflare.com/ws/exotel/stream"
        assert st["passthru_url"] == "https://voiceorder-demo.trycloudflare.com/api/telephony/exotel-passthru"
        assert st["status_callback_url"] == "https://voiceorder-demo.trycloudflare.com/api/telephony/exotel-status"

        with patch("app.telephony.exotel_adapter.httpx.AsyncClient", side_effect=mock_client_factory):
            out = client.post("/api/telephony/call-out", json={"phone_number": "+919848011111", "retailer_id": 1})
            assert out.status_code == 200
            body = out.json()
            call_id = body["session"]["id"]
            assert body["exotel_call_sid"] == "EXO_OUT_555"
            assert body["session"]["status"] == "ringing"

        assert len(captured_requests) == 1
        assert captured_requests[0]["url"] == "https://api.exotel.com/v1/Accounts/sid_test_123/Calls/connect"
        expected_auth = base64.b64encode(b"key_test_abc:tok_test_xyz").decode("ascii")
        assert captured_requests[0]["auth"] == f"Basic {expected_auth}"
        assert "StreamType=bidirectional" in captured_requests[0]["body"]
        assert "CallerId=08047123456" in captured_requests[0]["body"]

        # StatusCallback -> in_progress -> no-answer -> completed
        s1 = client.post("/api/telephony/exotel-status", data={"CallSid": "EXO_OUT_555", "CallStatus": "in-progress"})
        assert s1.status_code == 200 and s1.json()["status"] == "in_progress"

        # Passthru when not handoff_requested -> handoff=False
        p1 = client.get("/api/telephony/exotel-passthru", params={"CustomField": call_id})
        assert p1.status_code == 200 and p1.json()["handoff"] is False

        # StatusCallback=completed must NOT overwrite handoff_requested
        async with db_pool.connection() as conn:
            await conn.execute("UPDATE call_sessions SET status = 'handoff_requested' WHERE id = %s", (call_id,))
        s_hold = client.post("/api/telephony/exotel-status", data={"CallSid": "EXO_OUT_555", "Status": "completed"})
        assert s_hold.status_code == 200 and s_hold.json()["status"] == "handoff_requested"
        async with db_pool.connection() as conn:
            await conn.execute("UPDATE call_sessions SET status = 'in_progress' WHERE id = %s", (call_id,))

        # Simulate WebSocket start -> stop handshake
        with patch("app.telephony.exotel_adapter.synthesize_speech", new=AsyncMock(return_value=SimpleNamespace(ok=False, audio_base64=None, error="skip"))):
            with client.websocket_connect("/ws/exotel/stream") as ws:
                ws.send_json({"event": "connected"})
                ws.send_json(
                    {
                        "event": "start",
                        "start": {
                            "stream_sid": "STR_1",
                            "call_sid": "EXO_OUT_555",
                            "from": "+919848011111",
                            "media_format": {"encoding": "raw", "sample_rate": "8000"},
                        },
                    }
                )
                ws.send_json({"event": "stop"})
                # Give ASGI loop a brief tick to finish processing 'stop' before client closes socket
                import time
                time.sleep(0.05)

        # Check session ended cleanly on stop
        sess = client.get(f"/api/calls/{call_id}").json()["session"]
        assert sess["status"] == "completed"
        assert sess["exotel_stream_sid"] == "STR_1"


@pytest.mark.asyncio
async def test_agent_settings_three_languages_only_and_end_call_tool(db_pool, active_call_id, test_settings):
    # Verify Telugu, Hindi/Hinglish, and English language detection strictly (no Kannada/Tamil/Marathi drift)
    assert infer_text_language("నమస్కారం 2 ప్యాకెట్లు పంపండి") == "te-IN"
    assert infer_text_language("नमस्ते, 2 ग्लूकोज़ भेज दो") == "hi-IN"
    assert infer_text_language("2 Dolo 650 aur 1 Electral chahiye") == "hi-IN"
    assert infer_text_language("Please send two strips of Dolo 650") == "en-IN"

    ctx = ToolContext(pool=db_pool, call_id=active_call_id)
    sugar = await search_catalogue(ctx, "ग्लूकोज़")
    assert sugar["ok"] is True and sugar["count"] >= 2

    # Verify agent_settings restricts languages & voices strictly to Telugu, Hindi/Hinglish, English
    app = FastAPI()
    app.include_router(calls_router)
    app.include_router(dashboard_router)
    app.include_router(agent_router)
    app.state.db_pool = db_pool
    app.state.settings = test_settings
    app.state.llm_router = MultiProviderLLMRouter(test_settings, clients={})
    app.state.ws_manager = CallWebSocketManager()
    app.state.rate_limiter = InMemoryRateLimiter()

    with TestClient(app) as client:
        r_get = client.get("/api/agent/settings")
        assert r_get.status_code == 200
        lang_codes = [l["code"] for l in r_get.json()["languages"]]
        assert set(lang_codes) == {"auto", "te-IN", "hi-IN", "en-IN"}
        assert all(v["lang"] in ("te-IN", "hi-IN", "en-IN") for v in r_get.json()["voices"])

        # Injecting kn-IN / ta-IN / mr-IN must strip unsupported codes & save per-language voices cleanly
        r_put = client.put(
            "/api/agent/settings",
            json={
                "default_language": "en-IN",
                "language_mode": "fixed",
                "enabled_languages": ["te-IN", "hi-IN", "ta-IN", "kn-IN", "en-IN"],
                "tts_speaker": "ishita_en_customer",
                "tts_pace": 1.05,
                "voice_notes": "Speak concisely and mention afternoon dispatch.",
                "custom_greeting": "Hello! Ready for today's wholesale order?",
                "language_voices": {
                    "te-IN": "pooja_te_conversation",
                    "hi-IN": "ishita_enhi_customer",
                    "en-IN": "simran_en_customer",
                    "ta-IN": "aravind",
                },
                "custom_greetings": {"te-IN": "నమస్కారం!", "kn-IN": "Ignored"},
            },
        )
        assert r_put.status_code == 200
        saved = r_put.json()["settings"]
        assert saved["default_language"] == "en-IN"
        assert saved["language_mode"] == "fixed"
        assert saved["enabled_languages"] == ["te-IN", "hi-IN", "en-IN"]
        assert saved["tts_speaker"] == "ishita_en_customer"
        assert saved["language_voices"] == {
            "te-IN": "pooja_te_conversation",
            "hi-IN": "ishita_enhi_customer",
            "en-IN": "simran_en_customer",
        }
        assert saved["custom_greetings"]["te-IN"] == "నమస్కారం!"
        assert "kn-IN" not in saved["custom_greetings"]
        assert abs(saved["tts_pace"] - 1.05) < 0.01

        c_new = client.post("/api/calls", json={"retailer_id": 1}).json()
        assert c_new["greeting_text"] == "Hello! Ready for today's wholesale order?"

    # Verify end_call tool marks session completed cleanly & abandons open draft
    try:
        await update_draft_item(ctx, sugar["matches"][0]["product_id"], 1)
        end_res = await end_call_tool(ctx, reason="caller_requested_hangup")
        assert end_res["ok"] is True and end_res["status"] == "completed"
        async with db_pool.connection() as conn:
            row = await (await conn.execute("SELECT status FROM call_sessions WHERE id = %s", (active_call_id,))).fetchone()
            assert row["status"] == "completed"
            ord_row = await (await conn.execute("SELECT status FROM orders WHERE call_id = %s", (active_call_id,))).fetchone()
            assert ord_row["status"] == "abandoned"
    finally:
        async with db_pool.connection() as conn:
            await conn.execute(
                """
                UPDATE agent_settings
                SET default_language = 'auto',
                    language_mode = 'auto_mirror',
                    enabled_languages = '["te-IN", "hi-IN", "en-IN"]'::jsonb,
                    custom_greetings = '{}'::jsonb,
                    custom_greeting = '',
                    voice_notes = '',
                    tts_pace = 1.0
                WHERE id = 1
                """
            )


@pytest.mark.asyncio
async def test_enabled_languages_stt_hint_speech_cleanup_and_retailer_language(db_pool, test_settings):
    # 1. Speech cleanup removes markdown and converts bullets into pauses
    cleaned = _clean_text_for_speech("**नमस्ते!**\n- 2 Surf Excel *1kg*\n- ₹276 total")
    assert "*" not in cleaned
    assert cleaned == "नमस्ते!, 2 Surf Excel 1kg, ₹276 total"

    # 2. STT language anchoring: multi-language auto_mirror stays 'unknown' (no lock to retailer te-IN)
    assert resolve_stt_language_hint({"default_language": "auto", "language_mode": "auto_mirror", "enabled_languages": ["hi-IN", "en-IN"]}) == "hi-IN"
    assert resolve_stt_language_hint({"default_language": "auto", "language_mode": "auto_mirror", "enabled_languages": ["te-IN", "hi-IN", "en-IN"]}, "te-IN") == "unknown"
    assert resolve_stt_language_hint({"default_language": "auto", "language_mode": "auto_mirror", "enabled_languages": ["en-IN"]}) == "en-IN"
    assert resolve_stt_language_hint({"default_language": "en-IN", "language_mode": "fixed", "enabled_languages": ["hi-IN", "en-IN"]}) == "en-IN"
    assert resolve_stt_language_hint({"default_language": "hi-IN", "language_mode": "fixed", "enabled_languages": ["hi-IN", "en-IN"]}, "en-IN") == "hi-IN"

    # 3. Wideband 16 kHz adaptive VAD defaults
    vad = EnergyVAD()
    assert vad.sample_rate == 16000
    assert vad.silence_hang_ms == 650
    assert vad.thinking_hang_ms == 1150

    # 4. Dashboard enabled_languages & retailer preferred language endpoint (te-IN / hi-IN / en-IN only)
    app = FastAPI()
    app.include_router(calls_router)
    app.include_router(dashboard_router)
    app.include_router(agent_router)
    app.state.db_pool = db_pool
    app.state.settings = test_settings
    app.state.llm_router = MultiProviderLLMRouter(test_settings, clients={})
    app.state.ws_manager = CallWebSocketManager()
    app.state.rate_limiter = InMemoryRateLimiter()

    with TestClient(app) as client:
        r_put = client.put(
            "/api/agent/settings",
            json={
                "enabled_languages": ["te-IN", "hi-IN", "en-IN"],
                "default_language": "auto",
                "custom_greeting": "",
            },
        )
        assert r_put.status_code == 200
        assert r_put.json()["settings"]["enabled_languages"] == ["te-IN", "hi-IN", "en-IN"]

        r_get = client.get("/api/agent/settings")
        assert r_get.status_code == 200
        assert r_get.json()["settings"]["enabled_languages"] == ["te-IN", "hi-IN", "en-IN"]

        r_patch = client.patch("/api/retailers/1/language", json={"preferred_lang": "en-IN"})
        assert r_patch.status_code == 200
        assert r_patch.json()["retailer"]["preferred_lang"] == "en-IN"

        r_tel = client.patch("/api/retailers/1/language", json={"preferred_lang": "te-IN"})
        assert r_tel.status_code == 200
        assert r_tel.json()["retailer"]["preferred_lang"] == "te-IN"

        for unsupported in ("ta-IN", "kn-IN", "mr-IN"):
            r_invalid = client.patch("/api/retailers/1/language", json={"preferred_lang": unsupported})
            assert r_invalid.status_code == 422


@pytest.mark.asyncio
async def test_overview_search_roundrobin_keyterms_adaptive_vad_and_repeat_greeting(db_pool, active_call_id):
    ctx = ToolContext(pool=db_pool, call_id=active_call_id)

    # 1. Broad wholesale query returns actual DB pharma categories without inventing empty results
    overview = await search_catalogue(ctx, "wholesale available products")
    assert overview["ok"] is True
    assert overview.get("is_overview") is True
    assert "Fever & Pain" in overview["categories"]
    assert "Hydration & ORS" in overview["categories"]
    assert "Pulses" not in overview["categories"]

    # 2. Round-robin keyterms guarantee core pharma brands fit inside 50 slots
    keyterms = await get_stt_keyterms(db_pool, limit=50)
    assert len(keyterms) <= 50
    for expected_brand in ("Dolo 650", "Crocin Advance", "Electral ORS Powder", "Dettol Antiseptic Liquid", "Volini Pain Relief Spray", "Amoxicillin 500mg"):
        assert expected_brand in keyterms

    # 3. Adaptive short-clause VAD waits past 600ms silence on <900ms speech, snapping after 800ms total silence
    vad = EnergyVAD(sample_rate=8000, speech_threshold_rms=400.0, min_speech_ms=200, silence_hang_ms=550)
    short_speech = _make_sine_pcm16(440.0, 400, sample_rate=8000, amp=5000)
    silence_200ms = b"\x00\x00" * 1600
    for i in range(0, len(short_speech), 1600):
        assert vad.process_chunk(short_speech[i : i + 1600]) is None
    assert vad.process_chunk(silence_200ms) is None  # 200ms
    assert vad.process_chunk(silence_200ms) is None  # 400ms
    assert vad.process_chunk(silence_200ms) is None  # 600ms (extended pause grace!)
    emitted = vad.process_chunk(silence_200ms)       # 800ms (>= 550+250ms)
    assert emitted is not None and len(emitted) > len(short_speech)

    # 4. Concise AI-disclosed inbound/outbound greetings without awkward shop-name honorifics
    last_summary = await get_last_confirmed_order_summary(db_pool, 1)
    assert last_summary and "Dolo 650" in last_summary
    text_hi, lang_hi = greeting_for_retailer(
        {"shop_name": "Sri Lakshmi Medicals", "preferred_lang": "hi-IN"},
        {"default_language": "hi-IN", "enabled_languages": ["hi-IN", "en-IN"], "custom_greeting": ""},
        last_order_summary=last_summary,
        direction="inbound",
    )
    assert lang_hi == "hi-IN"
    assert "AI" in text_hi and "Sri Lakshmi Medicals" in text_hi and "जी!" not in text_hi

    # 5. Soft hold ringback tone chunks align cleanly to 320-byte Exotel PCM framing
    hold_chunks = _generate_hold_ringback_chunks(16000)
    assert len(hold_chunks) >= 1 and all(len(c) % 320 == 0 for c in hold_chunks)


@pytest.mark.asyncio
async def test_session_808b81f5_order_integrity_units_version_lock_and_milk_ambiguity(db_pool, active_call_id):
    import uuid

    ctx = ToolContext(pool=db_pool, call_id=active_call_id)

    # 1. Generic "paracetamol" must surface BOTH Dolo 650 and Crocin Advance as ambiguous
    pcm = await search_catalogue(ctx, "paracetamol")
    assert pcm["ok"] is True
    assert pcm["is_ambiguous"] is True
    pcm_names = {m["name"] for m in pcm["matches"]}
    assert {"Dolo 650", "Crocin Advance"}.issubset(pcm_names)
    assert all(m["count_unit"] == "strip" for m in pcm["matches"])

    # 2. insufficient_stock returns authoritative count unit ("strip" for Dolo 650, "bottle" for Betadine 10%)
    dolo_id = next(m["product_id"] for m in pcm["matches"] if m["name"] == "Dolo 650")
    crocin_id = next(m["product_id"] for m in pcm["matches"] if m["name"] == "Crocin Advance")
    betadine = await search_catalogue(ctx, "Betadine")
    betadine_id = betadine["matches"][0]["product_id"]

    short_crocin = await update_draft_item(ctx, crocin_id, 99)
    assert short_crocin["ok"] is False and short_crocin["error"] == "insufficient_stock"
    assert short_crocin["unit"] == "strip"
    assert "strip" in short_crocin["message"]

    short_bet = await update_draft_item(ctx, betadine_id, 25)
    assert short_bet["ok"] is False and short_bet["error"] == "insufficient_stock"
    assert short_bet["unit"] == "bottle"

    # 3. confirm_order LLM schema exposes NO idempotency_key
    confirm_schema = next(s["function"] for s in TOOL_SCHEMAS if s["function"]["name"] == "confirm_order")
    assert "idempotency_key" not in confirm_schema["parameters"]["properties"]

    # 4. draft_version / readback_version locking & total accuracy (20 Dolo * 20 + 15 Crocin * 16 = ₹640)
    up1 = await update_draft_item(ctx, dolo_id, 20)
    assert up1["ok"] is True
    ver_after_1 = up1["draft"]["draft_version"]

    rb1 = await prepare_order_readback(ctx)
    assert rb1["ok"] is True and rb1["draft"]["readback_version"] == ver_after_1

    # Editing draft bumps draft_version and invalidates previous readback_version
    up2 = await update_draft_item(ctx, crocin_id, 15)
    assert up2["ok"] is True
    assert up2["draft"]["draft_version"] > ver_after_1
    assert up2["draft"]["readback_version"] is None
    assert up2["draft"]["total_paise"] == 20 * 2000 + 15 * 1600 == 64000

    # Confirming with stale readback must be rejected cleanly with exact draft
    stale = await dispatch_tool(ctx, "confirm_order", {"explicit_customer_confirmed": True})
    assert stale["ok"] is False and stale["error"] == "readback_required"

    rb2 = await prepare_order_readback(ctx)
    assert rb2["ok"] is True and rb2["draft"]["total_paise"] == 64000

    # Placeholder/LLM-style key rejected on direct confirm_order
    bad_key = await confirm_order(ctx, explicit_customer_confirmed=True, idempotency_key="call-12345-confirm-1")
    assert bad_key["ok"] is False and bad_key["error"] == "invalid_idempotency_key"

    # dispatch_tool ignores any rogue LLM idempotency_key and stamps deterministic call:order:version key
    confirmed = await dispatch_tool(
        ctx,
        "confirm_order",
        {"explicit_customer_confirmed": True, "idempotency_key": "call-12345-confirm-1"},
    )
    assert confirmed["ok"] is True
    assert confirmed["status"] == "confirmed"
    assert confirmed["total_paise"] == 64000
    assert confirmed["total_inr"] == "₹640"
    assert sum(i["quantity"] * i["unit_price_paise"] for i in confirmed["items"]) == confirmed["total_paise"]
    expected_key = f"{active_call_id}:{confirmed['order_id']}:v{up2['draft']['draft_version']}"
    assert confirmed["idempotency_key"] == expected_key

    # Cross-call reuse of an existing idempotency_key must conflict, NEVER replay another call's order
    other_call = uuid.uuid4()
    async with db_pool.connection() as conn:
        await conn.execute("INSERT INTO call_sessions (id, status) VALUES (%s, 'active')", (other_call,))
    other_ctx = ToolContext(pool=db_pool, call_id=other_call)
    await update_draft_item(other_ctx, betadine_id, 1)
    await prepare_order_readback(other_ctx)
    conflict = await confirm_order(other_ctx, explicit_customer_confirmed=True, idempotency_key=expected_key)
    assert conflict["ok"] is False and conflict["error"] == "idempotency_key_conflict"

    # 5. Lockout after confirmation: prepare_order_readback & update_draft_item reject ORDER_ALREADY_CONFIRMED
    locked_rb = await prepare_order_readback(ctx)
    assert locked_rb["ok"] is False and locked_rb["error"] == "ORDER_ALREADY_CONFIRMED"
    locked_edit = await update_draft_item(ctx, betadine_id, 1)
    assert locked_edit["ok"] is False and locked_edit["error"] == "ORDER_ALREADY_CONFIRMED"

    # 6. Reply sanitizer overrides hallucinated ₹3184 when DB committed ₹640
    sanitized = _enforce_authoritative_confirmation_reply(
        "आपका ऑर्डर सफलतापूर्वक दर्ज हो गया है। 20 Dolo और 15 Crocin, कुल ₹3184।",
        [{"tool": "confirm_order", "args": {}, "result": confirmed}],
        "Enabled Languages: hi-IN, en-IN.",
    )
    assert "₹640" in sanitized and "3184" not in sanitized

    # 7. Metro Health Pharmacy (en-IN) greets in English under Auto-Detect regardless of voice preset
    text_en, lang_en = greeting_for_retailer(
        {"shop_name": "Metro Health Pharmacy", "preferred_lang": "en-IN"},
        {
            "default_language": "auto",
            "language_mode": "auto_mirror",
            "enabled_languages": ["hi-IN", "en-IN"],
            "tts_speaker": "ishita_enhi_customer",
            "custom_greeting": "",
        },
    )
    assert lang_en == "en-IN"
    assert "Metro Health Pharmacy" in text_en

    # Restore stock mutated in test DB for cleanliness
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE products SET stock = 45 WHERE id = %s", (dolo_id,))
        await conn.execute("UPDATE products SET stock = 30 WHERE id = %s", (crocin_id,))


@pytest.mark.asyncio
async def test_session_0d1937d4_aliases_bulk_clear_loop_fallback_handoff_and_greetings(
    db_pool, active_call_id, test_settings
):
    ctx = ToolContext(pool=db_pool, call_id=active_call_id)

    # 1. Devanagari & Telugu script aliases must match Dolo, ORS, Headache, and Antiseptic SKUs directly
    hindi_dolo = await search_catalogue(ctx, "डोलो")
    assert hindi_dolo["ok"] is True and any(m["name"] == "Dolo 650" for m in hindi_dolo["matches"])
    telugu_ors = await search_catalogue(ctx, "ఓఆర్ఎస్")
    assert telugu_ors["ok"] is True and any("Electral" in m["name"] for m in telugu_ors["matches"])
    hindi_pain = await search_catalogue(ctx, "सिरदर्द")
    assert hindi_pain["ok"] is True and any(m["name"] == "Saridon New" for m in hindi_pain["matches"])

    # 2. Repeated request_human_handoff appends both escalations instead of overwriting the first
    h1 = await request_human_handoff(
        ctx,
        reason="customer_requested_additions_after_confirmation",
        summary="Customer requested 2 more Dolo 650 strips after confirming.",
    )
    assert h1["ok"] is True
    h2 = await request_human_handoff(
        ctx,
        reason="price_dispute",
        summary="Caller asked for price discount via pharmacist.",
    )
    assert h2["ok"] is True
    async with db_pool.connection() as conn:
        row = await (
            await conn.execute(
                "SELECT handoff_reason, handoff_summary_json FROM call_sessions WHERE id = %s",
                (active_call_id,),
            )
        ).fetchone()
    assert "customer_requested_additions_after_confirmation" in row["handoff_reason"]
    assert "price_dispute" in row["handoff_reason"]
    escalations = row["handoff_summary_json"]["escalations"]
    assert len(escalations) == 2
    assert "2 more Dolo 650" in row["handoff_summary_json"]["summary"]
    assert "discount" in row["handoff_summary_json"]["summary"]

    # 3. Multi-turn LangGraph: bulk wipe guard + loop-cap / empty-reply fallback uses live Postgres draft
    class _ScriptedLoopClient:
        def __init__(self, handler):
            self.chat = SimpleNamespace(completions=SimpleNamespace(create=handler))

    dolo_sku = await search_catalogue(ctx, "Dolo 650")
    crocin_sku = await search_catalogue(ctx, "Crocin Advance")
    p1_id = dolo_sku["matches"][0]["product_id"]     # ₹20 (2000 paise)
    p2_id = crocin_sku["matches"][0]["product_id"]   # ₹16 (1600 paise)

    call_step = 0

    async def scripted_turns(**kwargs):
        nonlocal call_step
        call_step += 1
        # Turn A step 1: Seed 2 items into cart cleanly
        if call_step == 1:
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(
                            content=None,
                            tool_calls=[
                                SimpleNamespace(
                                    id="tc_a1",
                                    function=SimpleNamespace(
                                        name="update_draft_item",
                                        arguments=json.dumps({"product_id": p1_id, "quantity": 1}),
                                    ),
                                ),
                                SimpleNamespace(
                                    id="tc_a2",
                                    function=SimpleNamespace(
                                        name="update_draft_item",
                                        arguments=json.dumps({"product_id": p2_id, "quantity": 1}),
                                    ),
                                ),
                            ],
                        )
                    )
                ],
                usage=SimpleNamespace(prompt_tokens=20, completion_tokens=20, total_tokens=40),
            )
        # Turn A step 2: return confirm of those 2 items with stale empty phrase
        if call_step == 2:
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(
                            content="सारे आइटम हटा दिए गए हैं। अब आर्डर खाली है।",
                            tool_calls=None,
                        )
                    )
                ],
                usage=SimpleNamespace(prompt_tokens=20, completion_tokens=20, total_tokens=40),
            )
        # Turn B step 1: Attempt unconfirmed bulk wipe on 2 items -> must be blocked by CONFIRM_CLEAR_ALL_REQUIRED
        if call_step == 3:
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(
                            content=None,
                            tool_calls=[
                                SimpleNamespace(
                                    id="tc_b1",
                                    function=SimpleNamespace(
                                        name="update_draft_item",
                                        arguments=json.dumps({"product_id": p1_id, "quantity": 0}),
                                    ),
                                ),
                                SimpleNamespace(
                                    id="tc_b2",
                                    function=SimpleNamespace(
                                        name="update_draft_item",
                                        arguments=json.dumps({"product_id": p2_id, "quantity": 0}),
                                    ),
                                ),
                            ],
                        )
                    )
                ],
                usage=SimpleNamespace(prompt_tokens=20, completion_tokens=20, total_tokens=40),
            )
        # Turn B step 2: Verify bulk wipe was rejected cleanly
        if call_step == 4:
            tool_payload = json.loads(kwargs["messages"][-1]["content"])
            assert tool_payload["error"] == "CONFIRM_CLEAR_ALL_REQUIRED"
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(
                            content="कौन सा आइटम हटाना है, या पूरा ऑर्डर खाली करना है?",
                            tool_calls=None,
                        )
                    )
                ],
                usage=SimpleNamespace(prompt_tokens=20, completion_tokens=20, total_tokens=40),
            )
        # Turn C step 1: Mutate Dolo qty=2 and then return tool_calls indefinitely until iteration cap (empty content)
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(
                        content=None,
                        tool_calls=[
                            SimpleNamespace(
                                id=f"tc_loop_{call_step}",
                                function=SimpleNamespace(
                                    name="update_draft_item",
                                    arguments=json.dumps({"product_id": p1_id, "quantity": 2}),
                                ),
                            )
                        ],
                    )
                )
            ],
            usage=SimpleNamespace(prompt_tokens=20, completion_tokens=20, total_tokens=40),
        )

    import uuid as _uuid

    loop_call_id = _uuid.uuid4()
    async with db_pool.connection() as conn:
        await conn.execute("INSERT INTO call_sessions (id, status) VALUES (%s, 'active')", (loop_call_id,))

    router = MultiProviderLLMRouter(test_settings, clients={"groq": _ScriptedLoopClient(scripted_turns)})
    async with AsyncPostgresSaver.from_conn_string(test_settings.database_url) as checkpointer:
        await checkpointer.setup()
        runner = VoiceOrderGraphRunner(pool=db_pool, router=router, settings=test_settings, checkpointer=checkpointer)

        # Turn A: model adds 2 items (Dolo 20 + Crocin 16 = ₹36) yet falsely outputs "खाली है" -> DB fallback fixes it!
        t_a = await runner.run_turn(
            call_id=str(loop_call_id),
            user_text="दोनों add कर दो",
            retailer_context="Enabled Languages: hi-IN, en-IN.",
        )
        assert "₹36" in t_a["reply_text"]
        assert "खाली" not in t_a["reply_text"]

        # Turn B: bulk wipe without confirm_clear_all blocked -> draft keeps both items intact
        t_b = await runner.run_turn(
            call_id=str(loop_call_id),
            user_text="पूरा हटा दो",
            retailer_context="Enabled Languages: hi-IN, en-IN.",
        )
        assert "कौन सा" in t_b["reply_text"]
        snap_b = await get_current_draft(ToolContext(pool=db_pool, call_id=loop_call_id))
        assert len(snap_b["items"]) == 2

        # Turn C: hits max_tool_iterations_per_turn with empty text -> falls back cleanly to live Postgres draft (2*20 + 16 = ₹56)
        t_c = await runner.run_turn(
            call_id=str(loop_call_id),
            user_text="Dolo 2 कर दो",
            retailer_context="Enabled Languages: hi-IN, en-IN.",
        )
        assert "₹56" in t_c["reply_text"]
        assert "खाली" not in t_c["reply_text"]

    # 4. Natural inbound vs outbound shop greetings without awkward shop-name honorifics
    out_en, lang_out_en = greeting_for_retailer(
        {"shop_name": "Metro Health Pharmacy", "preferred_lang": "en-IN"},
        {"default_language": "auto", "enabled_languages": ["te-IN", "hi-IN", "en-IN"], "custom_greeting": ""},
        direction="outbound",
    )
    assert lang_out_en == "en-IN"
    assert "Ready with today's restock list?" in out_en

    out_hi, lang_out_hi = greeting_for_retailer(
        {"shop_name": "Metro Health Pharmacy", "preferred_lang": "en-IN"},
        {"default_language": "hi-IN", "enabled_languages": ["hi-IN"], "custom_greeting": ""},
        direction="outbound",
    )
    assert lang_out_hi == "hi-IN"
    assert "Metro Health Pharmacy जी" not in out_hi
    assert "AI असिस्टेंट" in out_hi

    out_te, lang_out_te = greeting_for_retailer(
        {"shop_name": "Sri Lakshmi Medicals", "preferred_lang": "te-IN"},
        {"default_language": "auto", "enabled_languages": ["te-IN", "hi-IN", "en-IN"], "custom_greeting": ""},
        direction="outbound",
    )
    assert lang_out_te == "te-IN"
    assert "AI అసిస్టెంట్" in out_te

    # 5. End-call fallback generates warm goodbye when assistant text is empty after end_call tool
    end_client_calls = 0

    async def end_call_script(**kwargs):
        nonlocal end_client_calls
        end_client_calls += 1
        if end_client_calls == 1:
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(
                            content=None,
                            tool_calls=[
                                SimpleNamespace(
                                    id="tc_end_1",
                                    function=SimpleNamespace(
                                        name="end_call",
                                        arguments=json.dumps({"reason": "order_complete_goodbye"}),
                                    ),
                                )
                            ],
                        )
                    )
                ],
                usage=SimpleNamespace(prompt_tokens=15, completion_tokens=10, total_tokens=25),
            )
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="", tool_calls=None))],
            usage=SimpleNamespace(prompt_tokens=15, completion_tokens=5, total_tokens=20),
        )

    import uuid as _uuid2

    end_call_uuid = _uuid2.uuid4()
    async with db_pool.connection() as conn:
        await conn.execute("INSERT INTO call_sessions (id, status) VALUES (%s, 'active')", (end_call_uuid,))
    end_settings = test_settings.model_copy(update={"gemini_api_key": "", "sarvam_api_key": ""})
    end_runner = VoiceOrderGraphRunner(
        pool=db_pool,
        router=MultiProviderLLMRouter(end_settings, clients={"groq": _ScriptedLoopClient(end_call_script)}),
        settings=end_settings,
        checkpointer=None,
    )
    end_turn = await end_runner.run_turn(
        call_id=str(end_call_uuid),
        user_text="Thank you, bye!",
        retailer_context="Enabled Languages: hi-IN, en-IN.",
    )
    assert "goodbye" in end_turn["reply_text"].lower() or "धन्यवाद" in end_turn["reply_text"]


@pytest.mark.asyncio
async def test_strict_call_cart_isolation_rls_fk_abandoned_ist_and_ops_actions(db_pool, test_settings):
    import uuid as _uuid

    app = FastAPI()
    app.include_router(calls_router)
    app.include_router(dashboard_router)
    app.include_router(agent_router)
    app.include_router(telephony_router)
    app.state.db_pool = db_pool
    app.state.settings = test_settings
    app.state.llm_router = MultiProviderLLMRouter(test_settings, clients={})
    app.state.ws_manager = CallWebSocketManager()
    app.state.rate_limiter = InMemoryRateLimiter()

    with TestClient(app) as client:
        # 1. Two calls from the SAME retailer get completely isolated empty drafts & fresh IDs
        c1 = client.post("/api/calls", json={"retailer_id": 1}).json()
        call_1_id = _uuid.UUID(c1["session"]["id"])
        order_1_id = c1["draft"]["order_id"]
        assert order_1_id is not None
        assert c1["draft"]["status"] == "draft"
        assert c1["draft"]["items"] == []

        ctx1 = ToolContext(pool=db_pool, call_id=call_1_id, order_id=order_1_id, retailer_id=1)
        await update_draft_item(ctx1, 1, 2)

        # Call #2 from the exact same retailer must start with its own fresh EMPTY cart
        c2 = client.post("/api/calls", json={"retailer_id": 1}).json()
        call_2_id = _uuid.UUID(c2["session"]["id"])
        order_2_id = c2["draft"]["order_id"]
        assert call_2_id != call_1_id
        assert order_2_id != order_1_id
        assert c2["draft"]["items"] == []
        assert c2["draft"]["total_paise"] == 0

        # Read-only get_last_confirmed_order returns history WITHOUT modifying Call #2's empty cart
        ctx2 = ToolContext(pool=db_pool, call_id=call_2_id, order_id=order_2_id, retailer_id=1)
        past = await get_last_confirmed_order(ctx2)
        assert past["ok"] is True and past["read_only"] is True
        c2_after_past = await get_current_draft(ctx2)
        assert c2_after_past["items"] == []

        # 2. PostgreSQL RLS + Composite FK cross-call enforcement via call_scoped_transaction
        async with call_scoped_transaction(db_pool, call_2_id) as conn:
            cross_orders = await (
                await conn.execute("SELECT id FROM orders WHERE id = %s", (order_1_id,))
            ).fetchall()
            assert cross_orders == []

            # Composite FK physically blocks inserting an order_item using order_1_id under call_2_id
            with pytest.raises(Exception):
                await conn.execute(
                    """
                    INSERT INTO order_items (order_id, call_id, product_id, product_label, quantity, unit_price_paise)
                    VALUES (%s, %s, 1, 'Tamper Item', 1, 100)
                    """,
                    (order_1_id, call_2_id),
                )

        # Even passing a mismatched order_id in ToolContext can never read/touch Call #1's cart
        tamper_ctx = ToolContext(pool=db_pool, call_id=call_2_id, order_id=order_1_id, retailer_id=1)
        tamper_draft = await get_current_draft(tamper_ctx)
        assert tamper_draft["order_id"] is None and tamper_draft["items"] == []

        # 3. Ending Call #1 transitions its unconfirmed draft automatically to 'abandoned'
        end_resp = client.post(f"/api/calls/{call_1_id}/end").json()
        assert end_resp["session"]["status"] == "completed"
        assert end_resp["draft"]["status"] == "abandoned"

        # 4. IST KPI Check: order confirmed just after IST midnight (~00:10 IST today) counts under Today IST
        await update_draft_item(ctx2, 2, 1)
        await prepare_order_readback(ctx2)
        conf2 = await confirm_order(ctx2, explicit_customer_confirmed=True)
        assert conf2["ok"] is True

        async with db_pool.connection() as conn:
            await conn.execute(
                """
                UPDATE orders
                SET confirmed_at = (((NOW() AT TIME ZONE 'Asia/Kolkata')::date::timestamp AT TIME ZONE 'Asia/Kolkata') + INTERVAL '10 minutes')
                WHERE id = %s
                """,
                (order_2_id,),
            )

        ov = client.get("/api/dashboard/overview").json()
        assert ov["kpis"]["confirmed_orders"] >= 1
        assert "error_events" in ov

        # 5. Human Review resolve & Callback done & Archive stale drafts
        c3 = client.post("/api/calls", json={"retailer_id": 2}).json()
        call_3_id = _uuid.UUID(c3["session"]["id"])
        ctx3 = ToolContext(pool=db_pool, call_id=call_3_id, order_id=c3["draft"]["order_id"], retailer_id=2)
        await update_draft_item(ctx3, 3, 2)
        await request_human_handoff(ctx3, reason="price_dispute", summary="Wants ₹5 discount")
        cb = await save_callback_request(ctx3, preferred_time="5 PM IST", reason="Follow up discount")
        assert cb["ok"] is True

        done_cb = client.post(f"/api/dashboard/callbacks/{cb['callback_id']}/done")
        assert done_cb.status_code == 200 and done_cb.json()["callback"]["status"] == "done"

        resolved_h = client.post(f"/api/dashboard/handoffs/{call_3_id}/resolve")
        assert resolved_h.status_code == 200
        assert resolved_h.json()["session"]["status"] == "completed"
        assert resolved_h.json()["draft"]["status"] == "abandoned"

        # Archiving stale open drafts
        c4 = client.post("/api/calls", json={"retailer_id": 3}).json()
        async with db_pool.connection() as conn:
            await conn.execute(
                "UPDATE call_sessions SET status = 'completed' WHERE id = %s",
                (_uuid.UUID(c4["session"]["id"]),),
            )
        arch = client.post("/api/dashboard/archive-open-drafts")
        assert arch.status_code == 200 and arch.json()["archived_count"] >= 1


@pytest.mark.asyncio
async def test_exotel_ws_dtmf_zero_triggers_handoff_in_caller_lang(db_pool, test_settings):
    app = FastAPI()
    app.include_router(calls_router)
    app.include_router(telephony_router)
    app.state.db_pool = db_pool
    app.state.settings = test_settings
    app.state.llm_router = MultiProviderLLMRouter(test_settings, clients={})
    app.state.ws_manager = CallWebSocketManager()
    app.state.rate_limiter = InMemoryRateLimiter()

    with TestClient(app) as client:
        call_res = client.post("/api/calls", json={"retailer_id": 1}).json()
        call_id = call_res["session"]["id"]

        with patch("app.telephony.exotel_adapter.synthesize_speech", new=AsyncMock(return_value=SimpleNamespace(ok=False, audio_base64=None, error="skip"))):
            with client.websocket_connect("/ws/exotel/stream") as ws:
                ws.send_json({"event": "connected"})
                ws.send_json(
                    {
                        "event": "start",
                        "start": {
                            "stream_sid": "STR_DTMF_1",
                            "call_sid": "EXO_DTMF_1",
                            "custom_parameters": {"call_id": call_id},
                            "media_format": {"encoding": "raw", "sample_rate": "8000"},
                        },
                    }
                )
                ws.send_json({"event": "dtmf", "dtmf": {"digit": "0"}})
                import time
                time.sleep(0.08)

        updated = client.get(f"/api/calls/{call_id}").json()
        assert updated["session"]["status"] == "handoff_requested"
        assert updated["session"]["handoff_reason"] == "dtmf_zero_pressed"


@pytest.mark.asyncio
async def test_production_hardening_guards_parallel_tools_dedup_locks_and_auth(db_pool, test_settings):
    import asyncio
    import time
    import uuid as _uuid
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
    from app.agent.prompts import SYSTEM_PROMPT
    from app.api.rate_limit import InMemoryRateLimiter
    from app.telemetry_otel import FilteringSpanProcessor, is_polling_span

    # 1. OTel polling filter & FilteringSpanProcessor
    assert is_polling_span("GET /api/dashboard/overview") is True
    assert is_polling_span("GET /api/telephony/status") is True
    assert is_polling_span("GET /api/health") is True
    assert is_polling_span("GET /api/calls/11111111-1111-1111-1111-111111111111") is True
    assert is_polling_span("POST /api/calls/11111111-1111-1111-1111-111111111111/turns/text") is False
    assert is_polling_span("voiceorder.agent_turn") is False

    exporter = InMemorySpanExporter()
    tp = TracerProvider()
    tp.add_span_processor(FilteringSpanProcessor(SimpleSpanProcessor(exporter)))
    tr = tp.get_tracer("test.polling")
    with tr.start_as_current_span("GET /api/dashboard/overview"):
        pass
    with tr.start_as_current_span("voiceorder.agent_turn"):
        pass
    exported_names = [s.name for s in exporter.get_finished_spans()]
    assert "GET /api/dashboard/overview" not in exported_names
    assert "voiceorder.agent_turn" in exported_names

    # 2. Byte-stable leading system prompt + parallel read-only tools via asyncio.gather
    seen_system_contents: list[str] = []
    step = 0

    async def scripted_parallel_ro(**kwargs):
        nonlocal step
        step += 1
        seen_system_contents.append(kwargs["messages"][0]["content"])
        if step == 1:
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(
                            content=None,
                            tool_calls=[
                                SimpleNamespace(
                                    id="ro_1",
                                    function=SimpleNamespace(
                                        name="search_catalogue",
                                        arguments=json.dumps({"query": "Dolo 650"}),
                                    ),
                                ),
                                SimpleNamespace(
                                    id="ro_2",
                                    function=SimpleNamespace(
                                        name="search_catalogue",
                                        arguments=json.dumps({"query": "Electral 21.8g"}),
                                    ),
                                ),
                            ],
                        )
                    )
                ],
                usage=SimpleNamespace(prompt_tokens=20, completion_tokens=10, total_tokens=30),
            )
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="Both found.", tool_calls=None))],
            usage=SimpleNamespace(prompt_tokens=25, completion_tokens=8, total_tokens=33),
        )

    active_conc = 0
    max_conc = 0

    async def slow_dispatch(ctx, name, arguments):
        nonlocal active_conc, max_conc
        active_conc += 1
        max_conc = max(max_conc, active_conc)
        await asyncio.sleep(0.04)
        active_conc -= 1
        return {"ok": True, "matches": []}

    ro_call_id = _uuid.uuid4()
    async with db_pool.connection() as conn:
        await conn.execute("INSERT INTO call_sessions (id, status) VALUES (%s, 'active')", (ro_call_id,))
    ro_router = MultiProviderLLMRouter(
        test_settings,
        clients={"groq": SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=scripted_parallel_ro)))},
    )
    ro_runner = VoiceOrderGraphRunner(pool=db_pool, router=ro_router, settings=test_settings, checkpointer=None)
    with patch("app.agent.graph.dispatch_tool", side_effect=slow_dispatch):
        await ro_runner.run_turn(
            call_id=str(ro_call_id),
            user_text="Dolo and Electral",
            retailer_context="Identified chemist: Metro Health Pharmacy",
        )
    assert all(sc == SYSTEM_PROMPT for sc in seen_system_contents)
    assert max_conc == 2  # Proof that read-only tools ran concurrently via asyncio.gather

    # 3. Sequential full-cart wipe guard + direct single-item removal
    seq_call_id = _uuid.uuid4()
    async with db_pool.connection() as conn:
        await conn.execute("INSERT INTO call_sessions (id, status) VALUES (%s, 'active')", (seq_call_id,))
    ctx_seq = ToolContext(pool=db_pool, call_id=seq_call_id)
    # Single-item delete succeeds without confirm_clear_all
    await update_draft_item(ctx_seq, 1, 2)
    single_del = await update_draft_item(ctx_seq, 1, 0)
    assert single_del["ok"] is True and single_del["action"] == "removed"

    # Multi-item sequential empty blocks the last removal without confirm_clear_all=True
    await update_draft_item(ctx_seq, 1, 2)
    await update_draft_item(ctx_seq, 2, 2)
    rem_first = await update_draft_item(ctx_seq, 1, 0)
    assert rem_first["ok"] is True and len(rem_first["draft"]["items"]) == 1
    rem_last_blocked = await update_draft_item(ctx_seq, 2, 0)
    assert rem_last_blocked["ok"] is False and rem_last_blocked["error"] == "CONFIRM_CLEAR_ALL_REQUIRED"
    rem_last_ok = await update_draft_item(ctx_seq, 2, 0, confirm_clear_all=True)
    assert rem_last_ok["ok"] is True and rem_last_ok["draft"]["items"] == []

    # 4. Tightened confirmation receipt matching
    confirmed_stub = {
        "ok": True,
        "order_id": 12,
        "total_paise": 13600,
        "total_inr": "₹136",
        "items": [
            {
                "product_label": "Amul Taaza (Toned Milk, 1L)",
                "quantity": 1,
                "count_unit": "packet",
                "unit_price_paise": 6800,
                "line_total_paise": 6800,
            },
            {
                "product_label": "Amul Taaza (Toned Milk, 1L)",
                "quantity": 1,
                "count_unit": "packet",
                "unit_price_paise": 6800,
                "line_total_paise": 6800,
            },
        ],
    }
    # Hallucinated bare total "3184 रुपये" (without ₹) must override!
    fixed_bare_wrong = _enforce_authoritative_confirmation_reply(
        "ऑर्डर #12 कन्फर्म हो गया — 1 और 1 पैकेट, कुल 3184 रुपये।",
        [{"tool": "confirm_order", "args": {}, "result": confirmed_stub}],
        "Enabled Languages: hi-IN.",
    )
    assert "₹136" in fixed_bare_wrong and "3184" not in fixed_bare_wrong

    # Missing quantity "1" on single-item order where #12 + ₹176 exist must override (no false substring hit)!
    single_stub = {
        "ok": True,
        "order_id": 12,
        "total_paise": 17600,
        "total_inr": "₹176",
        "items": [
            {
                "product_label": "Surf Excel (500g)",
                "quantity": 1,
                "count_unit": "pack",
                "unit_price_paise": 17600,
                "line_total_paise": 17600,
            }
        ],
    }
    fixed_missing_qty = _enforce_authoritative_confirmation_reply(
        "Order #12 confirmed — Surf Excel, total ₹176.",
        [{"tool": "confirm_order", "args": {}, "result": single_stub}],
        "Target reply language: en-IN",
    )
    assert "1 pack" in fixed_missing_qty

    # Valid itemized line-price readback (@ ₹68 = ₹136) stays intact without unnecessary override
    valid_itemized = "Got it — Order #12 confirmed: 1 + 1 packets Amul Taaza @ ₹68 = ₹136."
    assert (
        _enforce_authoritative_confirmation_reply(
            valid_itemized,
            [{"tool": "confirm_order", "args": {}, "result": confirmed_stub}],
            "Target reply language: en-IN",
        )
        == valid_itemized
    )

    # 5. Callback deduplication per (call_id, reason)
    cb1 = await save_callback_request(ctx_seq, preferred_time="5 PM", reason="Shopkeeper no-answer")
    cb2 = await save_callback_request(ctx_seq, preferred_time="6 PM", reason="  shopkeeper no-answer ")
    assert cb1["ok"] is True and cb1["deduplicated"] is False
    assert cb2["ok"] is True and cb2["deduplicated"] is True and cb2["callback_id"] == cb1["callback_id"]

    # 6. Rate limiter stale pruning
    rl = InMemoryRateLimiter(max_per_ip_per_min=5, max_turns_per_session=5, session_ttl_seconds=10.0)
    rl._ip_hits["1.2.3.4"].append(100.0)
    rl._session_turns["old-call"] = 2
    rl._session_last_seen["old-call"] = 100.0
    rl.prune_stale(now=200.0)
    assert "1.2.3.4" not in rl._ip_hits
    assert "old-call" not in rl._session_turns

    # 7. REST per-call turn lock, WEBHOOK_SHARED_TOKEN, ADMIN_API_KEY & masked shopkeeper_phone
    sec_settings = test_settings.model_copy(
        update={
            "exotel_account_sid": "sid_1",
            "exotel_api_key": "key_1",
            "exotel_api_token": "tok_1",
            "exotel_exophone": "08047123456",
            "shopkeeper_phone": "+919900011223",
            "public_base_url": "https://demo.trycloudflare.com",
            "webhook_shared_token": "hook-secret-123",
            "admin_api_key": "admin-secret-456",
        }
    )

    app = FastAPI()
    app.include_router(calls_router)
    app.include_router(telephony_router)
    app.state.db_pool = db_pool
    app.state.settings = sec_settings
    app.state.llm_router = MultiProviderLLMRouter(sec_settings, clients={})
    app.state.ws_manager = CallWebSocketManager()
    app.state.rate_limiter = InMemoryRateLimiter()

    active_rest_turns = 0
    max_rest_overlap = 0

    async def fake_rest_run_turn(**kwargs):
        nonlocal active_rest_turns, max_rest_overlap
        active_rest_turns += 1
        max_rest_overlap = max(max_rest_overlap, active_rest_turns)
        await asyncio.sleep(0.05)
        active_rest_turns -= 1
        return {
            "reply_text": "Ok",
            "active_provider": "groq",
            "active_model": "openai/gpt-oss-20b",
            "tool_traces": [],
            "fallback_events": [],
            "prompt_tokens": 10,
            "completion_tokens": 5,
            "agent_ms": 50,
            "trace_id": "a" * 32,
        }

    app.state.graph_runner = SimpleNamespace(run_turn=fake_rest_run_turn)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as ac:
        c_res = (await ac.post("/api/calls", json={"retailer_id": 1})).json()
        lock_call_id = c_res["session"]["id"]

        # Concurrent REST turns on same call_id must serialize cleanly (max overlap == 1)
        r1, r2 = await asyncio.gather(
            ac.post(f"/api/calls/{lock_call_id}/turns/text", json={"text": "hello 1"}),
            ac.post(f"/api/calls/{lock_call_id}/turns/text", json={"text": "hello 2"}),
        )
        assert r1.status_code == 200 and r2.status_code == 200
        assert max_rest_overlap == 1

        # WEBHOOK_SHARED_TOKEN enforcement & shopkeeper_phone masking
        bad_wh = await ac.get(f"/api/telephony/exotel-passthru?CustomField={lock_call_id}")
        assert bad_wh.status_code == 403
        good_wh = await ac.get(f"/api/telephony/exotel-passthru?CustomField={lock_call_id}&token=hook-secret-123")
        assert good_wh.status_code == 200
        assert good_wh.json()["shopkeeper_phone"] == "+91***1223"

        bad_st = await ac.post("/api/telephony/exotel-status", data={"CustomField": lock_call_id, "Status": "in-progress"})
        assert bad_st.status_code == 403

        # ADMIN_API_KEY enforcement on /api/telephony/call-out
        bad_adm = await ac.post("/api/telephony/call-out", json={"phone_number": "+919848011111", "retailer_id": 1})
        assert bad_adm.status_code == 401

        # 8. Trace ID correlation on call_started, exotel_passthru, exotel_status_callback, and handoff_accepted
        from app.api import routes_calls as rc_mod, routes_dashboard as rd_mod
        from app.telephony import exotel_adapter as exo_mod
        tp_corr = TracerProvider()
        orig_rc_tr, orig_rd_tr, orig_exo_tr = rc_mod.tracer, rd_mod.tracer, exo_mod.tracer
        rc_mod.tracer = tp_corr.get_tracer("corr.rc")
        rd_mod.tracer = tp_corr.get_tracer("corr.rd")
        exo_mod.tracer = tp_corr.get_tracer("corr.exo")
        app.include_router(dashboard_router)
        try:
            traced_call = (await ac.post("/api/calls", json={"retailer_id": 1})).json()["session"]["id"]
            await ac.get(f"/api/telephony/exotel-passthru?CustomField={traced_call}&token=hook-secret-123")
            await ac.post(
                "/api/telephony/exotel-status?token=hook-secret-123",
                data={"CustomField": traced_call, "Status": "in-progress"},
            )
            await ac.post(f"/api/dashboard/handoffs/{traced_call}/accept")
            async with db_pool.connection() as conn:
                evs = await (
                    await conn.execute(
                        "SELECT event_type, trace_id FROM call_events WHERE call_id = %s",
                        (_uuid.UUID(traced_call),),
                    )
                ).fetchall()
            by_type = {e["event_type"]: e["trace_id"] for e in evs}
            for req_ev in ("call_started", "exotel_passthru", "exotel_status_callback", "handoff_accepted"):
                assert by_type.get(req_ev), f"Expected non-null trace_id for {req_ev}"
        finally:
            rc_mod.tracer, rd_mod.tracer, exo_mod.tracer = orig_rc_tr, orig_rd_tr, orig_exo_tr



@pytest.mark.asyncio
async def test_cartesia_voices_discovery_and_synthesis_fallback(test_settings):
    from app.voice.cartesia import clear_cartesia_voice_cache, list_cartesia_voices
    from app.voice.tts import synthesize_speech

    clear_cartesia_voice_cache()
    cart_settings = test_settings.model_copy(
        update={
            "tts_provider": "auto",
            "cartesia_api_key": "test-cartesia-key",
            "cartesia_tts_model": "sonic-3.6",
            "cartesia_api_version": "2026-08-14",
            "sarvam_api_key": "test-sarvam-key",
        }
    )

    sample_voices = [
        {"id": "uuid-pierre", "name": "Pierre", "language": "fr", "gender": "male", "is_featured": True},
        {"id": "uuid-daniel", "name": "Daniel", "description": "Clear British male", "language": "en", "gender": "masculine", "is_featured": True},
        {"id": "uuid-aarav", "name": "Aarav", "description": "Warm adult male with Indian accent", "language": "en", "gender": "masculine", "is_featured": True},
        {"id": "uuid-charan", "name": "Charan", "description": "Clear Concierge", "language": "te", "gender": "male", "is_featured": True},
        {"id": "uuid-sindhu", "name": "Sindhu", "description": "Conversational Partner", "language": "te", "gender": "female", "is_featured": True},
        {"id": "uuid-sagar", "name": "Sagar", "description": "Helpful Friend", "language": "en", "gender": "male", "is_featured": True},
        {"id": "uuid-rohan", "name": "Rohan", "description": "Steady Communicator", "language": "hi", "gender": "male", "is_featured": True},
    ]

    captured_tts_payloads: list[dict] = []
    fake_wav = b"RIFF\x24\x00\x00\x00WAVEfmt \x10\x00\x00\x00\x01\x00\x01\x00\x80\x3e\x00\x00\x00\x7d\x00\x00\x02\x00\x10\x00data\x00\x00\x00\x00"
    expected_b64 = base64.b64encode(fake_wav).decode("ascii")
    cartesia_should_fail = {"flag": False}

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.host == "api.cartesia.ai" and req.url.path == "/voices":
            assert req.headers.get("authorization") == "Bearer test-cartesia-key"
            assert req.headers.get("cartesia-version") == "2026-08-14"
            return httpx.Response(200, json={"data": sample_voices, "has_more": False})
        if req.url.host == "api.cartesia.ai" and req.url.path.startswith("/voices/"):
            return httpx.Response(404, json={"error": "not found"})
        if req.url.host == "api.cartesia.ai" and req.url.path == "/tts/bytes":
            captured_tts_payloads.append(json.loads(req.content.decode("utf-8")))
            if cartesia_should_fail["flag"]:
                return httpx.Response(500, json={"error": "upstream error"})
            return httpx.Response(200, content=fake_wav, headers={"Content-Type": "audio/wav"})
        raise AssertionError(f"Sarvam TTS should not be called; unexpected URL: {req.url}")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as mock_client:
        catalog = await list_cartesia_voices(cart_settings, http_client=mock_client, force_refresh=True)
        assert catalog["configured"] is True
        ids = {v["id"] for v in catalog["voices"]}
        assert "uuid-pierre" not in ids
        assert "uuid-daniel" not in ids  # Foreign British voice excluded; only Indian English kept
        assert {"uuid-charan", "uuid-sindhu", "uuid-rohan", "uuid-sagar", "uuid-aarav"}.issubset(ids)
        assert {v["id"] for v in catalog["voices_by_lang"]["te-IN"]} == {"uuid-charan", "uuid-sindhu"}
        assert {v["id"] for v in catalog["voices_by_lang"]["hi-IN"]} == {"uuid-rohan"}
        assert {"uuid-aarav", "uuid-sagar", "uuid-rohan"}.issubset({v["id"] for v in catalog["voices_by_lang"]["en-IN"]})
        assert catalog["recommended_defaults"]["te-IN"] == "uuid-sindhu"
        assert catalog["recommended_defaults"]["hi-IN"] == "uuid-rohan"
        assert catalog["recommended_defaults"]["en-IN"] == "uuid-aarav"

        tts_ok = await synthesize_speech(
            text="నమస్కారం, మీకు ఈరోజు ఏమి పంపాలి?",
            preferred_lang="te-IN",
            settings=cart_settings,
            call_id="cart-test-1",
            speech_sample_rate=16000,
            pace=2.0,
            http_client=mock_client,
        )
        assert tts_ok.ok is True
        assert tts_ok.provider == "cartesia:sonic-3.6"
        assert tts_ok.audio_base64 == expected_b64
        payload = captured_tts_payloads[-1]
        assert payload["model_id"] == "sonic-3.6"
        assert payload["locale"] == "te-IN"
        assert payload["normalization"] == "en-IN"
        assert "language" not in payload
        assert payload["voice"] == {"mode": "id", "id": "uuid-sindhu"}
        assert payload["output_format"] == {"container": "wav", "encoding": "pcm_s16le", "sample_rate": 16000}
        assert payload["generation_config"]["speed"] == 1.5

        cartesia_should_fail["flag"] = True
        tts_fallback = await synthesize_speech(
            text="नमस्ते, दो पैकेट चाहिए।",
            preferred_lang="hi-IN",
            settings=cart_settings,
            call_id="cart-test-2",
            http_client=mock_client,
            tts_provider="cartesia",
            cartesia_voice_id="uuid-rohan",
        )
        assert tts_fallback.ok is False
        assert tts_fallback.provider == "browser_speech_synthesis"
        assert "upstream error" in (tts_fallback.error or "")

    clear_cartesia_voice_cache()


@pytest.mark.asyncio
async def test_cartesia_agent_settings_api_and_backchannel_cache(db_pool, test_settings):
    from app.api.call_store import get_agent_settings
    from app.api.rate_limit import InMemoryRateLimiter
    from app.api.routes_dashboard import agent_router
    from app.telephony.exotel_adapter import _BACKCHANNEL_CHUNKS_CACHE, clear_backchannel_cache
    from app.voice.cartesia import clear_cartesia_voice_cache
    from app.voice.tts import resolve_tts_routing

    clear_cartesia_voice_cache()
    clear_backchannel_cache()
    _BACKCHANNEL_CHUNKS_CACHE[("te-IN", "auto", "stale-key", 8000)] = [b"\x00\x01"]

    fake_wav = b"RIFF\x24\x00\x00\x00WAVEfmt \x10\x00\x00\x00\x01\x00\x01\x00\x80\x3e\x00\x00\x00\x7d\x00\x00\x02\x00\x10\x00data\x00\x00\x00\x00"
    voices_data = [
        {"id": "uuid-charan", "name": "Charan", "language": "te", "gender": "male", "is_featured": True},
        {"id": "uuid-rohan", "name": "Rohan", "language": "hi", "gender": "male", "is_featured": True},
        {"id": "uuid-sagar", "name": "Sagar", "language": "en", "gender": "male", "is_featured": True},
    ]

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/voices":
            return httpx.Response(200, json={"data": voices_data})
        if req.url.path.startswith("/voices/"):
            return httpx.Response(404, json={"error": "not found"})
        if req.url.path == "/tts/bytes":
            body = json.loads(req.content.decode("utf-8"))
            assert body["voice"]["id"] == "uuid-charan"
            return httpx.Response(200, content=fake_wav, headers={"Content-Type": "audio/wav"})
        raise AssertionError(f"Unexpected request {req.url}")

    api_settings = test_settings.model_copy(
        update={
            "tts_provider": "auto",
            "cartesia_api_key": "test-cartesia-key",
            "cartesia_tts_model": "sonic-3.6",
        }
    )

    app = FastAPI()
    app.include_router(agent_router)
    app.state.db_pool = db_pool
    app.state.settings = api_settings
    app.state.rate_limiter = InMemoryRateLimiter()

    try:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as mock_client:
            app.state.voice_http_client = mock_client
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as ac:
                initial = await ac.get("/api/agent/settings")
                assert initial.status_code == 200
                initial_json = initial.json()
                assert initial_json["cartesia"]["configured"] is True
                assert len(initial_json["cartesia"]["voices"]) == 3

                updated = await ac.put(
                    "/api/agent/settings",
                    json={
                        "default_language": "auto",
                        "language_mode": "auto_mirror",
                        "enabled_languages": ["te-IN", "hi-IN", "en-IN"],
                        "tts_provider": "cartesia",
                        "tts_speaker": "shubh_enhi_ads",
                        "tts_pace": 1.0,
                        "voice_notes": "Keep Cartesia voice crisp",
                        "custom_greeting": "",
                        "language_voices": {"te-IN": "kavitha_te_conversation", "hi-IN": "shubh_enhi_ads", "en-IN": "ishita_en_customer"},
                        "cartesia_voices": {"te-IN": "uuid-charan", "hi-IN": "uuid-rohan", "en-IN": "uuid-sagar"},
                        "custom_greetings": {"te-IN": "", "hi-IN": "", "en-IN": ""},
                    },
                )
                assert updated.status_code == 200
                assert len(_BACKCHANNEL_CHUNKS_CACHE) == 0

                saved_cfg = await get_agent_settings(db_pool)
                assert saved_cfg["tts_provider"] == "cartesia"
                assert saved_cfg["cartesia_voices"]["te-IN"] == "uuid-charan"

                route = await resolve_tts_routing(saved_cfg, "hi-IN", api_settings, http_client=mock_client)
                assert route["tts_provider"] == "cartesia"
                assert route["cartesia_voice_id"] == "uuid-rohan"

                refreshed = await ac.get("/api/agent/cartesia-voices?refresh=true")
                assert refreshed.status_code == 200 and refreshed.json()["configured"] is True

                preview = await ac.post(
                    "/api/agent/voice-preview",
                    json={"language_code": "te-IN", "tts_speaker": "kavitha_te_conversation", "tts_pace": 1.0},
                )
                assert preview.status_code == 200
                pjson = preview.json()
                assert pjson["ok"] is True
                assert pjson["tts_provider"] == "cartesia:sonic-3.6"
                assert pjson["voice_id"] == "uuid-charan"
                assert pjson["voice_name"] == "Charan (Male)"

                # Unconfigured Cartesia key gracefully returns configured=False
                app.state.settings = api_settings.model_copy(update={"cartesia_api_key": ""})
                clear_cartesia_voice_cache()
                unconf = await ac.get("/api/agent/cartesia-voices")
                assert unconf.status_code == 200 and unconf.json()["configured"] is False
    finally:
        async with db_pool.connection() as conn:
            await conn.execute(
                "UPDATE agent_settings SET tts_provider = 'cartesia', cartesia_voices = '{}'::jsonb WHERE id = 1"
            )
        clear_cartesia_voice_cache()
        clear_backchannel_cache()



@pytest.mark.asyncio
async def test_sarvam_stt_strips_codec_parameters_from_browser_mime(test_settings):
    from app.voice.stt import normalize_audio_mime, transcribe_audio

    assert normalize_audio_mime("audio/webm;codecs=opus", "voice.webm") == ("audio/webm", "voice.webm")
    assert normalize_audio_mime("video/webm;codecs=opus", "voice.webm") == ("audio/webm", "voice.webm")
    assert normalize_audio_mime("audio/mp4;codecs=mp4a.40.2", "voice.mp4") == ("audio/mp4", "voice.mp4")
    assert normalize_audio_mime("audio/ogg;codecs=opus", "clip.ogg") == ("audio/ogg", "clip.ogg")

    seen_content_types: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        body_bytes = req.content
        assert b"audio/webm;codecs=opus" not in body_bytes
        assert b"Content-Type: audio/webm\r\n" in body_bytes
        seen_content_types.append("audio/webm")
        return httpx.Response(200, json={"transcript": "2 Surf Excel 1kg", "language_code": "hi-IN"})

    stt_settings = test_settings.model_copy(update={"sarvam_api_key": "test-sarvam-key"})
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as mock_client:
        res = await transcribe_audio(
            audio_bytes=b"\x1aE\xdf\xa3" + b"\x01" * 300,
            filename="voice.webm",
            content_type="audio/webm;codecs=opus",
            keyterms=["Surf Excel"],
            settings=stt_settings,
            call_id="stt-mime-1",
            language_hint="hi-IN",
            http_client=mock_client,
        )
    assert res.ok is True
    assert res.transcript == "2 Surf Excel 1kg"
    assert seen_content_types == ["audio/webm"]



@pytest.mark.asyncio
async def test_session_fbb3a656_stt_unknown_phonetic_categories_prefix_and_groq_400_retry(db_pool, active_call_id, test_settings):
    from openai import APIStatusError
    from app.agent.graph import _strip_language_label_prefix
    from app.agent.prompts import SYSTEM_PROMPT
    from app.agent.tools import list_categories

    # 1. Phonetic Hindi written in Telugu script is recognized as Hindi, while genuine Telugu stays te-IN
    assert (
        infer_text_language(
            "అగర్ తుజే హిందీ ఆతా హై తో మేరా సాత్ హిందీ మే హియే బాత్ కర్నా. ముజే Red Label చయే."
        )
        == "hi-IN"
    )
    assert infer_text_language("ఆహ్, ఆర్ క్యా క్యా products హే ఆప్కే పాస్?") == "hi-IN"
    assert infer_text_language("రెండు Amul Taaza 1L ప్యాకెట్లు పంపండి") == "te-IN"

    # 2. Auto-mirror multi-language STT never locks onto retailer.preferred_lang
    assert (
        resolve_stt_language_hint(
            {"default_language": "auto", "language_mode": "auto_mirror", "enabled_languages": ["te-IN", "hi-IN", "en-IN"]},
            "te-IN",
        )
        == "unknown"
    )

    # 3. Literal language-label prefixes stripped and textbook stiff phrases absent from prompt
    assert _strip_language_label_prefix("తెలుగు: Amul Taaza 1L stock లో ఉంది") == "Amul Taaza 1L stock లో ఉంది"
    assert _strip_language_label_prefix("हिन्दी: Order confirm हो गया") == "Order confirm हो गया"
    assert "उपलब्ध है" in SYSTEM_PROMPT and "stock में है" in SYSTEM_PROMPT
    assert "తెలుగు:" in SYSTEM_PROMPT  # Explicit prohibition rule

    # 4. list_categories + search_catalogue overview return categories/counts only (never dump hallucination-prone unlabeled SKU lists)
    ctx = ToolContext(pool=db_pool, call_id=active_call_id)
    cats = await list_categories(ctx)
    assert cats["ok"] is True
    assert "Fever & Pain" in cats["categories"]
    assert "Hydration & ORS" in cats["categories"]
    assert all("sku_count" in item and "in_stock_count" in item for item in cats["category_counts"])

    ov = await search_catalogue(ctx, "all")
    assert ov["ok"] is True and ov["is_overview"] is True
    assert ov["matches"] == []
    assert "categories_summary" not in ov

    # 5. Groq HTTP 400 Harmony '<|channel|>commentary' error retries once on Groq cleanly instead of failing over
    groq_seen_kwargs: list[dict] = []

    async def groq_handler(**kwargs):
        groq_seen_kwargs.append(kwargs)
        if len(groq_seen_kwargs) == 1:
            req = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
            resp = httpx.Response(
                400,
                request=req,
                json={"error": {"message": "Tool call validation failed: attempted to call tool 'update_draft_item<|channel|>commentary' which was not in request.tools"}},
            )
            raise APIStatusError(
                "Error code: 400 - Tool call validation failed: attempted to call tool 'update_draft_item<|channel|>commentary'",
                response=resp,
                body=None,
            )
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="Red Label ₹135 का है, 1 packet stock में है। कितने packet add करूँ?", tool_calls=None))],
            usage=SimpleNamespace(prompt_tokens=100, completion_tokens=20, total_tokens=120),
        )

    gemini_called = False

    async def gemini_handler(**kwargs):
        nonlocal gemini_called
        gemini_called = True
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="fallback", tool_calls=None))],
            usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5, total_tokens=15),
        )

    router = MultiProviderLLMRouter(
        test_settings,
        clients={
            "groq": SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=groq_handler))),
            "gemini": SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=gemini_handler))),
        },
    )
    res = await router.complete(
        call_id="fbb-groq-retry-1",
        messages=[{"role": "user", "content": "Red Label chahiye"}],
        tools=TOOL_SCHEMAS,
    )
    assert res.provider == "groq"
    assert gemini_called is False
    assert len(res.fallback_events) == 0
    assert len(groq_seen_kwargs) == 2
    assert groq_seen_kwargs[0].get("reasoning_effort") == "low"
    assert groq_seen_kwargs[1].get("temperature") == 0.0
    assert groq_seen_kwargs[1].get("parallel_tool_calls") is False



@pytest.mark.asyncio
async def test_session_317a9c1b_live_state_human_review_and_beverages_lookup(db_pool, test_settings):
    import uuid as _uuid
    from app.agent.prompts import SYSTEM_PROMPT
    from app.api.call_store import build_agent_call_context

    # (a) search_catalogue("hydration") returns actual Hydration & ORS SKUs (no coffee)
    cid = _uuid.uuid4()
    async with db_pool.connection() as conn:
        await conn.execute("INSERT INTO call_sessions (id, status) VALUES (%s, 'active')", (cid,))
    ctx = ToolContext(pool=db_pool, call_id=cid)

    hyd = await search_catalogue(ctx, "hydration")
    assert hyd["ok"] is True
    assert hyd["count"] >= 3
    hyd_names = {m["name"] for m in hyd["matches"]}
    assert {"Electral ORS Powder", "Electral ORS Mini", "Electrokind ORS"}.issubset(hyd_names)
    assert all("coffee" not in m["label"].lower() for m in hyd["matches"])

    hyd_hin = await search_catalogue(ctx, "ors mein kya kya hai")
    assert "Electral ORS Powder" in {m["name"] for m in hyd_hin["matches"]}

    # (b) Add item then escalate -> order enters human_review and prepare_order_readback strictly rejects
    dolo = await search_catalogue(ctx, "Dolo 650")
    pid = dolo["matches"][0]["product_id"]
    await update_draft_item(ctx, pid, 2)
    await request_human_handoff(ctx, reason="price_dispute", summary="Caller wants discount")

    rb_blocked = await prepare_order_readback(ctx)
    assert rb_blocked["ok"] is False
    assert rb_blocked["error"] == "ORDER_IN_HUMAN_REVIEW"
    assert len(rb_blocked["draft"]["items"]) == 1
    assert rb_blocked["draft"]["total_inr"] == "₹40"

    # Also verify human_connected status reflects inside trailing turn context while SYSTEM_PROMPT stays byte-stable
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE call_sessions SET status = 'human_connected' WHERE id = %s", (cid,))

    seen_messages: list[list[dict]] = []

    async def scripted_ctx_capture(**kwargs):
        seen_messages.append(kwargs["messages"])
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="You're already connected to the pharmacist to finalize your ₹40 order.", tool_calls=None))],
            usage=SimpleNamespace(prompt_tokens=150, completion_tokens=20, total_tokens=170),
        )

    router = MultiProviderLLMRouter(
        test_settings,
        clients={"groq": SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=scripted_ctx_capture)))},
    )
    runner = VoiceOrderGraphRunner(pool=db_pool, router=router, settings=test_settings, checkpointer=None)
    ret_ctx = build_agent_call_context(
        {"shop_name": "Sri Lakshmi Medicals", "caller_phone": "+919848011111", "drug_license_no": "TS-HYD-20B-44102", "drug_license_status": "VERIFIED", "status": "human_connected"},
        {"default_language": "auto", "language_mode": "auto_mirror", "enabled_languages": ["te-IN", "hi-IN", "en-IN"]},
        "en-IN",
    )
    res = await runner.run_turn(
        call_id=str(cid),
        user_text="What items are in my cart right now?",
        retailer_context=ret_ctx,
    )
    assert "pharmacist" in res["reply_text"]
    assert len(seen_messages) == 1
    sent = seen_messages[0]
    assert sent[0] == {"role": "system", "content": SYSTEM_PROMPT}
    tail_user = sent[-1]["content"]
    assert "Live DB State:" in tail_user
    assert "call_status=human_connected" in tail_user
    assert "order_status=human_review" in tail_user
    assert "2 × Dolo 650" in tail_user
    assert "total=₹40" in tail_user
    assert "STRICTLY mirror this current turn's language (en-IN)" in tail_user


@pytest.mark.asyncio
async def test_voiceorder_pharma_compliance_guards_and_copilot_draft_api(db_pool, test_settings):
    import uuid as _uuid
    from app.api.rate_limit import InMemoryRateLimiter
    from app.api.routes_calls import router as calls_router
    from app.api.routes_dashboard import router as dashboard_router
    from app.api.ws_calls import CallWebSocketManager

    # Verify all 29 active pharma SKUs and 3 licensed chemists are seeded
    async with db_pool.connection() as conn:
        sku_cnt = await (await conn.execute("SELECT COUNT(*) AS c FROM products WHERE is_active = TRUE")).fetchone()
        assert int(sku_cnt["c"]) == 29
        metro = await (
            await conn.execute("SELECT id, drug_license_status FROM retailers WHERE shop_name = 'Metro Health Pharmacy'")
        ).fetchone()
        sri = await (
            await conn.execute("SELECT id, drug_license_status FROM retailers WHERE shop_name = 'Sri Lakshmi Medicals'")
        ).fetchone()
        assert metro["drug_license_status"] == "EXPIRED"
        assert sri["drug_license_status"] == "VERIFIED"

    # (a) Schedule H / H1 hard block + Rule 65(11-A) no-substitution + PTR price masking
    cid_sri = _uuid.uuid4()
    cid_metro = _uuid.uuid4()
    async with db_pool.connection() as conn:
        await conn.execute(
            "INSERT INTO call_sessions (id, retailer_id, status) VALUES (%s, %s, 'active')",
            (cid_sri, sri["id"]),
        )
        await conn.execute(
            "INSERT INTO call_sessions (id, retailer_id, status) VALUES (%s, %s, 'active')",
            (cid_metro, metro["id"]),
        )

    ctx_sri = ToolContext(pool=db_pool, call_id=cid_sri, retailer_id=sri["id"])
    ctx_metro = ToolContext(pool=db_pool, call_id=cid_metro, retailer_id=metro["id"])

    amox = await search_catalogue(ctx_sri, "Amoxicillin 500mg")
    assert amox["ok"] is True and amox["count"] >= 1
    amox_row = amox["matches"][0]
    assert amox_row["schedule_type"] == "SCHEDULE_H"
    assert amox_row["price_paise"] is None  # PTR masked on restricted Rx items
    assert amox_row["orderable_by_ai"] is False

    blocked_amox = await update_draft_item(ctx_sri, amox_row["product_id"], 5)
    assert blocked_amox["ok"] is False
    assert blocked_amox["error"] == "PRESCRIPTION_ONLY_HANDOFF_REQUIRED"

    alpraz = await search_catalogue(ctx_sri, "Alprazolam")
    assert alpraz["ok"] is True and alpraz["matches"][0]["schedule_type"] == "SCHEDULE_H1"
    blocked_h1 = await update_draft_item(ctx_sri, alpraz["matches"][0]["product_id"], 2)
    assert blocked_h1["ok"] is False and blocked_h1["error"] == "PRESCRIPTION_ONLY_HANDOFF_REQUIRED"

    # Rule 65(11-A): find_alternatives refuses to substitute any Schedule H / H1 drug
    blocked_sub = await find_alternatives(ctx_sri, product_id=amox_row["product_id"])
    assert blocked_sub["ok"] is False
    assert blocked_sub["error"] == "SUBSTITUTION_PROHIBITED_RULE_65_11A"

    # (b) 2026 G.S.R. 477(E) Form 20B/21B syrup gate: EXPIRED Metro Health blocked; VERIFIED Sri Lakshmi allowed
    syrup = await search_catalogue(ctx_metro, "Paracetamol Oral Suspension 100ml")
    assert syrup["ok"] is True and syrup["matches"][0]["schedule_type"] == "LICENCED_SYRUP"
    syrup_id = syrup["matches"][0]["product_id"]

    syrup_blocked = await update_draft_item(ctx_metro, syrup_id, 2)
    assert syrup_blocked["ok"] is False
    assert syrup_blocked["error"] == "DRUG_LICENSE_REQUIRED"
    assert syrup_blocked["rule"] == "G.S.R. 477(E)"

    syrup_allowed = await update_draft_item(ctx_sri, syrup_id, 2)
    assert syrup_allowed["ok"] is True
    assert syrup_allowed["draft"]["total_paise"] == 9000  # 2 x ₹45 demo PTR

    # (c) Missed demand logging when a molecule is not stocked
    missed = await search_catalogue(ctx_sri, "Montelukast Levocetirizine")
    assert missed["ok"] is True and missed["count"] == 0

    # (d) Co-pilot REST endpoint /api/calls/{id}/draft-item + dashboard overview KPIs/missed_demand
    dolo = await search_catalogue(ctx_sri, "Dolo 650")
    dolo_id = dolo["matches"][0]["product_id"]

    app = FastAPI()
    app.include_router(calls_router)
    app.include_router(dashboard_router)
    app.state.db_pool = db_pool
    app.state.settings = test_settings
    app.state.llm_router = MultiProviderLLMRouter(test_settings, clients={})
    app.state.ws_manager = CallWebSocketManager()
    app.state.rate_limiter = InMemoryRateLimiter()
    app.state.call_locks = {}

    with TestClient(app) as client:
        ok_resp = client.post(
            f"/api/calls/{cid_sri}/draft-item",
            json={"product_id": dolo_id, "quantity": 3},
        )
        assert ok_resp.status_code == 200
        assert ok_resp.json()["draft"]["total_inr"] == "₹150"  # 90 + 3*20

        rx_resp = client.post(
            f"/api/calls/{cid_sri}/draft-item",
            json={"product_id": amox_row["product_id"], "quantity": 2},
        )
        assert rx_resp.status_code == 409
        assert rx_resp.json()["error"] == "PRESCRIPTION_ONLY_HANDOFF_REQUIRED"

        ov = client.get("/api/dashboard/overview").json()
        assert "today_order_value_inr" in ov["kpis"]
        assert any(md["query_text"] == "Montelukast Levocetirizine" for md in ov["missed_demand"])

    # (e) Session d388d151 fixes: ORS plural/native aliases, noisy syrup lookup, and non-robotic prompt rules
    from app.agent.prompts import SYSTEM_PROMPT

    for ors_q in ("electrolytes", "ఎలక్ట్రోలైట్స్", "इलेक्ट्रोलाइट्स"):
        res_ors = await search_catalogue(ctx_sri, ors_q)
        assert res_ors["ok"] is True and res_ors["count"] >= 2
        assert any("Electral" in m["name"] for m in res_ors["matches"])

    for syrup_q in ("Paracetamol ORS oral suspension 100ml", "పారాసిటమాల్ సిరప్", "पैरासिटामोल सिरप"):
        res_syr = await search_catalogue(ctx_sri, syrup_q)
        assert res_syr["ok"] is True and res_syr["count"] >= 1
        assert res_syr["matches"][0]["name"] == "Paracetamol Oral Suspension 100ml"
        assert res_syr["matches"][0]["schedule_type"] == "LICENCED_SYRUP"

    assert "NEVER claim" in SYSTEM_PROMPT or "NEVER say `\"your cart already contains Amoxicillin\"`" in SYSTEM_PROMPT
    for banned_word in ("నియమం", "ఔషధం", "ధృవీకరణ", "ఆమోదిస్తేనే", "के तहत", "शामिल है"):
        assert banned_word in SYSTEM_PROMPT  # Explicit prohibition list in SYSTEM_PROMPT

    # Verify Romanized Hinglish detection for phrases like "bhi daal do" without hijacking English "Do you..."
    assert infer_text_language("5 strip Amoxicillin 500mg bhi daal do") == "hi-IN"
    assert infer_text_language("Do you have Paracetamol syrup?") == "en-IN"
    assert infer_text_language("Please add 5 strips of Dolo 650") == "en-IN"

    # (f) 60s backend read caches & immediate invalidation on write/seed
    from app.api.call_store import get_agent_settings, invalidate_agent_settings_cache, update_agent_settings
    from app.db.seed import invalidate_stt_keyterms_cache

    invalidate_agent_settings_cache()
    invalidate_stt_keyterms_cache()
    s1 = await get_agent_settings(db_pool)
    s2 = await get_agent_settings(db_pool)
    assert s1 == s2
    await update_agent_settings(db_pool, voice_notes="Cached test note")
    s3 = await get_agent_settings(db_pool)
    assert s3["voice_notes"] == "Cached test note"

    kt1 = await get_stt_keyterms(db_pool, limit=50)
    kt2 = await get_stt_keyterms(db_pool, limit=50)
    assert kt1 == kt2 and len(kt1) <= 50
    invalidate_stt_keyterms_cache()
    kt3 = await get_stt_keyterms(db_pool, limit=50)
    assert kt3 == kt1
